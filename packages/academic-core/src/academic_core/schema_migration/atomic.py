"""Backup and atomic-swap machinery shared by every schema migration."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from ..sql_schema import FULL_SCHEMA_SQL


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")



def create_backup_if_missing(
    src_conn: sqlite3.Connection,
    db_path: Path,
    *,
    suffix: str = ".v53_backup",
) -> Path:
    backup_path = db_path.with_name(f"{db_path.stem}{suffix}{db_path.suffix}")
    if backup_path.exists():
        return backup_path
    tmp_backup = db_path.with_name(f"{db_path.stem}{suffix}.tmp{db_path.suffix}")
    if tmp_backup.exists():
        tmp_backup.unlink()
    bkp_conn = sqlite3.connect(tmp_backup)
    try:
        src_conn.backup(bkp_conn)
    finally:
        bkp_conn.close()
    os.replace(tmp_backup, backup_path)
    return backup_path



def execute_atomic_sqlite_migration(
    db_path: Path,
    backup_suffix: str,
    migrator: Callable[[sqlite3.Connection, sqlite3.Connection, str], dict[str, int]],
) -> dict[str, int]:
    now = now_iso()
    src_conn = sqlite3.connect(db_path, timeout=30.0)
    src_conn.row_factory = sqlite3.Row
    migrating_path = db_path.with_name(f"{db_path.stem}.migrating{db_path.suffix}")
    if migrating_path.exists():
        migrating_path.unlink()

    dst_conn: sqlite3.Connection | None = None
    try:
        with suppress(sqlite3.Error):
            src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        create_backup_if_missing(src_conn, db_path, suffix=backup_suffix)

        dst_conn = sqlite3.connect(migrating_path, timeout=30.0)
        dst_conn.row_factory = sqlite3.Row
        dst_conn.executescript(FULL_SCHEMA_SQL)
        dst_conn.execute("PRAGMA foreign_keys = ON")

        with dst_conn:
            counts = migrator(src_conn, dst_conn, now)

        dst_conn.close()
        dst_conn = None
        src_conn.close()

        for sidecar in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            with suppress(OSError):
                sidecar.unlink()
        os.replace(migrating_path, db_path)
        return counts
    except Exception:
        if dst_conn is not None:
            with suppress(sqlite3.Error):
                dst_conn.close()
        with suppress(sqlite3.Error):
            src_conn.close()
        with suppress(OSError):
            migrating_path.unlink()
        raise
