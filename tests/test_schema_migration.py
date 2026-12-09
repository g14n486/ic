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


def test_claim_unique_id_returns_each_value_only_once():
    from academic_core.schema_migration.from_v53._shared import claim_unique_id

    claimed: set[str] = set()
    assert claim_unique_id("10.1/abc", claimed) == "10.1/abc"
    assert claim_unique_id("10.1/abc", claimed) is None
    assert claim_unique_id(None, claimed) is None
    assert claim_unique_id("", claimed) is None


def test_bps_to_score_is_clamped_and_rounded():
    from academic_core.schema_migration.from_v53._shared import bps_to_score

    assert bps_to_score(5000) == 0.5
    assert bps_to_score(12345) == 1.0
    assert bps_to_score(-20000) == -1.0
    assert bps_to_score(3333) == 0.3333


def test_first_id_per_provider_keeps_the_best_ranked_id():
    from academic_core.schema_migration.from_v53._shared import first_id_per_provider

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT 'orcid' AS provider_code, '0000-1' AS external_id UNION ALL "
        "SELECT 'orcid', '0000-2' UNION ALL SELECT 'doi', '10.1/x'"
    ).fetchall()

    assert first_id_per_provider(rows) == {"orcid": "0000-1", "doi": "10.1/x"}


def test_failed_migration_leaves_original_database_intact(tmp_path):
    import pytest

    db_path = tmp_path / "broken_legacy.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE persons (id INTEGER PRIMARY KEY, extras_json TEXT)")
    conn.execute("INSERT INTO persons VALUES (1, '{}')")
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.Error):
        migrate_json_v13_database_if_needed(db_path)

    assert not list(tmp_path.glob("*.migrating*"))
    check = sqlite3.connect(db_path)
    assert check.execute("SELECT id, extras_json FROM persons").fetchall() == [(1, "{}")]
    check.close()
    assert has_json_v13_schema(db_path)


def test_migration_is_idempotent_on_already_migrated_database(tmp_path):
    db_path = tmp_path / "current.sqlite"
    _create_current_schema_db(db_path)
    before = db_path.read_bytes()

    assert migrate_v53_database_if_needed(db_path) is None
    assert migrate_json_v13_database_if_needed(db_path) is None
    assert db_path.read_bytes() == before
