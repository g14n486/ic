"""Detect which legacy schema generation a SQLite database uses."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..sql_schema import CORE_DOMAIN_TABLES


def has_v53_schema(db_path: Path) -> bool:
    """Return True if `db_path` exists and uses the legacy 53-table EER schema."""
    if not db_path.exists():
        return False
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        return "entities" in tables and "name_variants" in tables and "source_records" not in tables
    finally:
        conn.close()


def has_json_v13_schema(db_path: Path) -> bool:
    """Return True if `db_path` exists and uses the 13-table schema with legacy `*_json` columns."""
    if not db_path.exists() or has_v53_schema(db_path):
        return False
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if "persons" not in tables:
            return False
        for tbl in CORE_DOMAIN_TABLES:
            if tbl not in tables:
                continue
            cols = [str(r[1]) for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
            if any(col.endswith("_json") for col in cols):
                return True
        return False
    finally:
        conn.close()
