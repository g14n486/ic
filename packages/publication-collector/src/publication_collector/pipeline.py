"""Two-stage publication pipeline: (1) parallel open APIs -> (2) sequential web_scraper/Playwright fallback."""

from __future__ import annotations

import dataclasses
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from academic_core.config import load_faculty_overrides
from academic_core.http import HostCircuitBreaker

from .config import PlaywrightSettings, PublicationsConfig
from .downloader import ArticleDownloader
from .models import DownloadResult, PublicationMetadata, PublicationTarget
from .repository import PublicationRepository
from .storage import save_raw_publication

logger = logging.getLogger(__name__)


class PublicationsPipeline:
    """Downloads pending publications into raw/<year>/<category>/<doi>.<ext> and updates SQLite."""

    def __init__(self, cfg: PublicationsConfig) -> None:
        self.cfg = cfg
        self.repo = PublicationRepository(
            cfg.paths.database,
            overrides=load_faculty_overrides(cfg.paths.faculty_overrides),
            cache_dir=cfg.paths.publications_cache_dir,
        )
        self.circuit_breaker = HostCircuitBreaker(max_failures=2)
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
            dl = ArticleDownloader(
                self.cfg.http,
                PlaywrightSettings(enabled=False),
                sources_cfg=self.cfg.sources,
                circuit_breaker=self.circuit_breaker,
                cache_dir=self.cfg.paths.publications_cache_dir,
                rate_limited_sources=self._rate_limited_sources,
                rate_limit_lock=self._rate_limit_lock,
            )
            self._thread_local.downloader = dl
            with self._worker_lock:
                self._workers.append(dl)
        return dl

    def _persist(self, target: PublicationTarget, result: DownloadResult, *, mark_final: bool) -> None:
        raw_path = save_raw_publication(
            publication_id=target.publication_id,
            doi=target.doi,
            openalex_id=target.external_id,
            year_folder=target.year_folder,
            publication_category=target.publication_category,
            work_type=target.work_type,
            detected_format=result.detected_format if result.success else "unknown",
            raw_bytes=result.raw_bytes if result.success else b"",
            raw_cache_dir=self.cfg.paths.publications_raw_dir,
            save_raw=self.cfg.save_raw_file and result.success,
        )
        with self._db_lock:
            self.repo.save_outcome(target, result, raw_path=raw_path, mark_final=mark_final)

    def _run_api_pass(self, target: PublicationTarget) -> tuple[PublicationTarget, DownloadResult]:
        dl = self._get_worker_downloader()
        primary_meta = PublicationMetadata()
        pdf_urls: list[str] = []
        landing_urls: list[str] = []
        url_sources: dict[str, str] = {}

        if self.cfg.filters.resolve_openalex_oa_pdf:
            for primary_name in ("openalex", "unpaywall"):
                if not self._is_source_allowed(primary_name):
                    continue
                res = dl.registry.query_named(primary_name, target)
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
        try:
            targets = self.repo.select_targets(self.cfg.filters)
            total = len(targets)
            workers = max(1, min(self.cfg.http.max_workers, total or 1))
            run_fallback = self._is_source_allowed("web_scraper")

            logger.info("Selected %d publications | Pass 1: %d API workers | Pass 2 fallback: %s", total, workers, "on" if run_fallback else "off")

            downloaded_pass1 = 0
            downloaded_pass2 = 0
            metadata_only = 0
            errors = 0
            pending_fallback: list[tuple[PublicationTarget, DownloadResult]] = []

            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {pool.submit(self._run_api_pass, t): t for t in targets}
                for idx, fut in enumerate(as_completed(future_map), start=1):
                    target = future_map[fut]
                    try:
                        _, res = fut.result()
                        if res.success:
                            self._persist(target, res, mark_final=True)
                            downloaded_pass1 += 1
                        elif run_fallback:
                            self._persist(target, res, mark_final=False)
                            pending_fallback.append((target, res))
                        else:
                            self._persist(target, res, mark_final=True)
                            if not res.rate_limited:
                                metadata_only += 1
                    except Exception as exc:
                        errors += 1
                        logger.exception("[Pass 1] Failed id=%d (DOI=%s): %s", target.publication_id, target.doi or "none", exc)
                    if idx % 10 == 0 or idx == total:
                        logger.info("[Pass 1 %d/%d] Downloaded=%d | Queued=%d | Errors=%d", idx, total, downloaded_pass1, len(pending_fallback), errors)

            if run_fallback and pending_fallback:
                self._fallback_downloader = ArticleDownloader(
                    self.cfg.http,
                    self.cfg.playwright,
                    sources_cfg=self.cfg.sources,
                    circuit_breaker=self.circuit_breaker,
                    cache_dir=self.cfg.paths.publications_cache_dir,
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
                        self._persist(target, res2, mark_final=True)
                        if res2.success:
                            downloaded_pass2 += 1
                        elif not res2.rate_limited:
                            metadata_only += 1
                    except Exception as exc:
                        errors += 1
                        logger.exception("[Pass 2] Failed id=%d (DOI=%s): %s", target.publication_id, target.doi or "none", exc)
                    if idx % 10 == 0 or idx == len(pending_fallback):
                        logger.info("[Pass 2 %d/%d] Downloaded=%d | MetadataOnly=%d | Errors=%d", idx, len(pending_fallback), downloaded_pass2, metadata_only, errors)

            summary.update({
                "processed_in_run": total,
                "downloaded_pass1_api": downloaded_pass1,
                "downloaded_pass2_fallback": downloaded_pass2,
                "downloaded_ok": downloaded_pass1 + downloaded_pass2,
                "metadata_only": metadata_only,
                "errors_count": errors,
                "rate_limited_sources": sorted(self._rate_limited_sources),
                "archive_stats": self.repo.summary_stats(),
            })
            return summary
        finally:
            self._close_all()
