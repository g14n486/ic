"""Shared infrastructure and domain primitives for the FEA-USP academic research monorepo."""

from .audit import run_database_audit
from .config import (
    FacultyOverrides,
    HttpSettings,
    WorkspacePaths,
    load_base_config,
    load_faculty_overrides,
    load_toml,
)
from .db import (
    ALL_TABLES,
    checkpoint_wal,
    count_tables,
    ensure_schema,
    open_sqlite,
    sqlite_unit_of_work,
    utc_now_iso,
)
from .http import ApiRateLimitError, CachedHttpClient, CachedResponse, HostCircuitBreaker, HttpCache
from .logging import configure_logging
from .scoring import (
    clamp_score,
    compute_faculty_consistency_score,
    compute_mentorship_consistency_score,
    compute_publication_consistency_score,
    legacy_confidence_to_score,
)

__all__ = [
    "ALL_TABLES",
    "ApiRateLimitError",
    "CachedHttpClient",
    "CachedResponse",
    "FacultyOverrides",
    "HostCircuitBreaker",
    "HttpCache",
    "HttpSettings",
    "WorkspacePaths",
    "checkpoint_wal",
    "clamp_score",
    "compute_faculty_consistency_score",
    "compute_mentorship_consistency_score",
    "compute_publication_consistency_score",
    "configure_logging",
    "count_tables",
    "ensure_schema",
    "legacy_confidence_to_score",
    "load_base_config",
    "load_faculty_overrides",
    "load_toml",
    "open_sqlite",
    "run_database_audit",
    "sqlite_unit_of_work",
    "utc_now_iso",
]
