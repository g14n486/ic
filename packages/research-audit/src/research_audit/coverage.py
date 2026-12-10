"""Coverage indicators: what the database contains versus what it should.

Every function takes an open read-only connection and returns plain data, so the
same numbers feed the Markdown report, the quality gates and the tests.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from .failure_reasons import FulltextOutcome, classify_fulltext_outcome

_UNKNOWN_DECADE = "unknown"
_MIN_DECLARED_WORKS_FOR_RECALL_RANKING = 20
_WORST_RECALL_LIMIT = 10


@dataclass(frozen=True)
class FacultyPanel:
    total: int
    with_orcid_and_openalex: int
    with_openalex_only: int
    with_orcid_only: int
    without_strong_id: int
    without_open_affiliation: int
    with_no_collected_work: int


@dataclass(frozen=True)
class IdTierCoverage:
    tier: str
    faculty: int
    works: int

    @property
    def works_per_faculty(self) -> float:
        return self.works / self.faculty if self.faculty else 0.0


@dataclass(frozen=True)
class RecallRow:
    person_id: int
    full_name: str
    declared: int
    stored: int


@dataclass(frozen=True)
class OpenAlexRecall:
    declared_total: int
    recovered_total: int
    worst: list[RecallRow]

    @property
    def recall(self) -> float | None:
        return self.recovered_total / self.declared_total if self.declared_total else None


@dataclass(frozen=True)
class DecadeCoverage:
    decade: str
    works: int
    with_doi: int
    with_abstract: int
    downloaded: int


@dataclass(frozen=True)
class WorkTypeShare:
    work_type: str
    works: int


@dataclass(frozen=True)
class DataQuality:
    works_total: int
    works_without_year: int
    works_with_future_year: int
    duplicate_title_groups: int
    duplicate_title_works: int
    authorships_total: int
    authorships_resolved: int
    authorships_with_affiliation: int
    distinct_confidences_for_name_matches: int


@dataclass(frozen=True)
class SourceFailure:
    source_system: str
    reason_code: str
    count: int


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    return int(conn.execute(sql, params).fetchone()[0] or 0)


def faculty_panel(conn: sqlite3.Connection) -> FacultyPanel:
    row = conn.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(orcid IS NOT NULL AND openalex_id IS NOT NULL) AS both_ids,
               SUM(orcid IS NULL AND openalex_id IS NOT NULL) AS openalex_only,
               SUM(orcid IS NOT NULL AND openalex_id IS NULL) AS orcid_only,
               SUM(orcid IS NULL AND openalex_id IS NULL) AS neither
        FROM persons WHERE is_fea_faculty = 1
        """
    ).fetchone()
    without_open_affiliation = _scalar(
        conn,
        """
        SELECT COUNT(*) FROM persons p
        WHERE p.is_fea_faculty = 1
          AND NOT EXISTS (
              SELECT 1 FROM person_affiliations a WHERE a.person_id = p.person_id AND a.end_date IS NULL
          )
        """,
    )
    without_work = _scalar(
        conn,
        """
        SELECT COUNT(*) FROM persons p
        WHERE p.is_fea_faculty = 1
          AND NOT EXISTS (SELECT 1 FROM work_contributions c WHERE c.person_id = p.person_id)
        """,
    )
    return FacultyPanel(
        total=int(row["total"] or 0),
        with_orcid_and_openalex=int(row["both_ids"] or 0),
        with_openalex_only=int(row["openalex_only"] or 0),
        with_orcid_only=int(row["orcid_only"] or 0),
        without_strong_id=int(row["neither"] or 0),
        without_open_affiliation=without_open_affiliation,
        with_no_collected_work=without_work,
    )


def coverage_by_id_tier(conn: sqlite3.Connection) -> list[IdTierCoverage]:
    rows = conn.execute(
        """
        SELECT CASE WHEN p.orcid IS NOT NULL AND p.openalex_id IS NOT NULL THEN 'orcid+openalex'
                    WHEN p.openalex_id IS NOT NULL THEN 'openalex_only'
                    WHEN p.orcid IS NOT NULL THEN 'orcid_only'
                    ELSE 'no_strong_id' END AS tier,
               COUNT(DISTINCT p.person_id) AS faculty,
               COUNT(DISTINCT c.work_id) AS works
        FROM persons p
        LEFT JOIN work_contributions c ON c.person_id = p.person_id
        WHERE p.is_fea_faculty = 1
        GROUP BY tier ORDER BY tier
        """
    ).fetchall()
    return [IdTierCoverage(r["tier"], int(r["faculty"]), int(r["works"])) for r in rows]


def openalex_recall(conn: sqlite3.Connection) -> OpenAlexRecall:
    """Compare works stored per faculty with the count OpenAlex declares for the same author.

    Recovered works per person are capped at the declared count so a person with
    more stored than declared works cannot hide another person's gap.
    """
    rows = conn.execute(
        """
        SELECT p.person_id, p.full_name, p.works_count AS declared,
               (SELECT COUNT(DISTINCT c.work_id) FROM work_contributions c WHERE c.person_id = p.person_id) AS stored
        FROM persons p
        WHERE p.is_fea_faculty = 1 AND p.works_count IS NOT NULL AND p.works_count > 0
        """
    ).fetchall()
    people = [RecallRow(int(r["person_id"]), r["full_name"], int(r["declared"]), int(r["stored"])) for r in rows]
    declared_total = sum(p.declared for p in people)
    recovered_total = sum(min(p.stored, p.declared) for p in people)
    ranked = sorted(
        (p for p in people if p.declared >= _MIN_DECLARED_WORKS_FOR_RECALL_RANKING),
        key=lambda p: p.stored / p.declared,
    )
    return OpenAlexRecall(declared_total, recovered_total, ranked[:_WORST_RECALL_LIMIT])


