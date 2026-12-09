"""Configuration models and loader for `collect-publications`."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from academic_core.config import WorkspacePaths, load_base_config


@dataclass(slots=True)
class PubHttpSettings:
    user_agent: str
    timeout_seconds: int = 20
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 15.0
    max_retries: int = 1
    retry_backoff_seconds: float = 0.5
    request_delay_seconds: float = 0.25
    max_download_bytes: int = 35 * 1024 * 1024
    max_cache_body_bytes: int = 1_500_000
    safety_reserve_remaining: int = 5
    max_requests_per_source: int = 0
    mailto: str = "pesquisa-fea@usp.br"
    max_workers: int = 6
    use_curl_cffi_fallback: bool = True
    use_extended_sources: bool = True


@dataclass(slots=True)
class PlaywrightSettings:
    enabled: bool = True
    browser: str = "chromium"
    headless: bool = True
    timeout_ms: int = 30_000
    max_urls_per_pub: int = 3


@dataclass(slots=True)
class PublicationFilters:
    departamento_contains: str = ""
    faculty_name_contains: str = ""
    min_year: int = 0
    max_year: int = 9999
    only_with_doi: bool = False
    doi_filter: str = ""
    publication_categories: list[str] = field(default_factory=list)
    corpus_roles: list[str] = field(default_factory=list)
    degree_levels: list[str] = field(default_factory=list)
    student_department_contains: str = ""
    mentor_name_contains: str = ""
    min_consistency_score: float | None = None
    only_sources: list[str] = field(default_factory=list)
    exclude_sources: list[str] = field(default_factory=list)
    only_missing: bool = True
    only_metadata_only: bool = False
    only_not_collected: bool = False
    resolve_openalex_oa_pdf: bool = True
    max_publications: int = 0


@dataclass(slots=True)
class PublicationsConfig:
    paths: WorkspacePaths
    http: PubHttpSettings
    playwright: PlaywrightSettings
    filters: PublicationFilters
    save_raw_file: bool
    sources: dict[str, dict[str, Any]]


def _clean_lower_list(raw_values: Any) -> list[str]:
    return [str(v).strip().lower() for v in (raw_values or []) if str(v).strip()]


def load_publications_config(
    config_path: str | Path | None = None,
    *,
    ensure_dirs: bool = True,
) -> PublicationsConfig:
    paths, base_http, raw = load_base_config(config_path, ensure_dirs=ensure_dirs)
    section = raw.get("publications", {})
    ph = section.get("http", {})
    pw = section.get("playwright", {})
    fl = section.get("filters", {})
    out = section.get("output", {})

    http = PubHttpSettings(
        user_agent=str(ph.get("user_agent", base_http.user_agent)),
        timeout_seconds=int(ph.get("timeout_seconds", base_http.timeout_seconds)),
        connect_timeout_seconds=float(ph.get("connect_timeout_seconds", base_http.connect_timeout_seconds)),
        read_timeout_seconds=float(ph.get("read_timeout_seconds", base_http.read_timeout_seconds)),
        max_retries=int(ph.get("max_retries", base_http.max_retries)),
        retry_backoff_seconds=float(ph.get("retry_backoff_seconds", base_http.retry_backoff_seconds)),
        request_delay_seconds=float(ph.get("request_delay_seconds", base_http.request_delay_seconds)),
        max_download_bytes=int(ph.get("max_download_mb", 35)) * 1024 * 1024,
        max_cache_body_bytes=int(ph.get("max_cache_body_bytes", base_http.max_cache_body_bytes)),
        safety_reserve_remaining=int(ph.get("safety_reserve_remaining", base_http.safety_reserve_remaining)),
        max_requests_per_source=int(ph.get("max_requests_per_source", base_http.max_requests_per_source)),
        mailto=str(ph.get("mailto", base_http.mailto)),
        max_workers=max(1, int(ph.get("max_workers", 6))),
        use_curl_cffi_fallback=bool(ph.get("use_curl_cffi_fallback", True)),
        use_extended_sources=bool(ph.get("use_extended_sources", True)),
    )

    playwright = PlaywrightSettings(
        enabled=bool(pw.get("enabled", True)),
        browser=str(pw.get("browser", "chromium")),
        headless=bool(pw.get("headless", True)),
        timeout_ms=int(pw.get("timeout_ms", 30_000)),
        max_urls_per_pub=int(pw.get("max_urls_per_pub", 3)),
    )

    min_score_raw = fl.get("min_consistency_score")
    filters = PublicationFilters(
        departamento_contains=str(fl.get("departamento_contains", "")),
        faculty_name_contains=str(fl.get("faculty_name_contains", "")),
        min_year=int(fl.get("min_year", 0)),
        max_year=int(fl.get("max_year", 9999)),
        only_with_doi=bool(fl.get("only_with_doi", False)),
        doi_filter=str(fl.get("doi_filter", "")),
        publication_categories=_clean_lower_list(fl.get("publication_categories")),
        corpus_roles=_clean_lower_list(fl.get("corpus_roles")),
        degree_levels=_clean_lower_list(fl.get("degree_levels")),
        student_department_contains=str(fl.get("student_department_contains", "")),
        mentor_name_contains=str(fl.get("mentor_name_contains", "")),
        min_consistency_score=float(min_score_raw) if min_score_raw is not None else None,
        only_sources=_clean_lower_list(fl.get("only_sources")),
        exclude_sources=_clean_lower_list(fl.get("exclude_sources")),
        only_missing=bool(fl.get("only_missing", True)),
        only_metadata_only=bool(fl.get("only_metadata_only", False)),
        resolve_openalex_oa_pdf=bool(fl.get("resolve_openalex_oa_pdf", True)),
        max_publications=int(fl.get("max_publications", 0)),
    )

    sources = {str(k): dict(v) for k, v in (section.get("sources") or {}).items() if isinstance(v, dict)}
    return PublicationsConfig(
        paths=paths,
        http=http,
        playwright=playwright,
        filters=filters,
        save_raw_file=bool(out.get("save_raw_file", True)),
        sources=sources,
    )
