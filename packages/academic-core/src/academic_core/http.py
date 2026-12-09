"""SQLite HTTP response cache, global quota guard, circuit breaker, and fast-fail client."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import zlib
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

from .config import HttpSettings

logger = logging.getLogger(__name__)

_TRANSIENT_HOST_ERRORS = (
    "timed out",
    "timeout",
    "connection",
    "name or service not known",
    "nodename",
    "refused",
)
_QUOTA_REMAINING_HEADERS = (
    "x-ratelimit-remaining",
    "ratelimit-remaining",
    "x-ratelimit-credits-remaining",
    "x-rate-limit-remaining",
)


class ApiRateLimitError(RuntimeError):
    """Raised when an external API reaches HTTP 429 or preventive quota guard."""

    def __init__(
        self,
        service: str,
        url: str,
        retry_after: str | None = None,
        *,
        reason_code: str = "http_429",
    ) -> None:
        self.service = service
        self.url = url
        self.retry_after = retry_after
        self.reason_code = reason_code
        super().__init__(f"{service} quota/rate limit ({reason_code}) for {url}")


class QuotaExhaustedError(ApiRateLimitError):
    """Raised immediately without sleeping when a service hits preventive quota reserve or 429."""


class HostCircuitOpenError(RuntimeError):
    """Raised immediately when a host's circuit breaker is open."""

    def __init__(self, host: str, url: str) -> None:
        self.host = host
        self.url = url
        self.reason_code = "host_circuit_open"
        super().__init__(f"Host circuit breaker open for {host} ({url})")


def classify_request_exception_reason(exc: Exception) -> str:
    """Map network exceptions into normalized `not_collected_reasons` codes."""
    msg = str(exc).lower()
    if "connect timeout" in msg or "connecttimeouterror" in msg:
        return "connect_timeout"
    if "read timed out" in msg or "readtimeout" in msg or "timed out" in msg:
        return "read_timeout"
    return "endpoint_unavailable"


@dataclass(slots=True)
class CachedResponse:
    url: str
    final_url: str
    status_code: int
    text: str
    content_type: str
    from_cache: bool


