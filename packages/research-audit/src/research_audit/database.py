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


def file_sha256(path: Path) -> str:
    """Fingerprint the exact database file an audit was computed from."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHECKSUM_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()
