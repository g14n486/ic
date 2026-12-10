"""Read-only access to the research database and its provenance fingerprint."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

_CHECKSUM_CHUNK_BYTES = 1 << 20


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open `db_path` without any ability to modify it."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def open_readwrite(db_path: Path) -> sqlite3.Connection:
    """Open `db_path` for the one command that corrects stored values (`rescore --apply`)."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def backup_database(db_path: Path, *, label: str, stamp: str) -> Path:
    """Copy the whole database (WAL included) to `<name>.<label>_<stamp>.sqlite` and return the copy's path."""
    target = db_path.with_name(f"{db_path.stem}.{label}_{stamp}.sqlite")
    if target.exists():
        raise FileExistsError(f"Backup already exists, refusing to overwrite: {target}")
    with sqlite3.connect(db_path) as source, sqlite3.connect(target) as copy:
        source.backup(copy)
    return target


def file_sha256(path: Path) -> str:
    """Fingerprint the exact database file an audit was computed from."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHECKSUM_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()
