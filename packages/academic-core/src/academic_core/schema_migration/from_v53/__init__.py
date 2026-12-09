"""Migration from the legacy 53-table EER schema to the 13-table STRICT schema."""

from __future__ import annotations

import sqlite3

from .courses import migrate_collection_tasks, migrate_courses
from .persons import migrate_persons
from .venues import migrate_venues
from .works import migrate_works


def run_migration_steps(
    src_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    now: str,
) -> dict[str, int]:
    persons_n = migrate_persons(src_conn, dst_conn, now)
    venues_n = migrate_venues(src_conn, dst_conn, now)
    works_n = migrate_works(src_conn, dst_conn)
    courses_n, offerings_n = migrate_courses(src_conn, dst_conn)
    tasks_n = migrate_collection_tasks(src_conn, dst_conn)

    integrity = str(dst_conn.execute("PRAGMA integrity_check").fetchone()[0])
    if integrity != "ok":
        raise RuntimeError(f"Migrated database failed PRAGMA integrity_check: {integrity}")
    fk_errors = dst_conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"Migrated database failed PRAGMA foreign_key_check: {len(fk_errors)} errors")

    src_files = int(src_conn.execute("SELECT COUNT(*) FROM work_files").fetchone()[0])
    dst_files = int(dst_conn.execute("SELECT COUNT(*) FROM work_files").fetchone()[0])
    dst_persons = int(dst_conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0])
    dst_venues = int(dst_conn.execute("SELECT COUNT(*) FROM venues").fetchone()[0])
    dst_works = int(dst_conn.execute("SELECT COUNT(*) FROM works").fetchone()[0])
    if (dst_persons, dst_venues, dst_works, dst_files) != (persons_n, venues_n, works_n, src_files):
        raise RuntimeError("Migrated row counts mismatch source counts")

    return {
        "persons": dst_persons,
        "venues": dst_venues,
        "works": dst_works,
        "work_files": dst_files,
        "courses": courses_n,
        "course_offerings": offerings_n,
        "collection_tasks": tasks_n,
    }
