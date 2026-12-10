"""Weigh the evidence for and against each faculty member's ORCID/OpenAlex identity.

Homonyms enter when an identifier that belongs to another person is accepted. No single
collected field settles that, so this module lines up independent signals and reports them:

* the ORCID education/employment text (read in Portuguese, Spanish and English);
* the OpenAlex author profile (its main field/topic);
* the topics of the stored works (screened by `attribution`, which derive from the same
  OpenAlex author id and are therefore correlated with the profile signal).

The result is an *evidence sheet for a human decision*, never an automatic verdict, and the
audit never writes to the database. A faculty member with mixed evidence (economics and a
non-economics degree) is not flagged by career text, because economists often changed fields.
"""

from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .attribution import AttributionVerdict, audit_faculty_attribution, person_topic_is_off
from .lexicon import CareerReading, read_career_text

SIGNAL_CAREER_NON_ECONOMICS = "career_non_economics"
SIGNAL_AUTHOR_TOPIC_OFF = "author_topic_off"
SIGNAL_WORKS_OFF_TOPIC = "works_off_topic"
SIGNAL_CAREER_ECONOMICS = "career_economics"
SIGNAL_WORKS_CLEAN = "works_clean"
NOTE_LATTES_PRESENT = "lattes_id_present"

_WORKS_AGAINST = frozenset({AttributionVerdict.LIKELY_WRONG_IDENTITY, AttributionVerdict.PARTIAL_CONTAMINATION})
_LIKELY_HOMONYM_MIN_SIGNALS = 2

REVIEW_COLUMNS = (
    "person_id", "full_name", "status", "signals_against", "signals_supporting", "likely_wrong_source",
    "orcid", "openalex_id", "decision", "reason", "source_checked",
)


class IdentityStatus(StrEnum):
    CONFIRMED = "confirmed"
    UNVERIFIED = "unverified"
    REVIEW = "review"
    LIKELY_HOMONYM = "likely_homonym"


STATUS_LABELS_PT = {
    IdentityStatus.CONFIRMED: "Sem sinal contra, com sinal a favor",
    IdentityStatus.UNVERIFIED: "Sem evidência para nenhum lado",
    IdentityStatus.REVIEW: "Um sinal contra: revisar",
    IdentityStatus.LIKELY_HOMONYM: "Dois ou mais sinais contra: provável homônimo",
}


@dataclass(frozen=True)
class IdentitySignals:
    has_orcid: bool
    has_openalex: bool
    has_lattes: bool
    career: CareerReading
    author_topic_off: bool
    works_verdict: AttributionVerdict


@dataclass(frozen=True)
class IdentityAssessment:
    person_id: int
    full_name: str
    orcid: str | None
    openalex_id: str | None
    status: IdentityStatus
    against: tuple[str, ...]
    supporting: tuple[str, ...]
    notes: tuple[str, ...]
    likely_wrong_source: str | None
    career_terms_against: tuple[str, ...]

    @property
    def needs_decision(self) -> bool:
        return self.status in (IdentityStatus.REVIEW, IdentityStatus.LIKELY_HOMONYM)


def _career_contradicts_economics(career: CareerReading) -> bool:
    # Mixed records (e.g. a biology degree followed by an economics PhD) are not contradictions.
    return bool(career.non_economics_terms) and not career.economics_terms


def _career_confirms_economics(career: CareerReading) -> bool:
    return bool(career.economics_terms)


def signals_against(signals: IdentitySignals) -> tuple[str, ...]:
    found = []
    if _career_contradicts_economics(signals.career):
        found.append(SIGNAL_CAREER_NON_ECONOMICS)
    if signals.author_topic_off:
        found.append(SIGNAL_AUTHOR_TOPIC_OFF)
    if signals.works_verdict in _WORKS_AGAINST:
        found.append(SIGNAL_WORKS_OFF_TOPIC)
    return tuple(found)


