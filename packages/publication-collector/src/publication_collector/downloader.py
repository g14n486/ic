"""Layered article downloader (HTTP -> curl_cffi -> extended APIs -> web scraping -> Playwright)."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlparse

import requests
from academic_core.http import (
    HostCircuitBreaker,
    ServiceQuotaGuard,
    classify_request_exception_reason,
)
from requests.adapters import HTTPAdapter

from .browser import PlaywrightFetcher
from .config import PlaywrightSettings, PubHttpSettings
from .models import (
    AttemptLog,
    DownloadResult,
    PublicationMetadata,
    PublicationTarget,
    classify_download_method,
)
from .sources import SourceRegistry, derive_publisher_candidates
from .validation import (
    detect_format,
    extract_html_metadata,
    extract_meta_refresh_url,
    extract_pdf_links,
    validate_article_html,
    validate_xml_or_txt,
)

cffi_requests: Any = None
try:
    from curl_cffi import requests as _cffi_requests

    cffi_requests = _cffi_requests
except ImportError:
    cffi_requests = None

logger = logging.getLogger(__name__)

_OK_STATUSES = (200, 203, 206)
_ESCALATE_STATUSES = (202, 403, 406, 429, 503)
_MIN_PDF_BYTES = 4096


@dataclass(slots=True)
class _RawFetch:
    status: int | None
    final_url: str | None
    content_type: str | None
    raw_bytes: bytes
    error: str | None
    phase: str
    byte_size: int = 0
    sha256: str | None = None
    staging_path: Path | None = None
    head_bytes: bytes = b""


class ArticleDownloader:
    """Thread-local HTTP/curl_cffi/Playwright downloader paired with `SourceRegistry`."""

    def __init__(
        self,
        cfg: PubHttpSettings,
        pw_cfg: PlaywrightSettings | None = None,
        *,
        sources_cfg: dict[str, dict[str, Any]] | None = None,
        circuit_breaker: HostCircuitBreaker | None = None,
        quota_guard: ServiceQuotaGuard | None = None,
        cache_dir: Path | None = None,
        staging_dir: Path | None = None,
        rate_limited_sources: set[str] | None = None,
        rate_limit_lock: threading.Lock | None = None,
    ) -> None:
        self.cfg = cfg
        self.pw_cfg = pw_cfg or PlaywrightSettings(enabled=False)
        self.staging_dir = staging_dir
        self.circuit_breaker = circuit_breaker or HostCircuitBreaker()
        self.quota_guard = quota_guard or ServiceQuotaGuard(
            default_delay_seconds=cfg.request_delay_seconds,
            safety_reserve_remaining=getattr(cfg, "safety_reserve_remaining", 5),
            max_requests_per_source=getattr(cfg, "max_requests_per_source", 0),
        )
        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update({
            "User-Agent": cfg.user_agent,
            "Accept": "application/pdf,text/html,application/xhtml+xml,application/xml,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Upgrade-Insecure-Requests": "1",
        })
        self.registry = SourceRegistry(
            self.session,
            cfg,
            sources_cfg=sources_cfg,
            cache_dir=cache_dir,
            rate_limited_sources=rate_limited_sources,
            rate_limit_lock=rate_limit_lock,
            circuit_breaker=self.circuit_breaker,
            quota_guard=self.quota_guard,
        )
        self.playwright = PlaywrightFetcher(self.pw_cfg, user_agent=cfg.user_agent, max_download_bytes=cfg.max_download_bytes)
        self._host_lock = threading.Lock()
        self._host_next_ts: dict[str, float] = {}

    def close(self) -> None:
        self.session.close()
        self.playwright.close()

    def _throttle(self, url: str = "") -> None:
        delay = float(self.cfg.request_delay_seconds)
        if delay <= 0:
            return
        host = (urlparse(url).netloc or "").lower() or "_default"
        with self._host_lock:
            now = time.monotonic()
            slot = max(now, self._host_next_ts.get(host, 0.0))
            self._host_next_ts[host] = slot + delay
            wait = slot - now
        if wait > 0:
            time.sleep(wait)

    def fetch_http(self, url: str, *, extra_headers: dict[str, str] | None = None) -> _RawFetch:
        if self.circuit_breaker.is_blocked(url):
            return _RawFetch(None, url, None, b"", "Host blocked (consecutive timeouts)", "")
        timeout_pair = (
            min(float(getattr(self.cfg, "connect_timeout_seconds", 5.0)), float(self.cfg.timeout_seconds)),
            float(getattr(self.cfg, "read_timeout_seconds", self.cfg.timeout_seconds)),
        )
        max_attempts = max(1, min(int(self.cfg.max_retries), 2))
        for attempt in range(1, max_attempts + 1):
            try:
                self._throttle(url)
                with self.session.get(
                    url,
                    headers=extra_headers,
                    timeout=timeout_pair,
                    stream=True,
                    allow_redirects=True,
                ) as resp:
                    ct = resp.headers.get("Content-Type", "")
                    self.circuit_breaker.record_success(url)
                    if resp.status_code not in _OK_STATUSES:
                        return _RawFetch(resp.status_code, resp.url, ct, b"", f"HTTP {resp.status_code}", "")

                    hasher = hashlib.sha256()
                    head = bytearray()
                    chunks: list[bytes] = []
                    staged_path: Path | None = None
                    staged_fh: IO[bytes] | None = None
                    total = 0
                    try:
                        for chunk in resp.iter_content(chunk_size=65_536):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > self.cfg.max_download_bytes:
                                if staged_fh is not None:
                                    staged_fh.close()
                                    staged_fh = None
                                if staged_path is not None:
                                    staged_path.unlink(missing_ok=True)
                                return _RawFetch(resp.status_code, resp.url, ct, b"", f"Exceeded {self.cfg.max_download_bytes} byte limit", "")
                            hasher.update(chunk)
                            if len(head) < 65_536:
                                head.extend(chunk[: 65_536 - len(head)])
                            if staged_fh is None and self.staging_dir is not None and not chunks and b"%PDF-" in chunk[:1024]:
                                self.staging_dir.mkdir(parents=True, exist_ok=True)
                                staged_path = self.staging_dir / f"{uuid.uuid4().hex}.part"
                                staged_fh = staged_path.open("wb")
                            if staged_fh is not None:
                                staged_fh.write(chunk)
                            else:
                                chunks.append(chunk)
                        if staged_fh is not None:
                            staged_fh.close()
                            staged_fh = None
                            return _RawFetch(
                                resp.status_code,
                                resp.url,
                                ct,
                                b"",
                                None,
                                "",
                                byte_size=total,
                                sha256=hasher.hexdigest(),
                                staging_path=staged_path,
                                head_bytes=bytes(head),
                            )
                        body = b"".join(chunks)
                        return _RawFetch(
                            resp.status_code,
                            resp.url,
                            ct,
                            body,
                            None,
                            "",
                            byte_size=total,
                            sha256=hasher.hexdigest(),
                            head_bytes=bytes(head),
                        )
                    except Exception:
                        if staged_fh is not None:
                            staged_fh.close()
                        if staged_path is not None:
                            staged_path.unlink(missing_ok=True)
                        raise
            except requests.RequestException as exc:
                reason = classify_request_exception_reason(exc)
                self.circuit_breaker.record_failure(url, reason)
                if attempt < max_attempts:
                    time.sleep(min(float(self.cfg.retry_backoff_seconds), 1.0))
                else:
                    return _RawFetch(None, url, None, b"", str(exc), "")
        return _RawFetch(None, url, None, b"", "Unknown HTTP error", "")

    def fetch_cffi(self, url: str, *, extra_headers: dict[str, str] | None = None) -> _RawFetch:
        if not self.cfg.use_curl_cffi_fallback or cffi_requests is None:
            return _RawFetch(None, url, None, b"", "curl_cffi unavailable", "")
        try:
            self._throttle(url)
            headers = {
                "Accept": "application/pdf,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
                **(extra_headers or {}),
            }
            resp = cffi_requests.get(url, impersonate="chrome", headers=headers, timeout=self.cfg.timeout_seconds, allow_redirects=True)
            ct = resp.headers.get("Content-Type", "")
            if resp.status_code not in _OK_STATUSES:
                return _RawFetch(resp.status_code, str(resp.url), ct, b"", f"HTTP {resp.status_code} (curl_cffi)", "")
            content = resp.content or b""
            if len(content) > self.cfg.max_download_bytes:
                return _RawFetch(resp.status_code, str(resp.url), ct, b"", f"Exceeded {self.cfg.max_download_bytes} byte limit", "")
            return _RawFetch(
                resp.status_code,
                str(resp.url),
                ct,
                content,
                None,
                "",
                byte_size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                head_bytes=content[:65_536],
            )
        except Exception as exc:
            return _RawFetch(None, url, None, b"", f"curl_cffi error: {str(exc)[:180]}", "")

    def download(
        self,
        target: PublicationTarget,
        *,
        pdf_candidates: list[str],
        landing_candidates: list[str],
        url_sources: dict[str, str] | None = None,
        only_sources: list[str] | None = None,
        exclude_sources: list[str] | None = None,
        run_apis: bool = True,
        run_fallback: bool = True,
    ) -> DownloadResult:
        session = _DownloadSession(self, target, url_sources=url_sources)
        return session.run(
            pdf_candidates=pdf_candidates,
            landing_candidates=landing_candidates,
            only_sources=only_sources,
            exclude_sources=exclude_sources,
            run_apis=run_apis,
            run_fallback=run_fallback,
        )


class _DownloadSession:
    """Per-publication state machine executing layered retrieval and anti-stub validation."""

    def __init__(
        self,
        downloader: ArticleDownloader,
        target: PublicationTarget,
        *,
        url_sources: dict[str, str] | None = None,
    ) -> None:
        self.dl = downloader
        self.target = target
        self.url_sources: dict[str, str] = dict(url_sources or {})
        self.meta = PublicationMetadata()
        self.attempts: list[AttemptLog] = []
        self.seen_http: set[str] = set()
        self.seen_cffi: set[str] = set()
        self.playwright_queue: list[str] = []
        self.valid_html_fallback: DownloadResult | None = None
        self.last_reason: str | None = None
        self.saw_rate_limit: bool = False
        self.skipped_sources: list[tuple[str, str]] = []

    def _queue_playwright(self, url: str | None, *, priority: bool = False) -> None:
        if not url or not url.startswith("http") or url in self.playwright_queue:
            return
        if priority:
            self.playwright_queue.insert(0, url)
        else:
            self.playwright_queue.append(url)

    def _resolve_source(self, url: str | None, phase: str) -> str:
        if url and url in self.url_sources:
            return self.url_sources[url]
        low = (phase or "").lower()
        if low.startswith("playwright"):
            return "playwright"
        if "content_negotiation" in low:
            return "doi_negotiation"
        if any(k in low for k in ("scraper", "landing", "discovered_pdf", "meta_refresh")):
            return "web_scraper"
        return "api"

    @staticmethod
    def _has_payload(fetch: _RawFetch) -> bool:
        return bool(fetch.raw_bytes or (fetch.staging_path is not None and fetch.byte_size > 0))

    @staticmethod
    def _payload_size(fetch: _RawFetch) -> int:
        return fetch.byte_size if fetch.byte_size > 0 else len(fetch.raw_bytes)

    @staticmethod
    def _payload_sample(fetch: _RawFetch) -> bytes:
        return fetch.raw_bytes or fetch.head_bytes

    @staticmethod
    def _cleanup_staging(fetch: _RawFetch) -> None:
        if fetch.staging_path is not None:
            fetch.staging_path.unlink(missing_ok=True)
            fetch.staging_path = None

    def _build_success(self, fetch: _RawFetch, origin_url: str, fmt: str, reason: str) -> DownloadResult:
        payload_size = self._payload_size(fetch)
        digest = fetch.sha256 or hashlib.sha256(fetch.raw_bytes).hexdigest()
        self.attempts.append(AttemptLog(
            url=origin_url, phase=fetch.phase, outcome="success", final_url=fetch.final_url,
            http_status=fetch.status, content_type=fetch.content_type, detected_format=fmt,
            bytes_received=payload_size, reason=reason,
        ))
        res = DownloadResult(
            success=True,
            attempts=list(self.attempts),
            final_url=fetch.final_url,
            status_code=fetch.status,
            content_type=fetch.content_type,
            detected_format=fmt,
            raw_bytes=fetch.raw_bytes,
            byte_size=payload_size,
            staging_path=fetch.staging_path,
            sha256=digest,
            download_source=self._resolve_source(origin_url or fetch.final_url, fetch.phase),
            meta=self.meta,
        )
        res.download_method = classify_download_method(res.attempts, True)
        return res

    def _fetch_resilient(self, url: str, phase: str, *, extra_headers: dict[str, str] | None = None) -> _RawFetch:
        fetch = self.dl.fetch_http(url, extra_headers=extra_headers)
        fetch.phase = phase
        should_cffi = (
            self.dl.cfg.use_curl_cffi_fallback
            and cffi_requests is not None
            and url not in self.seen_cffi
            and (fetch.status in _ESCALATE_STATUSES or (fetch.error is not None and fetch.status is None))
        )
        if should_cffi:
            self.seen_cffi.add(url)
            self.attempts.append(AttemptLog(
                url=url, phase=phase, outcome="failed", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type,
                bytes_received=len(fetch.raw_bytes), reason=fetch.error,
            ))
            fetch = self.dl.fetch_cffi(url, extra_headers=extra_headers)
            fetch.phase = f"curl_cffi_{phase}"
        return fetch

    def _try_pdf(self, url: str, phase: str = "pdf_direct", depth: int = 0) -> DownloadResult | None:
        cleaned = (url or "").strip()
        if not cleaned.startswith("http") or cleaned in self.seen_http:
            return None
        self.seen_http.add(cleaned)

        fetch = self._fetch_resilient(cleaned, phase)
        if fetch.error or not self._has_payload(fetch):
            self._cleanup_staging(fetch)
            if fetch.status == 429:
                self.saw_rate_limit = True
                self.skipped_sources.append((self._resolve_source(cleaned, fetch.phase), "http_429"))
            else:
                self.last_reason = fetch.error or "Empty response"
                if fetch.error and ("blocked" in fetch.error.lower() or "timed out" in fetch.error.lower() or "timeout" in fetch.error.lower()):
                    reason_code = "host_circuit_open" if "blocked" in fetch.error.lower() else "read_timeout"
                    self.skipped_sources.append((self._resolve_source(cleaned, fetch.phase), reason_code))
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="failed", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type,
                reason="API rate limit reached (HTTP 429)" if fetch.status == 429 else self.last_reason,
            ))
            if fetch.status in _ESCALATE_STATUSES or (fetch.status is None and self.last_reason and "timeout" not in self.last_reason.lower()):
                self._queue_playwright(fetch.final_url or cleaned, priority=True)
            return None

        payload_size = self._payload_size(fetch)
        fmt = detect_format(fetch.content_type, fetch.final_url, self._payload_sample(fetch))
        if fmt == "pdf" and payload_size >= _MIN_PDF_BYTES:
            return self._build_success(fetch, cleaned, "pdf", "Valid PDF downloaded")

        self._cleanup_staging(fetch)
        if fmt == "html" and depth < 2:
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="rejected", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type, detected_format=fmt,
                bytes_received=payload_size, reason="PDF URL returned HTML; scanning embedded links",
            ))
            self._queue_playwright(fetch.final_url or cleaned, priority=True)
            for nested in extract_pdf_links(fetch.raw_bytes, fetch.final_url or cleaned)[:3]:
                if res := self._try_pdf(nested, phase="discovered_pdf", depth=depth + 1):
                    return res
            return None

        self.last_reason = f"Expected PDF, got {fmt} ({payload_size} bytes)"
        self.attempts.append(AttemptLog(
            url=cleaned, phase=fetch.phase, outcome="rejected", final_url=fetch.final_url,
            http_status=fetch.status, content_type=fetch.content_type, detected_format=fmt,
            bytes_received=payload_size, reason=self.last_reason,
        ))
        return None

    def _try_landing(self, url: str, phase: str = "landing_page", depth: int = 0) -> DownloadResult | None:
        cleaned = (url or "").strip()
        if not cleaned.startswith("http") or cleaned in self.seen_http:
            return None
        self.seen_http.add(cleaned)

        fetch = self._fetch_resilient(cleaned, phase)
        if fetch.error or not self._has_payload(fetch):
            self._cleanup_staging(fetch)
            if fetch.status == 429:
                self.saw_rate_limit = True
                self.skipped_sources.append((self._resolve_source(cleaned, fetch.phase), "http_429"))
            else:
                self.last_reason = fetch.error or "Empty response"
                if fetch.error and ("blocked" in fetch.error.lower() or "timed out" in fetch.error.lower() or "timeout" in fetch.error.lower()):
                    reason_code = "host_circuit_open" if "blocked" in fetch.error.lower() else "read_timeout"
                    self.skipped_sources.append((self._resolve_source(cleaned, fetch.phase), reason_code))
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="failed", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type,
                reason="API rate limit reached (HTTP 429)" if fetch.status == 429 else self.last_reason,
            ))
            if fetch.status in _ESCALATE_STATUSES:
                self._queue_playwright(fetch.final_url or cleaned)
            return None

        payload_size = self._payload_size(fetch)
        fmt = detect_format(fetch.content_type, fetch.final_url, self._payload_sample(fetch))
        if fmt == "pdf" and payload_size >= _MIN_PDF_BYTES:
            return self._build_success(fetch, cleaned, "pdf", "Valid PDF returned by landing page")
        self._cleanup_staging(fetch)

        if fmt in ("xml", "txt"):
            ok, reason = validate_xml_or_txt(fetch.raw_bytes, fmt)
            if ok:
                return self._build_success(fetch, cleaned, fmt, f"Valid full-text {fmt.upper()}")
            self.last_reason = reason
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="rejected", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type, detected_format=fmt,
                bytes_received=len(fetch.raw_bytes), reason=reason,
            ))
            return None

        if fmt != "html":
            self.last_reason = f"Unsupported format: {fmt} ({len(fetch.raw_bytes)} bytes)"
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="rejected", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type, detected_format=fmt,
                bytes_received=len(fetch.raw_bytes), reason=self.last_reason,
            ))
            return None

        if html_meta := extract_html_metadata(fetch.raw_bytes):
            incoming_meta = PublicationMetadata(
                abstract=html_meta.get("abstract"),
                abstract_source="html_meta" if html_meta.get("abstract") else None,
                keywords=html_meta.get("keywords"),
                isbn=html_meta.get("isbn"),
                issn=html_meta.get("issn"),
                publisher=html_meta.get("publisher"),
                jel_codes=html_meta.get("jel_codes"),
            )
            self.meta.merge_from(incoming_meta)

        if depth < 2 and (meta_target := extract_meta_refresh_url(fetch.raw_bytes, fetch.final_url or cleaned)):
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="rejected", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type, detected_format="html",
                bytes_received=len(fetch.raw_bytes), reason=f"Meta-refresh -> {meta_target[:120]}",
            ))
            if cleaned in self.url_sources:
                self.url_sources.setdefault(meta_target, self.url_sources[cleaned])
            self._queue_playwright(meta_target)
            return self._try_landing(meta_target, phase="meta_refresh", depth=depth + 1)

        for pdf_url in extract_pdf_links(fetch.raw_bytes, fetch.final_url or cleaned)[:5]:
            if cleaned in self.url_sources:
                self.url_sources.setdefault(pdf_url, self.url_sources[cleaned])
            if res := self._try_pdf(pdf_url, phase="discovered_pdf"):
                return res

        is_valid, reason = validate_article_html(fetch.raw_bytes, fetch.final_url)
        if is_valid:
            candidate = self._build_success(fetch, cleaned, "html", "Valid full-text HTML")
            if self.valid_html_fallback is None:
                self.valid_html_fallback = candidate
        else:
            self.last_reason = reason
            self.attempts.append(AttemptLog(
                url=cleaned, phase=fetch.phase, outcome="rejected", final_url=fetch.final_url,
                http_status=fetch.status, content_type=fetch.content_type, detected_format="html",
                bytes_received=len(fetch.raw_bytes), reason=reason,
            ))
            self._queue_playwright(fetch.final_url or cleaned)
        return None

    def _try_doi_negotiation(self) -> DownloadResult | None:
        c_doi = self.target.cleaned_doi
        if self.valid_html_fallback is not None or not c_doi:
            return None
        doi_url = f"https://doi.org/{c_doi}"
        fetch = self._fetch_resilient(
            doi_url,
            "content_negotiation",
            extra_headers={"Accept": "application/pdf, application/xml;q=0.9, text/xml;q=0.8"},
        )
        if (
            not fetch.error
            and self._has_payload(fetch)
            and detect_format(fetch.content_type, fetch.final_url, self._payload_sample(fetch)) == "pdf"
            and self._payload_size(fetch) >= _MIN_PDF_BYTES
        ):
            return self._build_success(fetch, doi_url, "pdf", "PDF via DOI content negotiation")
        self._cleanup_staging(fetch)
        return None

    def _run_playwright(self, fallback_urls: list[str]) -> DownloadResult | None:
        if self.valid_html_fallback is not None or not self.dl.playwright.is_enabled:
            return None
        if not self.playwright_queue:
            for url in fallback_urls:
                self._queue_playwright(url)
        pw_res, pw_attempts = self.dl.playwright.fetch_from_urls(self.playwright_queue)
        self.attempts.extend(pw_attempts)
        if pw_res and pw_res.success:
            pw_res.attempts = list(self.attempts)
            pw_res.meta = self.meta
            pw_res.download_method = classify_download_method(pw_res.attempts, True)
            return pw_res
        if pw_attempts:
            self.last_reason = pw_attempts[-1].reason or self.last_reason
        return None

    def _run_fallback_scrape(self, landings: list[str]) -> DownloadResult | None:
        heur_pdfs, heur_landings = derive_publisher_candidates(self.target.doi, landings)
        all_landings = list(dict.fromkeys(landings + heur_landings))
        for p_url in heur_pdfs:
            if res := self._try_pdf(p_url, phase="scraper_heuristic_pdf"):
                return res
        for l_url in all_landings:
            if res := self._try_landing(l_url, phase="scraper_landing"):
                return res
        if res := self._try_doi_negotiation():
            return res
        return self._run_playwright(heur_pdfs + all_landings)

    def run(
        self,
        *,
        pdf_candidates: list[str],
        landing_candidates: list[str],
        only_sources: list[str] | None,
        exclude_sources: list[str] | None,
        run_apis: bool,
        run_fallback: bool,
    ) -> DownloadResult:
        landings = list(landing_candidates)

        if run_apis:
            for p_url in list(dict.fromkeys(pdf_candidates)):
                if res := self._try_pdf(p_url, phase="api_pdf"):
                    return res

            if self.dl.cfg.use_extended_sources:
                ext = self.dl.registry.discover(
                    self.target,
                    phase=None if only_sources else "extended",
                    only_sources=only_sources,
                    exclude_sources=exclude_sources,
                )
                for u, src in ext.url_sources.items():
                    self.url_sources.setdefault(u, src)
                self.skipped_sources.extend(ext.skipped_sources)
                self.meta.merge_from(ext.meta)

                for p_url in ext.pdf_urls:
                    if res := self._try_pdf(p_url, phase="api_pdf"):
                        return res
                for x_url in ext.xml_urls:
                    if res := self._try_landing(x_url, phase="api_xml"):
                        return res
                landings.extend(ext.landing_urls)

        if run_fallback:
            has_scraper = bool(
                self.dl.registry.get_sources(phase="fallback", only_names=only_sources, exclude_names=exclude_sources)
            )
            if has_scraper and (res := self._run_fallback_scrape(list(dict.fromkeys(landings)))):
                return res

        if self.valid_html_fallback is not None:
            self.valid_html_fallback.attempts = list(self.attempts)
            self.valid_html_fallback.meta = self.meta
            self.valid_html_fallback.download_method = classify_download_method(self.attempts, True)
            return self.valid_html_fallback

        dedup_skipped = list(dict.fromkeys(self.skipped_sources))
        rate_limited = self.saw_rate_limit or bool(dedup_skipped)
        return DownloadResult(
            success=False,
            attempts=list(self.attempts),
            error=None if (rate_limited and not self.last_reason) else (self.last_reason or "Full text unavailable (paywall or empty page)"),
            rate_limited=rate_limited,
            skipped_sources=dedup_skipped,
            download_method="metadata_only",
            discovered_landings=list(dict.fromkeys(landings)),
            meta=self.meta,
        )