def coverage_by_decade(conn: sqlite3.Connection) -> list[DecadeCoverage]:
    rows = conn.execute(
        """
        SELECT CASE WHEN publication_year IS NULL THEN ? ELSE CAST((publication_year / 10) * 10 AS TEXT) END AS decade,
               COUNT(*) AS works,
               SUM(doi IS NOT NULL) AS with_doi,
               SUM(abstract IS NOT NULL AND TRIM(abstract) <> '') AS with_abstract,
               SUM(retrieval_status = 'downloaded') AS downloaded
        FROM works GROUP BY decade ORDER BY decade
        """,
        (_UNKNOWN_DECADE,),
    ).fetchall()
    return [
        DecadeCoverage(r["decade"], int(r["works"]), int(r["with_doi"] or 0), int(r["with_abstract"] or 0), int(r["downloaded"] or 0))
        for r in rows
    ]


def work_type_distribution(conn: sqlite3.Connection) -> list[WorkTypeShare]:
    rows = conn.execute("SELECT work_type, COUNT(*) AS n FROM works GROUP BY work_type ORDER BY n DESC").fetchall()
    return [WorkTypeShare(r["work_type"], int(r["n"])) for r in rows]


def data_quality(conn: sqlite3.Connection, *, reference_year: int) -> DataQuality:
    duplicates = conn.execute(
        "SELECT COUNT(*) AS groups, COALESCE(SUM(n), 0) AS works FROM "
        "(SELECT COUNT(*) AS n FROM works GROUP BY normalized_title HAVING n > 1)"
    ).fetchone()
    return DataQuality(
        works_total=_scalar(conn, "SELECT COUNT(*) FROM works"),
        works_without_year=_scalar(conn, "SELECT COUNT(*) FROM works WHERE publication_year IS NULL"),
        works_with_future_year=_scalar(conn, "SELECT COUNT(*) FROM works WHERE publication_year > ?", (reference_year,)),
        duplicate_title_groups=int(duplicates["groups"]),
        duplicate_title_works=int(duplicates["works"]),
        authorships_total=_scalar(conn, "SELECT COUNT(*) FROM work_contributions WHERE role = 'author'"),
        authorships_resolved=_scalar(
            conn, "SELECT COUNT(*) FROM work_contributions WHERE role = 'author' AND person_id IS NOT NULL"
        ),
        authorships_with_affiliation=_scalar(
            conn,
            "SELECT COUNT(*) FROM work_contributions WHERE role = 'author' "
            "AND raw_affiliation IS NOT NULL AND TRIM(raw_affiliation) <> ''",
        ),
        distinct_confidences_for_name_matches=_scalar(
            conn,
            "SELECT COUNT(DISTINCT match_confidence) FROM work_contributions "
            "WHERE person_id IS NOT NULL AND match_method = 'exact_name_context'",
        ),
    )


def fulltext_outcomes(conn: sqlite3.Connection) -> dict[FulltextOutcome, int]:
    """Count works by what the recorded full-text attempts allow us to conclude."""
    reasons_by_work: dict[int, set[str]] = defaultdict(set)
    for row in conn.execute(
        """
        WITH latest AS (
            SELECT subject_id, source_system, reason_code,
                   ROW_NUMBER() OVER (
                       PARTITION BY subject_id, source_system ORDER BY attempted_at DESC, task_id DESC
                   ) AS rn
            FROM collection_tasks
            WHERE task_type = 'work_fulltext' AND subject_type = 'work' AND status = 'not_collected'
        )
        SELECT subject_id, reason_code FROM latest WHERE rn = 1 AND reason_code IS NOT NULL
        """
    ).fetchall():
        reasons_by_work[int(row["subject_id"])].add(row["reason_code"])

    outcomes = {outcome: 0 for outcome in FulltextOutcome}
    for row in conn.execute("SELECT work_id, retrieval_status FROM works").fetchall():
        reasons = frozenset(reasons_by_work.get(int(row["work_id"]), ()))
        outcomes[classify_fulltext_outcome(row["retrieval_status"] == "downloaded", reasons)] += 1
    return outcomes


def source_failures(conn: sqlite3.Connection) -> list[SourceFailure]:
    """Latest failure per (source, task type, target), grouped by source and reason."""
    rows = conn.execute(
        """
        WITH latest AS (
            SELECT source_system, status, reason_code,
                   ROW_NUMBER() OVER (
                       PARTITION BY source_system, task_type, COALESCE(subject_id, -1), COALESCE(target_key, '')
                       ORDER BY attempted_at DESC, task_id DESC
                   ) AS rn
            FROM collection_tasks
        )
        SELECT source_system, reason_code, COUNT(*) AS n
        FROM latest WHERE rn = 1 AND status = 'not_collected'
        GROUP BY source_system, reason_code ORDER BY n DESC
        """
    ).fetchall()
    return [SourceFailure(r["source_system"], r["reason_code"], int(r["n"])) for r in rows]