def signals_supporting(signals: IdentitySignals) -> tuple[str, ...]:
    found = []
    if _career_confirms_economics(signals.career):
        found.append(SIGNAL_CAREER_ECONOMICS)
    if signals.works_verdict is AttributionVerdict.CLEAN:
        found.append(SIGNAL_WORKS_CLEAN)
    return tuple(found)


def blame_source(signals: IdentitySignals) -> str | None:
    """Which identifier is probably the wrong one, when ORCID text and the OpenAlex profile disagree."""
    orcid_off = _career_contradicts_economics(signals.career)
    orcid_ok = _career_confirms_economics(signals.career)
    if orcid_ok and signals.author_topic_off and signals.has_openalex:
        return "openalex"
    if orcid_off and not signals.author_topic_off and signals.has_openalex and signals.has_orcid:
        return "orcid"
    return None


def decide_status(against: tuple[str, ...], supporting: tuple[str, ...]) -> IdentityStatus:
    if len(against) >= _LIKELY_HOMONYM_MIN_SIGNALS:
        return IdentityStatus.LIKELY_HOMONYM
    if against:
        return IdentityStatus.REVIEW
    return IdentityStatus.CONFIRMED if supporting else IdentityStatus.UNVERIFIED


def assess_signals(signals: IdentitySignals) -> tuple[IdentityStatus, tuple[str, ...], tuple[str, ...], str | None]:
    against, supporting = signals_against(signals), signals_supporting(signals)
    return decide_status(against, supporting), against, supporting, blame_source(signals)


def _orcid_employment_by_person(conn: sqlite3.Connection) -> dict[int, list[str]]:
    employment: dict[int, list[str]] = {}
    rows = conn.execute("SELECT person_id, organization_name FROM person_affiliations WHERE source_system = 'orcid'")
    for row in rows:
        employment.setdefault(int(row["person_id"]), []).append(row["organization_name"] or "")
    return employment


def audit_identities(conn: sqlite3.Connection) -> list[IdentityAssessment]:
    works_verdicts = {f.person_id: f.verdict for f in audit_faculty_attribution(conn)}
    employment = _orcid_employment_by_person(conn)
    people = conn.execute(
        """
        SELECT person_id, full_name, orcid, openalex_id, lattes_id, educations_summary,
               primary_topic, primary_field, primary_domain, topics_summary
        FROM persons WHERE is_fea_faculty = 1 ORDER BY person_id
        """
    ).fetchall()
    assessments = []
    for person in people:
        person_id = int(person["person_id"])
        career = read_career_text(person["educations_summary"], *employment.get(person_id, []))
        signals = IdentitySignals(
            has_orcid=bool(person["orcid"]),
            has_openalex=bool(person["openalex_id"]),
            has_lattes=bool(person["lattes_id"]),
            career=career,
            author_topic_off=person_topic_is_off(person),
            works_verdict=works_verdicts[person_id],
        )
        status, against, supporting, wrong_source = assess_signals(signals)
        assessments.append(
            IdentityAssessment(
                person_id=person_id,
                full_name=person["full_name"],
                orcid=person["orcid"],
                openalex_id=person["openalex_id"],
                status=status,
                against=against,
                supporting=supporting,
                notes=(NOTE_LATTES_PRESENT,) if signals.has_lattes else (),
                likely_wrong_source=wrong_source,
                career_terms_against=career.non_economics_terms if SIGNAL_CAREER_NON_ECONOMICS in against else (),
            )
        )
    return assessments


def export_review_sheet(assessments: list[IdentityAssessment], path: Path) -> int:
    """Write one row per case needing a decision; decision columns start blank for the reviewer."""
    rows = [a for a in assessments if a.needs_decision]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for a in rows:
            writer.writerow(
                {
                    "person_id": a.person_id,
                    "full_name": a.full_name,
                    "status": a.status.value,
                    "signals_against": ";".join(a.against),
                    "signals_supporting": ";".join(a.supporting),
                    "likely_wrong_source": a.likely_wrong_source or "",
                    "orcid": a.orcid or "",
                    "openalex_id": a.openalex_id or "",
                    "decision": "",
                    "reason": "",
                    "source_checked": "",
                }
            )
    return len(rows)
