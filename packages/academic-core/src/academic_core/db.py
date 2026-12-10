"""Unified SQLite connection management, WAL unit-of-work, STRICT schema initialization, and migration."""

from __future__ import annotations

import itertools
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .sql_schema import CORE_DOMAIN_TABLES, FULL_SCHEMA_SQL, SCHEMA_VERSION

ALL_TABLES: tuple[str, ...] = CORE_DOMAIN_TABLES

_METRICS_LOCK = threading.Lock()
_CONNECTIONS_OPENED = 0
_TRANSACTIONS_COMMITTED = 0
_THREAD_STATE = threading.local()
_SAVEPOINT_SEQ = itertools.count(1)


@dataclass(frozen=True, slots=True)
class SqliteMetrics:
    """Thread-safe telemetry counters for SQLite connection and transaction volume."""

    connections_opened: int
    transactions_committed: int


def reset_sqlite_metrics() -> None:
    """Reset process-wide SQLite connection and transaction counters."""
    global _CONNECTIONS_OPENED, _TRANSACTIONS_COMMITTED
    with _METRICS_LOCK:
        _CONNECTIONS_OPENED = 0
        _TRANSACTIONS_COMMITTED = 0


def get_sqlite_metrics() -> SqliteMetrics:
    """Return a snapshot of SQLite connections opened and transactions committed."""
    with _METRICS_LOCK:
        return SqliteMetrics(
            connections_opened=_CONNECTIONS_OPENED,
            transactions_committed=_TRANSACTIONS_COMMITTED,
        )


def _record_connection_opened() -> None:
    global _CONNECTIONS_OPENED
    with _METRICS_LOCK:
        _CONNECTIONS_OPENED += 1


def _record_transaction_committed() -> None:
    global _TRANSACTIONS_COMMITTED
    with _METRICS_LOCK:
        _TRANSACTIONS_COMMITTED += 1


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _active_conns_map() -> dict[Path, sqlite3.Connection]:
    conns = getattr(_THREAD_STATE, "active_conns", None)
    if conns is None:
        conns = {}
        _THREAD_STATE.active_conns = conns
    return conns


def _configure_connection(conn: sqlite3.Connection, timeout: float) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -65536")
    conn.execute("PRAGMA mmap_size = 268435456")
    conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")


def checkpoint_wal(db_path_or_conn: Path | sqlite3.Connection) -> tuple[int, int, int] | None:
    """Truncate the SQLite WAL file cleanly; returns `(busy, log_frames, checkpointed_frames)`."""
    if isinstance(db_path_or_conn, sqlite3.Connection):
        row = db_path_or_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return (int(row[0]), int(row[1]), int(row[2])) if row else None

    db_path = Path(db_path_or_conn)
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return (int(row[0]), int(row[1]), int(row[2])) if row else None
    finally:
        conn.close()


@contextmanager
def _savepoint_scope(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    sp_name = f"uow_sp_{next(_SAVEPOINT_SEQ)}"
    conn.execute(f"SAVEPOINT {sp_name}")
    try:
        yield conn
    except BaseException:
        conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
        conn.execute(f"RELEASE SAVEPOINT {sp_name}")
        raise
    else:
        conn.execute(f"RELEASE SAVEPOINT {sp_name}")


@contextmanager
def sqlite_unit_of_work(
    db_path_or_conn: Path | sqlite3.Connection,
    *,
    timeout: float = 15.0,
    use_savepoint: bool = False,
    checkpoint_on_close: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Composable SQLite unit-of-work reusing an active thread-local connection or opening one."""
    if isinstance(db_path_or_conn, sqlite3.Connection):
        if use_savepoint:
            with _savepoint_scope(db_path_or_conn) as sp_conn:
                yield sp_conn
        else:
            yield db_path_or_conn
        return

    resolved = Path(db_path_or_conn).resolve()
    active = _active_conns_map()
    if resolved in active:
        existing_conn = active[resolved]
        if use_savepoint:
            with _savepoint_scope(existing_conn) as sp_conn:
                yield sp_conn
        else:
            yield existing_conn
        return

    conn = sqlite3.connect(db_path_or_conn, timeout=timeout)
    _record_connection_opened()
    _configure_connection(conn, timeout)
    active[resolved] = conn
    try:
        with conn:
            yield conn
        _record_transaction_committed()
    finally:
        active.pop(resolved, None)
        if checkpoint_on_close:
            with suppress(sqlite3.Error):
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()


@contextmanager
def open_sqlite(
    db_path: Path,
    *,
    timeout: float = 15.0,
    checkpoint_on_close: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection (or participate in the active unit-of-work) with WAL and FKs."""
    with sqlite_unit_of_work(
        db_path,
        timeout=timeout,
        checkpoint_on_close=checkpoint_on_close,
    ) as conn:
        yield conn


def ensure_schema(db_path: Path) -> dict[str, int] | None:
    """Create or migrate `fea_usp_docentes.sqlite` to the simplified 13-table JSON-free STRICT schema."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    from .schema_migration import (
        migrate_json_v13_database_if_needed,
        migrate_v53_database_if_needed,
    )

    migrated = migrate_v53_database_if_needed(db_path)
    migrated_nojson = migrate_json_v13_database_if_needed(db_path)
    with open_sqlite(db_path) as conn:
        conn.executescript(FULL_SCHEMA_SQL)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")  # int constant: PRAGMA takes no bound parameter
        conn.execute("PRAGMA foreign_keys = ON")
    return migrated_nojson if migrated_nojson is not None else migrated


def count_tables(db_path: Path, tables: Sequence[str] = ALL_TABLES) -> dict[str, int]:
    with open_sqlite(db_path) as conn:
        return {name: int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in tables}
