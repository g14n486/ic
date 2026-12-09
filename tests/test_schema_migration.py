import sqlite3

from academic_core.schema_migration import (
    has_json_v13_schema,
    has_v53_schema,
    migrate_json_v13_database_if_needed,
    migrate_v53_database_if_needed,
)
from academic_core.sql_schema import FULL_SCHEMA_SQL


def _create_current_schema_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(FULL_SCHEMA_SQL)
    conn.close()


def test_missing_database_needs_no_migration(tmp_path):
    missing = tmp_path / "absent.sqlite"
    assert not has_v53_schema(missing)
    assert not has_json_v13_schema(missing)
    assert migrate_v53_database_if_needed(missing) is None
    assert migrate_json_v13_database_if_needed(missing) is None


def test_current_schema_database_is_left_untouched(tmp_path):
    db_path = tmp_path / "current.sqlite"
    _create_current_schema_db(db_path)

    assert migrate_v53_database_if_needed(db_path) is None
    assert migrate_json_v13_database_if_needed(db_path) is None
    assert not list(tmp_path.glob("*backup*"))


def test_database_with_json_columns_is_detected_as_json_v13(tmp_path):
    db_path = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE persons (id INTEGER PRIMARY KEY, extras_json TEXT)")
    conn.commit()
    conn.close()

    assert has_json_v13_schema(db_path)
    assert not has_v53_schema(db_path)