class HttpCache:
    """Persistent thread-safe SQLite cache for HTTP text responses with zlib body compression."""

    _COMPRESS_THRESHOLD_BYTES = 1024

    def __init__(
        self,
        db_path: Path,
        ttl_hours: int = 168,
        *,
        max_body_bytes: int = 1_500_000,
    ) -> None:
        self.db_path = Path(db_path)
        self.ttl_seconds = ttl_hours * 3600
        self.max_body_bytes = max_body_bytes
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._init_schema()

    def _open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA cache_size = -16384")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._open_conn()
        return self._conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._ensure_conn()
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
                    fetched_iso TEXT NOT NULL,
                    compression TEXT,
                    body_blob BLOB
                );
                CREATE INDEX IF NOT EXISTS idx_http_cache_url ON http_cache(url);
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(http_cache)").fetchall()}
            if "compression" not in cols:
                conn.execute("ALTER TABLE http_cache ADD COLUMN compression TEXT")
            if "body_blob" not in cols:
                conn.execute("ALTER TABLE http_cache ADD COLUMN body_blob BLOB")
            conn.commit()

    def close(self) -> None:
        """Truncate WAL cleanly and close the persistent cache connection."""
        with self._lock:
            if self._conn is not None:
                with suppress(sqlite3.Error):
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self._conn.close()
                self._conn = None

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

    @classmethod
    def _encode_body(cls, body: str) -> tuple[str, str | None, bytes | None]:
        raw = body.encode("utf-8", errors="replace")
        if len(raw) > cls._COMPRESS_THRESHOLD_BYTES:
            compressed = zlib.compress(raw, level=6)
            if len(compressed) < len(raw):
                return "", "zlib", compressed
        return body, None, None

    @staticmethod
    def _decode_row(row: sqlite3.Row) -> dict[str, Any]:
        entry = dict(row)
        if entry.get("compression") == "zlib" and entry.get("body_blob") is not None:
            entry["body"] = zlib.decompress(bytes(entry["body_blob"])).decode("utf-8", errors="replace")
        return entry

    def get(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        key = self.make_key(method, url, params, data)
        with self._lock:
            conn = self._ensure_conn()
            row = conn.execute("SELECT * FROM http_cache WHERE cache_key = ?", (key,)).fetchone()
        if not row or (time.time() - row["fetched_at"]) > self.ttl_seconds:
            return None
        return self._decode_row(row)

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
        if len(body.encode("utf-8", errors="replace")) > self.max_body_bytes:
            return
        key = self.make_key(method, url, params, data)
        now = time.time()
        iso = datetime.now(UTC).isoformat()
        params_json = json.dumps({"params": params or {}, "data": data or {}}, ensure_ascii=False)
        inline_body, compression, body_blob = self._encode_body(body)
        with self._lock:
            conn = self._ensure_conn()
            conn.execute(
                """
                INSERT INTO http_cache (
                    cache_key, method, url, final_url, params_json,
                    status_code, content_type, body, fetched_at, fetched_iso, compression, body_blob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    final_url = excluded.final_url,
                    status_code = excluded.status_code,
                    content_type = excluded.content_type,
                    body = excluded.body,
                    fetched_at = excluded.fetched_at,
                    fetched_iso = excluded.fetched_iso,
                    compression = excluded.compression,
                    body_blob = excluded.body_blob
                """,
                (
                    key,
                    method.upper(),
                    url,
                    final_url or url,
                    params_json,
                    status_code,
                    content_type or "",
                    inline_body,
                    now,
                    iso,
                    compression,
                    body_blob,
                ),
            )
            conn.commit()

    def compact(self, *, purge_expired: bool = False) -> int:
        """Compress legacy uncompressed large cache entries, optionally purge expired rows, and VACUUM."""
        changed = 0
        with self._lock:
            conn = self._ensure_conn()
            if purge_expired:
                cur = conn.execute("DELETE FROM http_cache WHERE (? - fetched_at) > ?", (time.time(), self.ttl_seconds))
                changed += int(cur.rowcount)
            rows = conn.execute(
                """
                SELECT cache_key, body
                FROM http_cache
                WHERE (compression IS NULL OR compression = '')
                  AND length(CAST(body AS BLOB)) > ?
                """,
                (self._COMPRESS_THRESHOLD_BYTES,),
            ).fetchall()
            updates: list[tuple[str, str, bytes, str]] = []
            for row in rows:
                inline_body, compression, body_blob = self._encode_body(str(row["body"]))
                if compression == "zlib" and body_blob is not None:
                    updates.append((inline_body, compression, body_blob, str(row["cache_key"])))
            if updates:
                conn.executemany(
                    "UPDATE http_cache SET body = ?, compression = ?, body_blob = ? WHERE cache_key = ?",
                    updates,
                )
                changed += len(updates)
            conn.commit()
            if changed > 0:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return changed

    def purge_oversized_entries(self, *, max_bytes: int | None = None) -> int:
        """Delete oversized cached payloads (e.g. legacy multi-MB CAPES CSVs) and vacuum."""
        limit = max_bytes if max_bytes is not None else self.max_body_bytes
        with self._lock:
            conn = self._ensure_conn()
            cur = conn.execute(
                "DELETE FROM http_cache WHERE COALESCE(length(body_blob), length(CAST(body AS BLOB))) > ?",
                (limit,),
            )
            deleted = int(cur.rowcount)
            conn.commit()
            if deleted > 0:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return deleted

    def stats(self) -> dict[str, int]:
        with self._lock:
            conn = self._ensure_conn()
            total = conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
            ok = conn.execute("SELECT COUNT(*) FROM http_cache WHERE status_code = 200").fetchone()[0]
        return {"total_cached_requests": int(total), "status_200": int(ok)}


class HostCircuitBreaker:
    """Thread-safe breaker that opens after consecutive connection/timeout failures."""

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

    def record_failure(self, url: str, error: str | None) -> bool:
        """Record failure; returns True if the circuit just opened."""
        if not error or not any(tok in error.lower() for tok in _TRANSIENT_HOST_ERRORS):
            return False
        host = self._host(url)
        if not host:
            return False
        with self._lock:
            new_cnt = self._failures.get(host, 0) + 1
            self._failures[host] = new_cnt
            return new_cnt == self.max_failures

    def record_success(self, url: str) -> None:
        host = self._host(url)
        if not host:
            return
        with self._lock:
            self._failures.pop(host, None)


@dataclass(slots=True)
class _ServiceQuotaState:
    lock: threading.Lock = field(default_factory=threading.Lock)
    next_slot: float = 0.0
    request_count: int = 0
    remaining_quota: int | None = None
    exhausted_reason: str | None = None


class ServiceQuotaGuard:
    """Thread-safe per-service throttle with lock-free slot waits and atomic quota pre-reservation."""

    def __init__(
        self,
        *,
        default_delay_seconds: float = 0.25,
        safety_reserve_remaining: int = 5,
        max_requests_per_source: int = 0,
    ) -> None:
        self.default_delay_seconds = max(0.0, float(default_delay_seconds))
        self.safety_reserve_remaining = max(0, int(safety_reserve_remaining))
        self.max_requests_per_source = max(0, int(max_requests_per_source))
        self._meta_lock = threading.Lock()
        self._services: dict[str, _ServiceQuotaState] = {}

    def _state(self, service: str) -> _ServiceQuotaState:
        with self._meta_lock:
            state = self._services.get(service)
            if state is None:
                state = _ServiceQuotaState()
                self._services[service] = state
            return state

    def is_exhausted(self, service: str) -> str | None:
        state = self._state(service)
        with state.lock:
            return state.exhausted_reason

    def mark_exhausted(self, service: str, reason_code: str) -> None:
        state = self._state(service)
        with state.lock:
            if state.exhausted_reason is None:
                state.exhausted_reason = reason_code

    def acquire(self, service: str, url: str) -> None:
        """Atomically reserve request slot and quota headroom; sleep outside locks until slot time."""
        state = self._state(service)
        with state.lock:
            if state.exhausted_reason is not None:
                raise QuotaExhaustedError(service, url, reason_code=state.exhausted_reason)
            if self.max_requests_per_source > 0 and state.request_count >= self.max_requests_per_source:
                state.exhausted_reason = "rate_limit_preventive"
                raise QuotaExhaustedError(service, url, reason_code="rate_limit_preventive")
            if self.safety_reserve_remaining > 0 and state.remaining_quota is not None:
                if state.remaining_quota <= self.safety_reserve_remaining:
                    state.exhausted_reason = "rate_limit_preventive"
                    raise QuotaExhaustedError(service, url, reason_code="rate_limit_preventive")
                state.remaining_quota -= 1
            now = time.monotonic()
            slot_at = max(now, state.next_slot)
            state.next_slot = slot_at + self.default_delay_seconds
            state.request_count += 1
            wait = slot_at - now
        if wait > 0:
            time.sleep(wait)

    def observe_response(
        self,
        service: str,
        url: str,
        status_code: int,
        headers: dict[str, str] | Any,
    ) -> None:
        """Inspect status and rate-limit headers; trip immediately on 429 or safety reserve breach."""
        lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        retry_after = lowered.get("retry-after")

        if status_code == 429:
            self.mark_exhausted(service, "http_429")
            raise QuotaExhaustedError(service, url, retry_after=retry_after, reason_code="http_429")

        if retry_after and (m := re.search(r"(\d+)", retry_after)) and int(m.group(1)) > 2:
            self.mark_exhausted(service, "rate_limit_preventive")
            raise QuotaExhaustedError(service, url, retry_after=retry_after, reason_code="rate_limit_preventive")

        if self.safety_reserve_remaining > 0:
            state = self._state(service)
            for hname in _QUOTA_REMAINING_HEADERS:
                raw_rem = lowered.get(hname)
                if raw_rem is None:
                    continue
                try:
                    rem = int(float(raw_rem))
                except ValueError:
                    continue
                with state.lock:
                    state.remaining_quota = rem
                    if rem <= self.safety_reserve_remaining:
                        logger.warning(
                            "[QuotaGuard] %s remaining quota (%d) <= safety reserve (%d) — stopping cleanly before limit.",
                            service,
                            rem,
                            self.safety_reserve_remaining,
                        )
                        state.exhausted_reason = "rate_limit_preventive"
                        raise QuotaExhaustedError(service, url, reason_code="rate_limit_preventive")

    def stats(self) -> dict[str, Any]:
        with self._meta_lock:
            items = list(self._services.items())
        req_counts: dict[str, int] = {}
        exhausted: dict[str, str] = {}
        for svc, state in items:
            with state.lock:
                if state.request_count > 0:
                    req_counts[svc] = state.request_count
                if state.exhausted_reason is not None:
                    exhausted[svc] = state.exhausted_reason
        return {
            "requests_by_service": req_counts,
            "exhausted_services": exhausted,
        }


def _infer_service_from_url(url: str) -> str:
    host = (urlparse(url).netloc or "").lower()
    if "openalex.org" in host:
        return "openalex"
    if "orcid.org" in host:
        return "orcid"
    if "repositorio.usp.br" in host:
        return "usp_bdpi"
    if "teses.usp.br" in host:
        return "teses_usp"
    if "bdta.abcd.usp.br" in host:
        return "bdta_usp"
    if "capes.gov.br" in host:
        return "capes"
    if "uspdigital.usp.br" in host:
        return "janus" if "/janus" in url.lower() else "jupiterweb"
    if "fea.usp.br" in host:
        return "fea_portal"
    return host or "http"


class CachedHttpClient:
    """Thread-safe throttled `requests.Session` wrapper with `HttpCache`, `HostCircuitBreaker`, and `ServiceQuotaGuard`."""

    def __init__(
        self,
        settings: HttpSettings,
        cache: HttpCache,
        *,
        use_cache: bool = True,
        circuit_breaker: HostCircuitBreaker | None = None,
        quota_guard: ServiceQuotaGuard | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self.use_cache = use_cache
        self.circuit_breaker = circuit_breaker or HostCircuitBreaker(max_failures=2)
        self.quota_guard = quota_guard or ServiceQuotaGuard(
            default_delay_seconds=settings.request_delay_seconds,
            safety_reserve_remaining=settings.safety_reserve_remaining,
            max_requests_per_source=settings.max_requests_per_source,
        )
        self._lock = threading.Lock()
        self._local = threading.local()
        self._sessions: list[requests.Session] = []
        self.session = self._new_session(settings.user_agent)

    def _new_session(self, user_agent: str) -> requests.Session:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        sess.headers.update({"User-Agent": user_agent})
        with self._lock:
            self._sessions.append(sess)
        return sess

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for sess in sessions:
            sess.close()
        self.cache.close()

    def _get_session(self) -> requests.Session:
        if threading.current_thread() is threading.main_thread():
            return self.session
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = self._new_session(str(self.session.headers.get("User-Agent") or self.settings.user_agent))
            self._local.session = sess
        return sess

    @staticmethod
    def _decode_response_text(resp: requests.Response, url: str) -> str:
        ct = (resp.headers.get("Content-Type") or "").lower()
        if "charset=" in ct:
            return resp.text
        if "jupiterweb" in url or "janus" in url:
            return resp.content.decode("iso-8859-1", errors="replace")
        raw = resp.content or b""
        if not raw:
            return ""
        sample = raw[:65_536]
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                sample.decode(enc)
                return raw.decode(enc, errors="replace")
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | tuple[float, float] | None = None,
        service: str | None = None,
        raise_on_quota: bool = False,
        raise_on_circuit_open: bool = False,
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

        svc = service or _infer_service_from_url(url)
        if self.circuit_breaker.is_blocked(url):
            if raise_on_circuit_open:
                raise HostCircuitOpenError(self.circuit_breaker._host(url), url)
            return None

        try:
            self.quota_guard.acquire(svc, url)
        except QuotaExhaustedError:
            if raise_on_quota:
                raise
            return CachedResponse(
                url=url, final_url=url, status_code=429, text="", content_type="", from_cache=False
            )

        req_timeout: float | tuple[float, float] = (
            timeout
            if timeout is not None
            else (self.settings.connect_timeout_seconds, self.settings.read_timeout_seconds)
        )
        sess = self._get_session()
        max_attempts = max(1, min(2, self.settings.max_retries))
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                resp = sess.request(
                    verb,
                    url,
                    params=params,
                    data=data,
                    headers=headers,
                    timeout=req_timeout,
                )
                self.circuit_breaker.record_success(url)
                content_type = resp.headers.get("Content-Type", "")
                try:
                    self.quota_guard.observe_response(svc, url, resp.status_code, resp.headers)
                except QuotaExhaustedError:
                    if raise_on_quota:
                        raise
                    return CachedResponse(
                        url=url,
                        final_url=resp.url,
                        status_code=429 if resp.status_code == 429 else resp.status_code,
                        text="",
                        content_type=content_type,
                        from_cache=False,
                    )

                body_text = self._decode_response_text(resp, url)
                if resp.status_code == 200 and self.use_cache:
                    self.cache.set(
                        verb,
                        url,
                        resp.status_code,
                        body_text,
                        final_url=resp.url,
                        content_type=content_type,
                        params=params,
                        data=data,
                    )

                return CachedResponse(
                    url=url,
                    final_url=resp.url,
                    status_code=resp.status_code,
                    text=body_text,
                    content_type=content_type,
                    from_cache=False,
                )
            except QuotaExhaustedError:
                raise
            except requests.RequestException as exc:
                last_error = exc
                opened = self.circuit_breaker.record_failure(url, str(exc))
                is_timeout = isinstance(exc, (requests.ConnectTimeout, requests.ReadTimeout))
                if opened or is_timeout or attempt >= max_attempts:
                    logger.warning("Request failed cleanly for %s: %s", url, exc)
                    if opened and raise_on_circuit_open:
                        raise HostCircuitOpenError(self.circuit_breaker._host(url), url) from exc
                    return None
                time.sleep(min(0.3, self.settings.retry_backoff_seconds))

        logger.error("Request permanently failed for %s: %s", url, last_error)
        return None

    def get(self, url: str, **kwargs: Any) -> CachedResponse | None:
        return self.request("GET", url, **kwargs)
