"""Lossless idempotent migrations of legacy databases to the current 13-table STRICT schema."""

from __future__ import annotations

from pathlib import Path

from .atomic import execute_atomic_sqlite_migration
from .detection import has_json_v13_schema, has_v53_schema
from .from_json_v13 import migrate_json_v13_steps
from .from_v53 import run_migration_steps


def migrate_v53_database_if_needed(db_path: Path) -> dict[str, int] | None:
    """Losslessly migrate a 53-table EER database to the JSON-free 13-table schema with backup."""
    if not has_v53_schema(db_path):
        return None
    return execute_atomic_sqlite_migration(db_path, ".v53_backup", run_migration_steps)


def migrate_json_v13_database_if_needed(db_path: Path) -> dict[str, int] | None:
    """Losslessly migrate a JSON-v13 13-table database to the JSON-free 13-table schema with backup."""
    if not has_json_v13_schema(db_path):
        return None
    return execute_atomic_sqlite_migration(db_path, ".pre_nojson_backup", migrate_json_v13_steps)


__all__ = [
    "has_json_v13_schema",
    "has_v53_schema",
    "migrate_json_v13_database_if_needed",
    "migrate_v53_database_if_needed",
]
