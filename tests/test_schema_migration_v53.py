"""Behavior of the v53 -> 13-table migration, one documented rule per test."""

import sqlite3
from pathlib import Path
from typing import NamedTuple

import pytest
from academic_core.schema_migration import migrate_v53_database_if_needed
from legacy_v53 import (
    EXTERNAL_AUTHOR_ONLY_PERSON_ID,
    NEGATIVE_SCORE_WORK_ID,
    TYPICAL_PERSON_ID,
    TYPICAL_WORK_ID,
    UNNAMED_PERSON_ID,
    UNNAMED_WORK_ID,
    build_legacy_v53_database,
)


class MigratedDatabase(NamedTuple):
    conn: sqlite3.Connection
    counts: dict[str, int]
    path: Path


@pytest.fixture(scope="module")
def migrated(tmp_path_factory):
    db_path = build_legacy_v53_database(tmp_path_factory.mktemp("legacy") / "legacy.sqlite")
    counts = migrate_v53_database_if_needed(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    yield MigratedDatabase(conn, counts, db_path)
    conn.close()


def _person(migrated, person_id):
    return migrated.conn.execute("SELECT * FROM persons WHERE person_id = ?", (person_id,)).fetchone()


def _work(migrated, work_id):
    return migrated.conn.execute("SELECT * FROM works WHERE work_id = ?", (work_id,)).fetchone()


def test_reports_row_counts_of_migrated_entities(migrated):
    counts = migrated.counts
    assert (counts["persons"], counts["works"]) == (3, 3)


def test_creates_backup_and_leaves_no_temporary_file(migrated):
    db_path = migrated.path
    assert db_path.with_name("legacy.v53_backup.sqlite").exists()
    assert not list(db_path.parent.glob("*.migrating*"))


def test_migrated_database_passes_integrity_checks(migrated):
    conn = migrated.conn
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_typical_person_carries_name_department_and_latest_metrics(migrated):
    person = _person(migrated, TYPICAL_PERSON_ID)
    assert person["full_name"] == "Ana Docente"
    assert person["orcid"] == "0000-0002-1825-0097"
    assert person["department_code"] == "usp.fea.eae"
    assert person["is_fea_faculty"] == 1
    assert person["cited_by_count"] == 25  # newest snapshot wins
    assert person["two_year_mean_citedness"] == 1.5  # milli -> float


def test_person_without_canonical_name_gets_placeholder_name(migrated):
    assert _person(migrated, UNNAMED_PERSON_ID)["full_name"] == f"Person {UNNAMED_PERSON_ID}"


def test_most_confident_external_id_becomes_the_primary_one(migrated):
    assert _person(migrated, UNNAMED_PERSON_ID)["openalex_id"] == "A222"
    assert _work(migrated, UNNAMED_WORK_ID)["doi"] == "10.1/aaa"


def test_student_representative_flag_is_set_from_affiliations(migrated):
    assert _person(migrated, UNNAMED_PERSON_ID)["is_student_representative"] == 1
    assert _person(migrated, TYPICAL_PERSON_ID)["is_student_representative"] == 0


def test_person_found_only_by_thesis_source_is_not_fea_faculty(migrated):
    person = _person(migrated, EXTERNAL_AUTHOR_ONLY_PERSON_ID)
    assert (person["is_fea_faculty"], person["discovery_source"]) == (0, "capes")


def test_person_without_external_ids_gets_default_consistency(migrated):
    assert _person(migrated, EXTERNAL_AUTHOR_ONLY_PERSON_ID)["consistency_score"] == 0.35


def test_work_uses_latest_metrics_and_converts_fwci(migrated):
    work = _work(migrated, TYPICAL_WORK_ID)
    assert (work["cited_by_count"], work["reference_count"], work["fwci"]) == (7, 12, 2.5)


def test_work_without_canonical_title_or_metrics_gets_defaults(migrated):
    work = _work(migrated, UNNAMED_WORK_ID)
    assert work["title"] == f"Work {UNNAMED_WORK_ID}"
    assert (work["cited_by_count"], work["reference_count"], work["fwci"]) == (0, None, None)
    assert work["retrieval_status"] == "pending"


def test_consistency_scores_are_converted_from_basis_points(migrated):
    assert _work(migrated, TYPICAL_WORK_ID)["consistency_score"] == 0.8
    assert _work(migrated, NEGATIVE_SCORE_WORK_ID)["consistency_score"] == -1.0


def test_authorships_keep_resolved_and_unresolved_authors(migrated):
    rows = migrated.conn.execute(
        "SELECT person_id, match_confidence FROM work_contributions WHERE work_id = ? ORDER BY position",
        (TYPICAL_WORK_ID,),
    ).fetchall()
    assert [(r["person_id"], r["match_confidence"]) for r in rows] == [(TYPICAL_PERSON_ID, 0.8), (None, None)]
