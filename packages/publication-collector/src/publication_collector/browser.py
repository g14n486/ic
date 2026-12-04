"""Playwright headless browser fallback for JS/SPA pages and session-mediated PDFs."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from .config import PlaywrightSettings
from .models import AttemptLog, DownloadResult
from .validation import (
    detect_format,
    extract_pdf_links,
    has_captcha_challenge,
    validate_article_html,
)

logger = logging.getLogger(__name__)

_OK_STATUSES = (200, 203, 206)
_MIN_PDF_BYTES = 4096


def _pdf_success(final_url: str, status: int, content_type: str, raw: bytes, attempts: list[AttemptLog]) -> DownloadResult:
    return DownloadResult(
        success=True,
        attempts=list(attempts),
        final_url=final_url,
        status_code=status,
        content_type=content_type,
        detected_format="pdf",
        raw_bytes=raw,
        sha256=hashlib.sha256(raw).hexdigest(),
        download_source="playwright",
    )


class PlaywrightFetcher:
    """Lazy-initialized headless browser for last-resort article retrieval."""

    def __init__(self, cfg: PlaywrightSettings, *, user_agent: str, max_download_bytes: int) -> None:
        self.cfg = cfg
        self.user_agent = user_agent
        self.max_download_bytes = max_download_bytes
        self._pw: Any = None
        self._browser: Any = None
        self._unavailable_reason: str | None = None

    @property
    def is_enabled(self) -> bool:
        return self.cfg.enabled and self._unavailable_reason is None

    def _ensure_browser(self) -> Any | None:
        if not self.is_enabled:
            return None
        if self._browser is not None:
            return self._browser
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            self._unavailable_reason = f"Playwright not installed ({exc})"
            logger.warning("Playwright fallback disabled: %s", self._unavailable_reason)
            return None

        try:
            self._pw = sync_playwright().start()
            launcher = getattr(self._pw, self.cfg.browser, self._pw.chromium)
            launch_args = ["--disable-dev-shm-usage"] if self.cfg.browser == "chromium" else []
            self._browser = launcher.launch(headless=self.cfg.headless, args=launch_args)
            logger.info("Playwright browser started (%s, headless=%s)", self.cfg.browser, self.cfg.headless)
            return self._browser
        except Exception as exc:
            self._unavailable_reason = f"Failed to launch Playwright: {exc}"
            logger.warning("%s", self._unavailable_reason)
            self.close()
            return None

    def close(self) -> None:
        for attr, method in (("_browser", "close"), ("_pw", "stop")):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
                setattr(self, attr, None)

    def _capture_attachment_download(self, page: Any, url: str) -> tuple[bytes, str]:
        with page.expect_download(timeout=self.cfg.timeout_ms) as dl_info:
            try:
                page.goto(url, wait_until="commit", timeout=self.cfg.timeout_ms)
            except Exception:
                pass
        dl = dl_info.value
        dl_path = dl.path()
        if dl_path and Path(dl_path).exists():
            data = Path(dl_path).read_bytes()
            if len(data) <= self.max_download_bytes:
                return data, dl.url or url
        return b"", url

    def _try_discovered_pdfs(
        self,
        context: Any,
        pdf_urls: list[str],
        seen_urls: set[str],
        attempts: list[AttemptLog],
    ) -> DownloadResult | None:
        for pdf_url in pdf_urls[:3]:
            if pdf_url in seen_urls:
                continue
            seen_urls.add(pdf_url)
            try:
                resp = context.request.get(pdf_url, timeout=self.cfg.timeout_ms)
                if resp.status in _OK_STATUSES:
                    body = resp.body()
                    ct = resp.headers.get("content-type", "")
                    if body and _MIN_PDF_BYTES <= len(body) <= self.max_download_bytes and detect_format(ct, resp.url, body) == "pdf":
                        attempts.append(AttemptLog(
                            url=pdf_url, phase="playwright_pdf", outcome="success", final_url=resp.url,
                            http_status=resp.status, content_type=ct, detected_format="pdf",
                            bytes_received=len(body), reason="PDF discovered in rendered DOM via Playwright",
                        ))
                        return _pdf_success(resp.url, resp.status, ct, body, attempts)
                attempts.append(AttemptLog(
                    url=pdf_url, phase="playwright_pdf", outcome="rejected", final_url=resp.url,
                    http_status=resp.status, reason=f"Playwright PDF link returned HTTP {resp.status}",
                ))
            except Exception as exc:
                attempts.append(AttemptLog(
                    url=pdf_url, phase="playwright_pdf", outcome="failed", final_url=pdf_url,
                    reason=f"Playwright PDF fetch error: {str(exc)[:150]}",
                ))
        return None

    def fetch_from_urls(self, urls: list[str]) -> tuple[DownloadResult | None, list[AttemptLog]]:
        attempts: list[AttemptLog] = []
        browser = self._ensure_browser()
        if browser is None:
            return None, attempts

        valid_html_fallback: DownloadResult | None = None
        seen_urls: set[str] = set()
        deduped = list(dict.fromkeys(u.strip() for u in urls if u and u.strip().startswith("http")))[: self.cfg.max_urls_per_pub]

        for url in deduped:
            if url in seen_urls:
                continue
            seen_urls.add(url)
            context = None
            captured_pdf: dict[str, Any] = {}
            try:
                context = browser.new_context(
                    user_agent=self.user_agent,
                    accept_downloads=True,
                    locale="pt-BR",
                    viewport={"width": 1366, "height": 900},
                )
                page = context.new_page()
                page.set_default_timeout(self.cfg.timeout_ms)
                page.route(
                    "**/*",
                    lambda route: route.abort() if route.request.resource_type in ("image", "media", "font") else route.continue_(),
                )

                def _on_response(resp: Any, target: dict[str, Any] = captured_pdf) -> None:
                    if target or resp.status not in _OK_STATUSES:
                        return
                    try:
                        ct = (resp.headers.get("content-type") or "").lower()
                        r_url = resp.url or ""
                        if "application/pdf" in ct or r_url.lower().split("?", 1)[0].endswith(".pdf"):
                            body = resp.body()
                            if body and _MIN_PDF_BYTES <= len(body) <= self.max_download_bytes and body[:1024].lstrip().startswith(b"%PDF"):
                                target.update({"bytes": body, "url": r_url, "status": resp.status, "ct": ct})
                    except Exception:
                        pass

                page.on("response", _on_response)
                nav_status: int | None = None
                nav_ct: str | None = None

                try:
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.timeout_ms)
                    if resp is not None:
                        nav_status, nav_ct = resp.status, resp.headers.get("content-type", "")
                except Exception as nav_exc:
                    if "Download is starting" in str(nav_exc):
                        try:
                            dl_bytes, dl_url = self._capture_attachment_download(page, url)
                        except Exception as dl_exc:
                            attempts.append(AttemptLog(url=url, phase="playwright", outcome="failed", final_url=page.url, reason=f"Playwright download error: {dl_exc}"))
                            continue
                        if dl_bytes and detect_format("application/pdf", dl_url, dl_bytes) == "pdf" and len(dl_bytes) >= _MIN_PDF_BYTES:
                            attempts.append(AttemptLog(
                                url=url, phase="playwright", outcome="success", final_url=dl_url,
                                http_status=200, content_type="application/pdf", detected_format="pdf",
                                bytes_received=len(dl_bytes), reason="PDF downloaded directly via Playwright",
                            ))
                            return _pdf_success(dl_url, 200, "application/pdf", dl_bytes, attempts), attempts
                    else:
                        attempts.append(AttemptLog(url=url, phase="playwright", outcome="failed", final_url=url, reason=f"Playwright navigation error: {str(nav_exc)[:180]}"))
                        continue

                try:
                    page.wait_for_load_state("networkidle", timeout=min(6000, self.cfg.timeout_ms))
                except Exception:
                    pass

                if captured_pdf:
                    raw = captured_pdf["bytes"]
                    attempts.append(AttemptLog(
                        url=url, phase="playwright", outcome="success", final_url=captured_pdf["url"],
                        http_status=captured_pdf["status"], content_type=captured_pdf["ct"],
                        detected_format="pdf", bytes_received=len(raw), reason="PDF intercepted via Playwright",
                    ))
                    return _pdf_success(captured_pdf["url"], captured_pdf["status"], captured_pdf["ct"], raw, attempts), attempts

                final_url = page.url or url
                page_title = ""
                try:
                    page_title = page.title()
                except Exception:
                    pass
                rendered_html = page.content()
                raw_html = rendered_html.encode("utf-8", errors="replace")

                if captcha_reason := has_captcha_challenge(rendered_html, page_title):
                    attempts.append(AttemptLog(
                        url=url, phase="playwright", outcome="rejected", final_url=final_url,
                        http_status=nav_status, content_type=nav_ct, detected_format="html",
                        bytes_received=len(raw_html), reason=captcha_reason,
                    ))
                    continue

                if found_pdf := self._try_discovered_pdfs(context, extract_pdf_links(raw_html, final_url), seen_urls, attempts):
                    return found_pdf, attempts

                is_valid, reason = validate_article_html(raw_html, final_url)
                if is_valid:
                    attempts.append(AttemptLog(
                        url=url, phase="playwright", outcome="success", final_url=final_url,
                        http_status=nav_status or 200, content_type=nav_ct or "text/html",
                        detected_format="html", bytes_received=len(raw_html), reason="Full HTML rendered via Playwright",
                    ))
                    if valid_html_fallback is None:
                        valid_html_fallback = DownloadResult(
                            success=True,
                            attempts=list(attempts),
                            final_url=final_url,
                            status_code=nav_status or 200,
                            content_type=nav_ct or "text/html",
                            detected_format="html",
                            raw_bytes=raw_html,
                            sha256=hashlib.sha256(raw_html).hexdigest(),
                            download_source="playwright",
                        )
                else:
                    attempts.append(AttemptLog(
                        url=url, phase="playwright", outcome="rejected", final_url=final_url,
                        http_status=nav_status, content_type=nav_ct, detected_format="html",
                        bytes_received=len(raw_html), reason=f"Playwright: {reason}",
                    ))
            except Exception as exc:
                attempts.append(AttemptLog(url=url, phase="playwright", outcome="failed", final_url=url, reason=f"Unexpected Playwright error: {str(exc)[:180]}"))
            finally:
                if context is not None:
                    try:
                        context.close()
                    except Exception:
                        pass

        return valid_html_fallback, attempts
