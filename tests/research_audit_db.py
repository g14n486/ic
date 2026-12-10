"""Builds a small current-schema database for research-audit tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from academic_core.sql_schema import FULL_SCHEMA_SQL

TIMESTAMP = "2024-01-01T00:00:00Z"


class AuditDatabase:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.executescript(FULL_SCHEMA_SQL)
        self._next_contribution = 1
        self._next_task = 1

    def add_faculty(
        self,
        person_id: int,
        name: str,
        *,
        orcid: str | None = None,
        openalex_id: str | None = None,
        declared_works: int | None = None,
        primary_topic: str | None = "Economics and Finance",
        open_affiliation: bool = True,
        primary_field: str | None = None,
        educations: str | None = None,
        lattes_id: str | None = None,
    ) -> int:
        normalized = name.lower()
        self.conn.execute(
            "INSERT INTO persons (person_id, full_name, normalized_name, orcid, openalex_id, works_count,"
            " primary_topic, primary_field, educations_summary, lattes_id, discovery_source, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'fea_portal', ?, ?)",
            (person_id, name, normalized, orcid, openalex_id, declared_works, primary_topic, primary_field,
             educations, lattes_id, TIMESTAMP, TIMESTAMP),
        )
        self.conn.execute(
            "INSERT INTO person_affiliations (person_id, organization_name, role_code, end_date, source_system)"
            " VALUES (?, 'FEA-USP', 'faculty_active', ?, 'fea_portal')",
            (person_id, None if open_affiliation else "2020-01-01"),
        )
        return person_id

    def add_orcid_employment(self, person_id: int, organization: str) -> None:
        self.conn.execute(
            "INSERT INTO person_affiliations (person_id, organization_name, role_code, source_system)"
            " VALUES (?, ?, 'employment', 'orcid')",
            (person_id, organization),
        )

    def add_work(
        self,
        work_id: int,
        title: str,
        *,
        year: int | None = 2020,
        work_type: str = "journal_article",
        primary_topic: str | None = "Economics and Finance",
        retrieval_status: str = "pending",
        doi: str | None = None,
        abstract: str | None = None,
    ) -> int:
        self.conn.execute(
            "INSERT INTO works (work_id, title, normalized_title, work_type, publication_year, primary_topic,"
            " retrieval_status, doi, abstract, discovery_source, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'openalex', ?, ?)",
            (work_id, title, title.lower(), work_type, year, primary_topic, retrieval_status, doi, abstract, TIMESTAMP, TIMESTAMP),
        )
        return work_id

    def attribute(self, work_id: int, person_id: int, *, method: str = "exact_name_context", confidence: float = 0.95) -> None:
        self.conn.execute(
            "INSERT INTO work_contributions (contribution_id, work_id, person_id, role, raw_person_name,"
            " normalized_person_name, match_method, match_confidence, source_system)"
            " VALUES (?, ?, ?, 'author', 'N', ?, ?, ?, 'openalex')",
            (self._next_contribution, work_id, person_id, f"author {self._next_contribution}", method, confidence),
        )
        self._next_contribution += 1

    def add_source_record(self, work_id: int, source_system: str) -> None:
        self.conn.execute(
            "INSERT INTO source_records (subject_type, subject_id, source_system, source_key, first_seen_at, last_seen_at)"
            " VALUES ('work', ?, ?, ?, ?, ?)",
            (work_id, source_system, f"work:{work_id}", TIMESTAMP, TIMESTAMP),
        )

    def fail_fulltext(self, work_id: int, source: str, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO collection_tasks (task_id, run_id, pipeline_stage, source_system, task_type, subject_type,"
            " subject_id, status, reason_code, attempted_at)"
            " VALUES (?, 1, 'publications', ?, 'work_fulltext', 'work', ?, 'not_collected', ?, ?)",
            (self._next_task, source, work_id, reason, TIMESTAMP),
        )
        self._next_task += 1

    def commit(self) -> Path:
        self.conn.commit()
        self.conn.close()
        return self.path
