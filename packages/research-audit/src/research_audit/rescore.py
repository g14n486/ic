"""Recompute persisted `consistency_score` values from the audit evidence (taxonomy E6, decision D5).

Collection assigned scores by "has an identifier", so a homonym with a valid ORCID kept 0.95.
Here the score of a person comes from `identity.audit_identities` (independent signals for and
against the stored identity) and the score of a work from its own evidence (DOI, sources that
reported it, topic vocabulary) plus the best-supported faculty member credited with it.

`plan_rescore` is read-only. `apply_rescore` is the only writer: it backs up the database first and
changes nothing but the two score columns (`updated_at` keeps meaning "when the data was collected").
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from academic_core.scoring import (
    INSTITUTIONAL_HANDLE_HOSTS,
    IdentityEvidence,
    compute_person_identity_score,
    compute_publication_consistency_score,
)

from .database import backup_database, open_readwrite
from .identity import IdentityAssessment, audit_identities
from .lexicon import find_non_economics_terms

BACKUP_LABEL = "pre_rescore"
_FALLBACK_SCRAPER_SOURCES = frozenset({"web_scraper", "playwright"})
_SCORE_TOLERANCE = 0.0005  # scores are stored rounded to 3 decimals


@dataclass(frozen=True)
class ScoreChange:
    entity_id: int
    label: str
    before: float
    after: float

    @property
    def changed(self) -> bool:
        return abs(self.after - self.before) >= _SCORE_TOLERANCE


@dataclass(frozen=True)
class RescorePlan:
    persons: list[ScoreChange]
    works: list[ScoreChange]

    @property
    def changed_count(self) -> int:
        return sum(change.changed for change in (*self.persons, *self.works))


def _strong_id_count(person: sqlite3.Row) -> int:
    return sum(bool(person[column]) for column in ("orcid", "openalex_id", "lattes_id"))


def _plan_persons(conn: sqlite3.Connection, assessments: Iterable[IdentityAssessment]) -> list[ScoreChange]:
    stored = {int(row["person_id"]): row for row in conn.execute(
        "SELECT person_id, full_name, orcid, openalex_id, lattes_id, consistency_score FROM persons"
    )}
    changes = []
    for assessment in assessments:
        person = stored[assessment.person_id]
        evidence = IdentityEvidence(
            strong_id_count=_strong_id_count(person),
            supporting_signals=len(assessment.supporting),
            against_signals=len(assessment.against),
        )
        changes.append(
            ScoreChange(assessment.person_id, person["full_name"], float(person["consistency_score"]), compute_person_identity_score(evidence))
        )
    return changes


def _credited_person_ids(conn: sqlite3.Connection) -> dict[int, list[int]]:
    credited: dict[int, list[int]] = {}
    for row in conn.execute("SELECT work_id, person_id FROM work_contributions WHERE person_id IS NOT NULL"):
        credited.setdefault(int(row["work_id"]), []).append(int(row["person_id"]))
    return credited


def _best_faculty_score(person_ids: list[int], person_scores: dict[int, float]) -> float | None:
    """Best-supported credited faculty member; `None` when no faculty member is credited (author unknown)."""
    known = [person_scores[person_id] for person_id in person_ids if person_id in person_scores]
    return max(known) if known else None


def _plan_works(conn: sqlite3.Connection, person_scores: dict[int, float]) -> list[ScoreChange]:
    credited = _credited_person_ids(conn)
    rows = conn.execute(
        """
        SELECT w.work_id, w.title, w.doi, w.source_url, w.publication_year, w.publication_date,
               w.has_title_match_only, w.has_doi_resolved_by_title, w.discovery_source,
               w.primary_topic, w.topics, w.consistency_score,
               (SELECT COUNT(DISTINCT s.source_system) FROM source_records s
                 WHERE s.subject_type = 'work' AND s.subject_id = w.work_id) AS source_count
        FROM works w ORDER BY w.work_id
        """
    )
    changes = []
    for row in rows:
        source_url = (row["source_url"] or "").lower()
        score = compute_publication_consistency_score(
            has_doi=bool(row["doi"]),
            has_institutional_handle=any(host in source_url for host in INSTITUTIONAL_HANDLE_HOSTS),
            faculty_consistency_score=_best_faculty_score(credited.get(int(row["work_id"]), []), person_scores),
            used_fallback_scraper=row["discovery_source"] in _FALLBACK_SCRAPER_SOURCES,
            title_match_only=bool(row["has_title_match_only"]),
            doi_resolved_by_title=bool(row["has_doi_resolved_by_title"]),
            missing_date=row["publication_year"] is None and row["publication_date"] is None,
            corroborating_sources=int(row["source_count"]),
            off_topic=bool(find_non_economics_terms(row["primary_topic"], row["topics"])),
        )
        changes.append(ScoreChange(int(row["work_id"]), row["title"], float(row["consistency_score"]), score))
    return changes


def plan_rescore(conn: sqlite3.Connection) -> RescorePlan:
    """Compute the new scores without writing anything."""
    person_changes = _plan_persons(conn, audit_identities(conn))
    person_scores = {change.entity_id: change.after for change in person_changes}
    return RescorePlan(persons=person_changes, works=_plan_works(conn, person_scores))


def apply_rescore(db_path: Path, plan: RescorePlan) -> Path:
    """Back up the database, then write the changed scores in one transaction; return the backup path."""
    backup = backup_database(db_path, label=BACKUP_LABEL, stamp=datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    with open_readwrite(db_path) as conn, conn:
        conn.executemany(
            "UPDATE persons SET consistency_score = ? WHERE person_id = ?",
            [(change.after, change.entity_id) for change in plan.persons if change.changed],
        )
        conn.executemany(
            "UPDATE works SET consistency_score = ? WHERE work_id = ?",
            [(change.after, change.entity_id) for change in plan.works if change.changed],
        )
    return backup
