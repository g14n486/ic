"""Screen faculty for works that may belong to a homonym.

This is a *screening* instrument, not a verdict. A work is "off-topic" when its topic
text carries clearly clinical, laboratory or engineering vocabulary (see `lexicon.py`),
so it has false positives (a legitimate interdisciplinary paper) and false negatives
(an off-topic paper with none of those stems). The author-level signal comes from the
existing `academic_core` domain check. Every flagged case needs human confirmation before
any override is written to `faculty_overrides.toml`, and the screen's precision must be
measured on the gold set (docs/qualidade/protocolo_validacao.md).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from enum import StrEnum

from academic_core.text import has_relevant_academic_domain

from .lexicon import find_non_economics_terms, has_topic_text

DEFAULT_CONTAMINATION_THRESHOLD = 0.30
DEFAULT_IDENTITY_THRESHOLD = 0.60
DEFAULT_MIN_JUDGED_WORKS = 5
_SAMPLE_WORKS_PER_FINDING = 5


class AttributionVerdict(StrEnum):
    LIKELY_WRONG_IDENTITY = "likely_wrong_identity"  # the author id probably points to another person
    PARTIAL_CONTAMINATION = "partial_contamination"  # right person, some works from a homonym
    PERSON_TOPIC_FLAG_ONLY = "person_topic_flag_only"  # author-level topic is off, too few works to judge
    CLEAN = "clean"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


@dataclass(frozen=True)
class OffTopicWork:
    work_id: int
    title: str
    publication_year: int | None
    primary_topic: str | None
    matched_terms: tuple[str, ...]


@dataclass(frozen=True)
class AttributionFinding:
    person_id: int
    full_name: str
    verdict: AttributionVerdict
    stored_works: int
    judged_works: int
    off_topic_works: int
    person_topic_off: bool
    sample: list[OffTopicWork] = field(default_factory=list)

    @property
    def off_topic_fraction(self) -> float | None:
        return self.off_topic_works / self.judged_works if self.judged_works else None

    @property
    def needs_review(self) -> bool:
        return self.verdict not in (AttributionVerdict.CLEAN, AttributionVerdict.INSUFFICIENT_EVIDENCE)


def classify_attribution(
    *,
    judged_works: int,
    off_topic_works: int,
    person_topic_off: bool,
    contamination_threshold: float = DEFAULT_CONTAMINATION_THRESHOLD,
    identity_threshold: float = DEFAULT_IDENTITY_THRESHOLD,
    min_judged_works: int = DEFAULT_MIN_JUDGED_WORKS,
) -> AttributionVerdict:
    if judged_works < min_judged_works:
        return AttributionVerdict.PERSON_TOPIC_FLAG_ONLY if person_topic_off else AttributionVerdict.INSUFFICIENT_EVIDENCE
    fraction = off_topic_works / judged_works
    if person_topic_off and fraction >= identity_threshold:
        return AttributionVerdict.LIKELY_WRONG_IDENTITY
    if fraction >= contamination_threshold:
        return AttributionVerdict.PARTIAL_CONTAMINATION
    if person_topic_off:
        return AttributionVerdict.PERSON_TOPIC_FLAG_ONLY
    return AttributionVerdict.CLEAN


def _person_topic_is_off(row: sqlite3.Row) -> bool:
    relevant = has_relevant_academic_domain(
        row["primary_topic"],
        field=row["primary_field"],
        domain=row["primary_domain"],
        summary=row["topics_summary"],
    )
    return relevant is False


def audit_faculty_attribution(
    conn: sqlite3.Connection,
    *,
    contamination_threshold: float = DEFAULT_CONTAMINATION_THRESHOLD,
    identity_threshold: float = DEFAULT_IDENTITY_THRESHOLD,
    min_judged_works: int = DEFAULT_MIN_JUDGED_WORKS,
) -> list[AttributionFinding]:
    findings = []
    faculty = conn.execute(
        """
        SELECT person_id, full_name, primary_topic, primary_field, primary_domain, topics_summary
        FROM persons WHERE is_fea_faculty = 1 ORDER BY person_id
        """
    ).fetchall()
    for person in faculty:
        works = conn.execute(
            """
            SELECT DISTINCT w.work_id, w.title, w.publication_year, w.primary_topic, w.topics
            FROM work_contributions c JOIN works w ON w.work_id = c.work_id
            WHERE c.person_id = ? ORDER BY w.work_id
            """,
            (person["person_id"],),
        ).fetchall()
        judged = sum(1 for w in works if has_topic_text(w["primary_topic"], w["topics"]))
        off_topic = [w for w in works if find_non_economics_terms(w["primary_topic"], w["topics"])]
        person_off = _person_topic_is_off(person)
        findings.append(
            AttributionFinding(
                person_id=int(person["person_id"]),
                full_name=person["full_name"],
                verdict=classify_attribution(
                    judged_works=judged,
                    off_topic_works=len(off_topic),
                    person_topic_off=person_off,
                    contamination_threshold=contamination_threshold,
                    identity_threshold=identity_threshold,
                    min_judged_works=min_judged_works,
                ),
                stored_works=len(works),
                judged_works=judged,
                off_topic_works=len(off_topic),
                person_topic_off=person_off,
                sample=[
                    OffTopicWork(
                        int(w["work_id"]),
                        w["title"],
                        w["publication_year"],
                        w["primary_topic"],
                        find_non_economics_terms(w["primary_topic"], w["topics"]),
                    )
                    for w in off_topic[:_SAMPLE_WORKS_PER_FINDING]
                ],
            )
        )
    return findings
