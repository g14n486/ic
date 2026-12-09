"""Two-stage publication pipeline: (1) OpenAlex batch prefetch + parallel APIs -> (2) fallback scraping."""

from __future__ import annotations

import dataclasses
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests
from academic_core.collection_tracking import CollectionRunTracker
from academic_core.config import load_faculty_overrides
from academic_core.db import checkpoint_wal
from academic_core.http import HostCircuitBreaker, QuotaExhaustedError, ServiceQuotaGuard
from academic_core.text import clean_doi

from .config import PlaywrightSettings, PublicationsConfig
from .downloader import ArticleDownloader
from .models import DownloadResult, PublicationMetadata, PublicationTarget
from .repository import PublicationRepository
from .storage import save_raw_publication

logger = logging.getLogger(__name__)

_OPENALEX_BATCH_SIZE = 50


def _norm_oa_short_id(raw: str | None) -> str | None:
    if not raw:
        return None
    tail = raw.strip().rstrip("/").split("/")[-1].upper()
    return tail if tail.startswith("W") and tail[1:].isdigit() else None


class PublicationsPipeline:
    """Downloads pending works into `cache/publications/raw/` and updates normalized SQLite tables."""

    def __init__(self, cfg: PublicationsConfig) -> None:
        self.cfg = cfg
        self.repo = PublicationRepository(
            cfg.paths.database,
            overrides=load_faculty_overrides(cfg.paths.faculty_overrides),
            cache_dir=cfg.paths.publications_cache_dir,
        )
        self.circuit_breaker = HostCircuitBreaker(max_failures=2)
        self.quota_guard = ServiceQuotaGuard(
            default_delay_seconds=cfg.http.request_delay_seconds,
            safety_reserve_remaining=cfg.http.safety_reserve_remaining,
            max_requests_per_source=cfg.http.max_requests_per_source,
        )
        self._db_lock = threading.Lock()
        self._thread_local = threading.local()
        self._worker_lock = threading.Lock()
        self._workers: list[ArticleDownloader] = []
        self._fallback_downloader: ArticleDownloader | None = None
        self._rate_limited_sources: set[str] = set()
        self._rate_limit_lock = threading.Lock()

    def _is_source_allowed(self, name: str) -> bool:
        low = name.lower()
        if low in {s.lower() for s in self.cfg.filters.exclude_sources}:
            return False
        only = {s.lower() for s in self.cfg.filters.only_sources}
        if only:
            return low in only
        return bool(self.cfg.sources.get(name, {}).get("enabled", True))

    def _get_worker_downloader(self) -> ArticleDownloader:
        dl = getattr(self._thread_local, "downloader", None)
        if dl is None:
            staging_dir = (self.cfg.paths.publications_raw_dir / ".staging") if self.cfg.save_raw_file else None
            dl = ArticleDownloader(
                self.cfg.http,
                PlaywrightSettings(enabled=False),
                sources_cfg=self.cfg.sources,
                circuit_breaker=self.circuit_breaker,
                quota_guard=self.quota_guard,
                cache_dir=self.cfg.paths.publications_cache_dir,
                staging_dir=staging_dir,
                rate_limited_sources=self._rate_limited_sources,
                rate_limit_lock=self._rate_limit_lock,
            )
            self._thread_local.downloader = dl
            with self._worker_lock:
                self._workers.append(dl)
        return dl

    def _prefetch_openalex_works(self, targets: list[PublicationTarget]) -> int:
        """Batch-prefetch OpenAlex work JSONs (`filter=openalex:...|...`) in chunks of 50."""
        if not self.cfg.filters.resolve_openalex_oa_pdf or not self._is_source_allowed("openalex"):
            return 0
        by_oa_id: dict[str, PublicationTarget] = {}
        by_doi: dict[str, PublicationTarget] = {}
        for t in targets:
            if t.prefetched_openalex_work is not None:
                continue
            if oa_short := _norm_oa_short_id(t.external_id):
                by_oa_id[oa_short] = t
            elif c_doi := t.cleaned_doi:
                by_doi[c_doi.lower()] = t

        if not by_oa_id and not by_doi:
            return 0

        fetched = 0
        oa_url = "https://api.openalex.org/works"
        headers = {"User-Agent": self.cfg.http.user_agent}
        timeout = (
            min(float(self.cfg.http.connect_timeout_seconds), 5.0),
            min(float(self.cfg.http.read_timeout_seconds), 15.0),
        )
        with requests.Session() as session:
            session.headers.update(headers)
            id_keys = list(by_oa_id)
            for idx in range(0, len(id_keys), _OPENALEX_BATCH_SIZE):
                chunk = id_keys[idx : idx + _OPENALEX_BATCH_SIZE]
                try:
                    self.quota_guard.acquire("openalex", oa_url)
                    resp = session.get(
                        oa_url,
                        params={
                            "filter": f"openalex:{'|'.join(chunk)}",
                            "per-page": str(len(chunk)),
                            "mailto": self.cfg.http.mailto,
                        },
                        timeout=timeout,
                    )
                    self.quota_guard.observe_response("openalex", oa_url, resp.status_code, resp.headers)
                except (QuotaExhaustedError, requests.RequestException) as exc:
                    reason = getattr(exc, "reason_code", "http_429")
                    self.quota_guard.mark_exhausted("openalex", reason)
                    with self._rate_limit_lock:
                        self._rate_limited_sources.add("openalex")
                    logger.warning("[openalex] Batch prefetch halted cleanly (%s)", reason)
                    return fetched
                if resp.status_code != 200:
                    continue
                for item in (resp.json() or {}).get("results") or ():
                    if (
                        isinstance(item, dict)
                        and (sid := _norm_oa_short_id(item.get("id")))
                        and (target := by_oa_id.get(sid))
                    ):
                        target.prefetched_openalex_work = item
                        fetched += 1

            doi_keys = list(by_doi)
            for idx in range(0, len(doi_keys), _OPENALEX_BATCH_SIZE):
                chunk = doi_keys[idx : idx + _OPENALEX_BATCH_SIZE]
                doi_expr = "|".join(f"https://doi.org/{d}" for d in chunk)
                try:
                    self.quota_guard.acquire("openalex", oa_url)
                    resp = session.get(
                        oa_url,
                        params={
                            "filter": f"doi:{doi_expr}",
                            "per-page": str(len(chunk)),
                            "mailto": self.cfg.http.mailto,
                        },
                        timeout=timeout,
                    )
                    self.quota_guard.observe_response("openalex", oa_url, resp.status_code, resp.headers)
                except (QuotaExhaustedError, requests.RequestException) as exc:
                    reason = getattr(exc, "reason_code", "http_429")
                    self.quota_guard.mark_exhausted("openalex", reason)
                    with self._rate_limit_lock:
                        self._rate_limited_sources.add("openalex")
                    logger.warning("[openalex] DOI batch prefetch halted cleanly (%s)", reason)
                    return fetched
                if resp.status_code != 200:
                    continue
                for item in (resp.json() or {}).get("results") or ():
                    if not isinstance(item, dict):
                        continue
                    c_doi = clean_doi(item.get("doi"))
                    if c_doi and (target := by_doi.get(c_doi.lower())):
                        target.prefetched_openalex_work = item
                        fetched += 1
        return fetched

    def _persist(
        self,
        target: PublicationTarget,
        result: DownloadResult,
        *,
        mark_final: bool,
        tracker: CollectionRunTracker,
    ) -> None:
        raw_path = save_raw_publication(
            publication_id=target.publication_id,
            doi=target.doi,
            openalex_id=target.external_id,
            year_folder=target.year_folder,
            publication_category=target.publication_category,
            work_type=target.work_type,
            detected_format=result.detected_format if result.success else "unknown",
            raw_bytes=result.raw_bytes if result.success else b"",
            staging_path=result.staging_path if result.success else None,
            raw_cache_dir=self.cfg.paths.publications_raw_dir,
            save_raw=self.cfg.save_raw_file and result.success,
        )
        with self._db_lock:
            self.repo.save_outcome(
                target,
                result,
                raw_path=raw_path,
                mark_final=mark_final,
                tracker=tracker,
            )

    def _run_api_pass(self, target: PublicationTarget) -> tuple[PublicationTarget, DownloadResult]:
        dl = self._get_worker_downloader()
        primary_meta = PublicationMetadata()
        pdf_urls: list[str] = []
        landing_urls: list[str] = []
        url_sources: dict[str, str] = {}
        primary_skipped: list[tuple[str, str]] = []

        if self.cfg.filters.resolve_openalex_oa_pdf:
            for primary_name in ("openalex", "unpaywall"):
                if not self._is_source_allowed(primary_name):
                    continue
                res = dl.registry.query_named(primary_name, target)
                if res.skipped_reason:
                    primary_skipped.append((primary_name, res.skipped_reason))
                primary_meta.merge_from(res.meta)
                for u in res.pdf_urls:
                    pdf_urls.append(u)
                    url_sources.setdefault(u, primary_name)
                for u in res.landing_urls:
                    landing_urls.append(u)
                    url_sources.setdefault(u, primary_name)
                if primary_meta.pmcid and not target.pmcid:
                    target.pmcid = primary_meta.pmcid

        landing_urls.extend(u for u in (target.publication_url, target.doi) if u)
        result = dl.download(
            target,
            pdf_candidates=pdf_urls,
            landing_candidates=landing_urls,
            url_sources=url_sources,
            only_sources=self.cfg.filters.only_sources or None,
            exclude_sources=self.cfg.filters.exclude_sources or None,
            run_apis=True,
            run_fallback=False,
        )
        if not result.success and primary_skipped:
            combined = list(dict.fromkeys([*primary_skipped, *result.skipped_sources]))
            result.skipped_sources = combined
            result.rate_limited = bool(combined) or result.rate_limited
        primary_meta.merge_from(result.meta)
        result.meta = primary_meta
        return target, result

    def _close_all(self) -> None:
        for worker in self._workers:
            worker.close()
        self._workers.clear()
        if self._fallback_downloader is not None:
            self._fallback_downloader.close()
            self._fallback_downloader = None

    def run(self) -> dict[str, Any]:
        summary: dict[str, Any] = {"filters": dataclasses.asdict(self.cfg.filters)}
        tracker = CollectionRunTracker(self.cfg.paths.database, "publications")
        tracker.start()
        run_status = "completed"
        try:
            targets = self.repo.select_targets(self.cfg.filters)
            total = len(targets)
            prefetched_count = self._prefetch_openalex_works(targets) if total > 1 else 0
            workers = max(1, min(self.cfg.http.max_workers, total or 1))
            run_fallback = self._is_source_allowed("web_scraper")

            logger.info(
                "Selected %d publications (OpenAlex prefetched=%d) | Pass 1: %d API workers | Pass 2 fallback: %s",
                total,
                prefetched_count,
                workers,
                "on" if run_fallback else "off",
            )

            downloaded_pass1 = 0
            downloaded_pass2 = 0
            metadata_only = 0
            not_collected = 0
            errors = 0
            pending_fallback: list[tuple[PublicationTarget, DownloadResult]] = []

            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {pool.submit(self._run_api_pass, t): t for t in targets}
                for idx, fut in enumerate(as_completed(future_map), start=1):
                    target = future_map[fut]
                    try:
                        _, res = fut.result()
                        if res.success:
                            self._persist(target, res, mark_final=True, tracker=tracker)
                            downloaded_pass1 += 1
                        elif run_fallback:
                            self._persist(target, res, mark_final=False, tracker=tracker)
                            pending_fallback.append((target, res))
                        else:
                            self._persist(target, res, mark_final=True, tracker=tracker)
                            if res.skipped_sources or res.rate_limited:
                                not_collected += 1
                            else:
                                metadata_only += 1
                    except Exception as exc:
                        errors += 1
                        logger.exception("[Pass 1] Failed id=%d (DOI=%s): %s", target.publication_id, target.doi or "none", exc)
                    if idx % 10 == 0 or idx == total:
                        logger.info(
                            "[Pass 1 %d/%d] Downloaded=%d | Queued=%d | Errors=%d",
                            idx,
                            total,
                            downloaded_pass1,
                            len(pending_fallback),
                            errors,
                        )

            if run_fallback and pending_fallback:
                pending_fallback.sort(
                    key=lambda item: (0 if item[1].discovered_landings else 1, item[0].publication_id)
                )
                staging_dir = (self.cfg.paths.publications_raw_dir / ".staging") if self.cfg.save_raw_file else None
                self._fallback_downloader = ArticleDownloader(
                    self.cfg.http,
                    self.cfg.playwright,
                    sources_cfg=self.cfg.sources,
                    circuit_breaker=self.circuit_breaker,
                    quota_guard=self.quota_guard,
                    cache_dir=self.cfg.paths.publications_cache_dir,
                    staging_dir=staging_dir,
                    rate_limited_sources=self._rate_limited_sources,
                    rate_limit_lock=self._rate_limit_lock,
                )
                for idx, (target, pass1_res) in enumerate(pending_fallback, start=1):
                    try:
                        res2 = self._fallback_downloader.download(
                            target,
                            pdf_candidates=[],
                            landing_candidates=pass1_res.discovered_landings,
                            only_sources=["web_scraper"],
                            exclude_sources=self.cfg.filters.exclude_sources or None,
                            run_apis=False,
                            run_fallback=True,
                        )
                        merged_meta = pass1_res.meta
                        merged_meta.merge_from(res2.meta)
                        res2.meta = merged_meta
                        if not res2.success and pass1_res.skipped_sources:
                            res2.skipped_sources = list(dict.fromkeys([*pass1_res.skipped_sources, *res2.skipped_sources]))
                            res2.rate_limited = bool(res2.skipped_sources) or res2.rate_limited
                        self._persist(target, res2, mark_final=True, tracker=tracker)
                        if res2.success:
                            downloaded_pass2 += 1
                        elif res2.skipped_sources or res2.rate_limited:
                            not_collected += 1
                        else:
                            metadata_only += 1
                    except Exception as exc:
                        errors += 1
                        logger.exception("[Pass 2] Failed id=%d (DOI=%s): %s", target.publication_id, target.doi or "none", exc)
                    if idx % 10 == 0 or idx == len(pending_fallback):
                        logger.info(
                            "[Pass 2 %d/%d] Downloaded=%d | MetadataOnly=%d | NotCollected=%d | Errors=%d",
                            idx,
                            len(pending_fallback),
                            downloaded_pass2,
                            metadata_only,
                            not_collected,
                            errors,
                        )

            q_stats = self.quota_guard.stats()
            warnings_summary = tracker.emit_warnings(to_stderr=True)
            all_limited = sorted(self._rate_limited_sources | set(q_stats.get("exhausted_services", {}).keys()))
            summary.update({
                "processed_in_run": total,
                "openalex_prefetched": prefetched_count,
                "downloaded_pass1_api": downloaded_pass1,
                "downloaded_pass2_fallback": downloaded_pass2,
                "downloaded_ok": downloaded_pass1 + downloaded_pass2,
                "metadata_only": metadata_only,
                "not_collected_count": not_collected,
                "errors_count": errors,
                "rate_limited_sources": all_limited,
                "quota_stats": q_stats,
                "not_collected": warnings_summary,
                "warnings": warnings_summary["messages"],
                "archive_stats": self.repo.summary_stats(),
            })
            return summary
        except Exception:
            run_status = "failed"
            raise
        finally:
            tracker.finish(run_status=run_status)
            self._close_all()
            checkpoint_wal(self.cfg.paths.database)
