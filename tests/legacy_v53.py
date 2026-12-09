"""Builds small legacy 53-table (v53) databases for migration tests.

The DDL and the code lookup tables come from fixtures captured from a real v53
database (schema and reference codes only, no collected data). Scenario rows are
inserted here so each test states the situation it depends on.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
TIMESTAMP = "2024-01-01T00:00:00Z"

TYPICAL_PERSON_ID = 10
TYPICAL_WORK_ID = 100
UNNAMED_PERSON_ID = 9001
EXTERNAL_AUTHOR_ONLY_PERSON_ID = 9002
UNNAMED_WORK_ID = 9101
NEGATIVE_SCORE_WORK_ID = 9102

_DEPARTMENT_ORGANIZATION_ID = 3


def build_legacy_v53_database(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript((FIXTURES / "legacy_v53_schema.sql").read_text(encoding="utf-8"))
    conn.executescript((FIXTURES / "legacy_v53_reference_data.sql").read_text(encoding="utf-8"))
    conn.execute("PRAGMA foreign_keys = ON")
    _insert_organizations(conn)
    _insert_typical_person_and_work(conn)
    _insert_edge_case_people(conn)
    _insert_edge_case_works(conn)
    conn.commit()
    conn.close()
    return path


def _entity(conn: sqlite3.Connection, entity_id: int, entity_type: str) -> None:
    conn.execute("INSERT INTO entities VALUES (?, ?, ?)", (entity_id, entity_type, TIMESTAMP))


def _canonical_name(conn, entity_id, raw_name, normalized_name, source="fea_portal") -> None:
    conn.execute(
        "INSERT INTO name_variants (entity_id, raw_name, normalized_name, variant_type_code,"
        " source_system_code, is_canonical, first_seen_at) VALUES (?, ?, ?, 'canonical', ?, 1, ?)",
        (entity_id, raw_name, normalized_name, source, TIMESTAMP),
    )


def _external_id(conn, provider, value, entity_id, entity_type, confidence_bps, source="fea_portal") -> None:
    conn.execute(
        "INSERT INTO external_ids VALUES (?, ?, ?, ?, 'source_asserted', ?, ?, 0, ?)",
        (provider, value, entity_id, entity_type, confidence_bps, source, TIMESTAMP),
    )


def _insert_organizations(conn: sqlite3.Connection) -> None:
    organizations = [
        (1, "university", None, "usp"),
        (2, "faculty_unit", 1, "usp.fea"),
        (_DEPARTMENT_ORGANIZATION_ID, "department", 2, "usp.fea.eae"),
    ]
    for organization_id, org_type, parent_id, code in organizations:
        _entity(conn, organization_id, "organization")
        conn.execute(
            "INSERT INTO organizations (organization_id, organization_type_code, parent_organization_id,"
            " organization_code, updated_at) VALUES (?, ?, ?, ?, ?)",
            (organization_id, org_type, parent_id, code, TIMESTAMP),
        )


def _insert_person(conn: sqlite3.Connection, person_id: int) -> None:
    _entity(conn, person_id, "person")
    conn.execute("INSERT INTO persons (person_id, updated_at) VALUES (?, ?)", (person_id, TIMESTAMP))


def _insert_affiliation(conn, person_id, organization_id, role_code, source="fea_portal") -> None:
    conn.execute(
        "INSERT INTO affiliations (person_id, organization_id, affiliation_role_code, source_system_code)"
        " VALUES (?, ?, ?, ?)",
        (person_id, organization_id, role_code, source),
    )


def _insert_work(conn: sqlite3.Connection, work_id: int, consistency_bps: int = 0) -> None:
    _entity(conn, work_id, "work")
    conn.execute(
        "INSERT INTO works (work_id, work_type_code, discovery_source_system_code, consistency_score_bps,"
        " created_at, updated_at) VALUES (?, 'book', 'crossref', ?, ?, ?)",
        (work_id, consistency_bps, TIMESTAMP, TIMESTAMP),
    )


def _insert_typical_person_and_work(conn: sqlite3.Connection) -> None:
    _insert_person(conn, TYPICAL_PERSON_ID)
    _canonical_name(conn, TYPICAL_PERSON_ID, "Ana Docente", "ana docente")
    _external_id(conn, "orcid", "0000-0002-1825-0097", TYPICAL_PERSON_ID, "person", 9000)
    _insert_affiliation(conn, TYPICAL_PERSON_ID, _DEPARTMENT_ORGANIZATION_ID, "faculty_active")
    for observed_date, cited_by in (("2023-01-01", 10), ("2024-06-01", 25)):
        conn.execute(
            "INSERT INTO person_metric_snapshots VALUES (?, 'openalex', ?, 5, ?, NULL, 3, 2, 1500)",
            (TYPICAL_PERSON_ID, observed_date, cited_by),
        )

    _insert_work(conn, TYPICAL_WORK_ID, consistency_bps=8000)
    _canonical_name(conn, TYPICAL_WORK_ID, "Um Livro", "um livro", source="crossref")
    _external_id(conn, "doi", "10.1/typical", TYPICAL_WORK_ID, "work", 9000, source="crossref")
    for observed_date, cited_by in (("2023-01-01", 1), ("2024-06-01", 7)):
        conn.execute(
            "INSERT INTO work_metric_snapshots VALUES (?, 'openalex', ?, ?, 12, 2500)",
            (TYPICAL_WORK_ID, observed_date, cited_by),
        )
    conn.execute(
        "INSERT INTO work_authorships (work_id, author_position, raw_author_name, normalized_author_name,"
        " person_id, match_method, match_confidence_bps, source_system_code)"
        " VALUES (?, 1, 'Ana Docente', 'ana docente', ?, 'exact_external_id', 8000, 'crossref')",
        (TYPICAL_WORK_ID, TYPICAL_PERSON_ID),
    )
    conn.execute(
        "INSERT INTO work_authorships (work_id, author_position, raw_author_name, normalized_author_name,"
        " source_system_code) VALUES (?, 2, 'Autor Externo', 'autor externo', 'crossref')",
        (TYPICAL_WORK_ID,),
    )


def _insert_edge_case_people(conn: sqlite3.Connection) -> None:
    # No canonical name; two OpenAlex ids (the more confident one must win); student representative only.
    _insert_person(conn, UNNAMED_PERSON_ID)
    _external_id(conn, "openalex_author", "A111", UNNAMED_PERSON_ID, "person", 5000)
    _external_id(conn, "openalex_author", "A222", UNNAMED_PERSON_ID, "person", 9000)
    _insert_affiliation(conn, UNNAMED_PERSON_ID, 1, "student_representative")

    # Discovered by a thesis source and never affiliated with the department.
    _insert_person(conn, EXTERNAL_AUTHOR_ONLY_PERSON_ID)
    _canonical_name(conn, EXTERNAL_AUTHOR_ONLY_PERSON_ID, "Maria Exemplo", "maria exemplo", source="capes")


def _insert_edge_case_works(conn: sqlite3.Connection) -> None:
    # No canonical title, no metrics; two DOIs (the more confident one must win).
    _insert_work(conn, UNNAMED_WORK_ID)
    _external_id(conn, "doi", "10.1/aaa", UNNAMED_WORK_ID, "work", 9000, source="crossref")
    _external_id(conn, "doi", "10.1/bbb", UNNAMED_WORK_ID, "work", 4000, source="crossref")

    # Consistency score at the lower bound.
    _insert_work(conn, NEGATIVE_SCORE_WORK_ID, consistency_bps=-10000)
