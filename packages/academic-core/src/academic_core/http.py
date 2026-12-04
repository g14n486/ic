"""SQLite HTTP response cache, throttled retry client, and host circuit breaker."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .config import HttpSettings
from .db import open_sqlite

logger = logging.getLogger(__name__)

_TRANSIENT_HOST_ERRORS = ("timed out", "timeout", "connection", "name or service not known", "nodename")


class ApiRateLimitError(RuntimeError):
    """Raised when an external API returns HTTP 429 so callers stop cleanly without storing errors as data."""

    def __init__(self, service: str, url: str, retry_after: str | None = None) -> None:
        self.service = service
        self.url = url
        self.retry_after = retry_after
        super().__init__(f"{service} API rate limit reached (HTTP 429) for {url}")


@dataclass(slots=True)
class CachedResponse:
    url: str
    final_url: str
    status_code: int
    text: str
    content_type: str
    from_cache: bool


class HttpCache:
    """Persistent SQLite cache for HTTP text responses with configurable TTL."""

    def __init__(self, db_path: Path, ttl_hours: int = 168) -> None:
        self.db_path = db_path
        self.ttl_seconds = ttl_hours * 3600
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with open_sqlite(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    method TEXT NOT NULL,
                    url TEXT NOT NULL,
                    final_url TEXT,
                    params_json TEXT,
                    status_code INTEGER NOT NULL,
                    content_type TEXT,
                    body TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    fetched_iso TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_http_cache_url ON http_cache(url);
                """
            )

    @staticmethod
    def make_key(
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> str:
        payload = {"method": method.upper(), "url": url, "params": params or {}, "data": data or {}}
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def get(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        key = self.make_key(method, url, params, data)
        with open_sqlite(self.db_path) as conn:
            row = conn.execute("SELECT * FROM http_cache WHERE cache_key = ?", (key,)).fetchone()
        if not row or (time.time() - row["fetched_at"]) > self.ttl_seconds:
            return None
        return dict(row)

    def set(
        self,
        method: str,
        url: str,
        status_code: int,
        body: str,
        *,
        final_url: str | None = None,
        content_type: str | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        key = self.make_key(method, url, params, data)
        now = time.time()
        iso = datetime.now(UTC).isoformat()
        params_json = json.dumps({"params": params or {}, "data": data or {}}, ensure_ascii=False)
        with open_sqlite(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO http_cache (
                    cache_key, method, url, final_url, params_json,
                    status_code, content_type, body, fetched_at, fetched_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    final_url = excluded.final_url,
                    status_code = excluded.status_code,
                    content_type = excluded.content_type,
                    body = excluded.body,
                    fetched_at = excluded.fetched_at,
                    fetched_iso = excluded.fetched_iso
                """,
                (
                    key,
                    method.upper(),
                    url,
                    final_url or url,
                    params_json,
                    status_code,
                    content_type or "",
                    body,
                    now,
                    iso,
                ),
            )

    def stats(self) -> dict[str, int]:
        with open_sqlite(self.db_path) as conn:
            total = conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
            ok = conn.execute("SELECT COUNT(*) FROM http_cache WHERE status_code = 200").fetchone()[0]
        return {"total_cached_requests": int(total), "status_200": int(ok)}


class CachedHttpClient:
    """Throttled `requests.Session` wrapper backed by `HttpCache`."""

    def __init__(self, settings: HttpSettings, cache: HttpCache, *, use_cache: bool = True) -> None:
        self.settings = settings
        self.cache = cache
        self.use_cache = use_cache
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": settings.user_agent})
        self._last_request_ts = 0.0

    def close(self) -> None:
        self.session.close()

    def _throttle(self) -> None:
        remaining = self.settings.request_delay_seconds - (time.time() - self._last_request_ts)
        if remaining > 0:
            time.sleep(remaining)

    @staticmethod
    def _resolve_encoding(resp: requests.Response, url: str) -> str:
        if resp.encoding and resp.encoding.lower() != "iso-8859-1":
            return resp.encoding
        if "charset=utf-8" in resp.headers.get("Content-Type", "").lower():
            return "utf-8"
        if "jupiterweb" in url or "janus" in url:
            return "iso-8859-1"
        return resp.apparent_encoding or "utf-8"

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> CachedResponse | None:
        verb = method.upper()
        if self.use_cache:
            cached = self.cache.get(verb, url, params=params, data=data)
            if cached is not None:
                return CachedResponse(
                    url=cached["url"],
                    final_url=cached["final_url"] or cached["url"],
                    status_code=int(cached["status_code"]),
                    text=cached["body"],
                    content_type=cached["content_type"] or "",
                    from_cache=True,
                )

        req_timeout = timeout or self.settings.timeout_seconds
        last_error: Exception | None = None

        for attempt in range(1, self.settings.max_retries + 1):
            try:
                self._throttle()
                resp = self.session.request(
                    verb,
                    url,
                    params=params,
                    data=data,
                    headers=headers,
                    timeout=req_timeout,
                )
                self._last_request_ts = time.time()
                resp.encoding = self._resolve_encoding(resp, url)
                content_type = resp.headers.get("Content-Type", "")

                if resp.status_code == 200:
                    self.cache.set(
                        verb,
                        url,
                        resp.status_code,
                        resp.text,
                        final_url=resp.url,
                        content_type=content_type,
                        params=params,
                        data=data,
                    )

                return CachedResponse(
                    url=url,
                    final_url=resp.url,
                    status_code=resp.status_code,
                    text=resp.text,
                    content_type=content_type,
                    from_cache=False,
                )
            except requests.RequestException as exc:
                last_error = exc
                wait = self.settings.retry_backoff_seconds * attempt
                logger.warning("Attempt %d/%d failed for %s: %s (retry in %.1fs)", attempt, self.settings.max_retries, url, exc, wait)
                time.sleep(wait)

        logger.error("Request permanently failed for %s: %s", url, last_error)
        return None

    def get(self, url: str, **kwargs: Any) -> CachedResponse | None:
        return self.request("GET", url, **kwargs)


class HostCircuitBreaker:
    """Thread-safe breaker that skips hosts after consecutive connection/timeout failures."""

    def __init__(self, max_failures: int = 2) -> None:
        self.max_failures = max_failures
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}

    @staticmethod
    def _host(url: str) -> str:
        return (urlparse(url).netloc or "").lower()

    def is_blocked(self, url: str) -> bool:
        host = self._host(url)
        if not host:
            return False
        with self._lock:
            return self._failures.get(host, 0) >= self.max_failures

    def record_failure(self, url: str, error: str | None) -> None:
        if not error or not any(tok in error.lower() for tok in _TRANSIENT_HOST_ERRORS):
            return
        host = self._host(url)
        if not host:
            return
        with self._lock:
            self._failures[host] = self._failures.get(host, 0) + 1

    def record_success(self, url: str) -> None:
        host = self._host(url)
        if not host:
            return
        with self._lock:
            self._failures.pop(host, None)
