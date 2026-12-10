"""Identity audit: evidence for and against each faculty's ORCID/OpenAlex identity."""

import csv
import hashlib

import pytest
from research_audit import identity
from research_audit.cli import EXIT_OK, main
from research_audit.database import open_readonly
from research_audit.identity import IdentityStatus
from research_audit_db import AuditDatabase


@pytest.fixture
def audit_db(tmp_path):
    return AuditDatabase(tmp_path / "audit.sqlite")


ECON_CAREER = "PhD — Universidade de São Paulo Faculdade de Economia Administração e Contabilidade (2016-2020)"
DENTAL_CAREER = "Doutorado em Dentística — Universidade de São Paulo Faculdade de Odontologia de Bauru (1999-2003)"
CLINICAL_TOPIC = "Dental Implant Osseointegration"


def _add_works(db: AuditDatabase, person_id: int, first_id: int, topic: str, count: int = 6) -> None:
    for offset in range(count):
        work_id = first_id + offset
        db.add_work(work_id, f"Work {work_id}", primary_topic=topic)
        db.attribute(work_id, person_id)


def _assess(db: AuditDatabase) -> dict[str, identity.IdentityAssessment]:
    db.commit()
    with open_readonly(db.path) as conn:
        return {a.full_name: a for a in identity.audit_identities(conn)}


def test_confirmed_when_career_is_economics_and_nothing_points_elsewhere(audit_db):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", educations=ECON_CAREER)
    assert _assess(audit_db)["Ana Economista"].status is IdentityStatus.CONFIRMED


def test_unverified_when_there_is_no_evidence_either_way(audit_db):
    audit_db.add_faculty(1, "Sem Sinais")
    result = _assess(audit_db)["Sem Sinais"]
    assert result.status is IdentityStatus.UNVERIFIED
    assert result.supporting == () and result.against == ()


def test_portuguese_dentistry_career_is_read_as_evidence_against(audit_db):
    # The accent-insensitive Portuguese vocabulary is what the English-only lexicon missed.
    audit_db.add_faculty(1, "Rodrigo Homonimo", orcid="0000-0001-0002-0002", educations=DENTAL_CAREER)
    result = _assess(audit_db)["Rodrigo Homonimo"]
    assert "career_non_economics" in result.against
    assert result.status is IdentityStatus.REVIEW


def test_two_independent_signals_make_a_likely_homonym(audit_db):
    audit_db.add_faculty(1, "Rodrigo Homonimo", orcid="0000-0001-0002-0002", openalex_id="A1",
                         primary_topic="Dental Materials", primary_field="Dentistry", educations=DENTAL_CAREER)
    _add_works(audit_db, 1, 100, CLINICAL_TOPIC)
    result = _assess(audit_db)["Rodrigo Homonimo"]
    assert result.status is IdentityStatus.LIKELY_HOMONYM
    assert set(result.against) >= {"career_non_economics", "author_topic_off", "works_off_topic"}


def test_economics_career_with_off_topic_openalex_profile_blames_the_openalex_id(audit_db):
    # Danilo-like: the ORCID record says FEA, the OpenAlex author profile is agronomy.
    audit_db.add_faculty(1, "Danilo Like", orcid="0000-0001-0002-0003", openalex_id="A2",
                         primary_topic="Food Science", primary_field="Agricultural and Biological Sciences")
    audit_db.add_orcid_employment(1, "Assistant Professor — Universidade de São Paulo Faculdade de Economia")
    _add_works(audit_db, 1, 200, "Polymer composites and layered hydroxides")
    result = _assess(audit_db)["Danilo Like"]
    assert result.likely_wrong_source == "openalex"
    assert result.status is IdentityStatus.LIKELY_HOMONYM


def test_off_topic_career_with_economics_profile_blames_the_orcid_id(audit_db):
    audit_db.add_faculty(1, "Orcid Wrong", orcid="0000-0001-0002-0004", openalex_id="A3", educations=DENTAL_CAREER)
    assert _assess(audit_db)["Orcid Wrong"].likely_wrong_source == "orcid"


def test_mixed_career_is_not_flagged_because_economists_move_between_fields(audit_db):
    audit_db.add_faculty(1, "Interdisciplinar", orcid="0000-0001-0002-0005",
                         educations="Graduação em Biologia — USP; Doutorado em Economia — FEA-USP")
    result = _assess(audit_db)["Interdisciplinar"]
    assert "career_non_economics" not in result.against
    assert result.status is IdentityStatus.CONFIRMED


def test_lattes_alone_is_listed_but_does_not_confirm_identity(audit_db):
    audit_db.add_faculty(1, "So Lattes", lattes_id="123")
    result = _assess(audit_db)["So Lattes"]
    assert "lattes_id_present" in result.notes
    assert result.status is IdentityStatus.UNVERIFIED


def test_review_sheet_lists_only_cases_needing_a_decision_with_blank_decision_columns(audit_db, tmp_path):
    audit_db.add_faculty(1, "Ok Person", orcid="0000-0001-0002-0006", educations=ECON_CAREER)
    audit_db.add_faculty(2, "Suspeito", orcid="0000-0001-0002-0007", educations=DENTAL_CAREER)
    audit_db.commit()
    with open_readonly(audit_db.path) as conn:
        assessments = identity.audit_identities(conn)
    sheet = tmp_path / "revisao.csv"
    identity.export_review_sheet(assessments, sheet)
    rows = list(csv.DictReader(sheet.open(encoding="utf-8")))
    assert [r["full_name"] for r in rows] == ["Suspeito"]
    assert rows[0]["decision"] == "" and rows[0]["reason"] == "" and rows[0]["source_checked"] == ""


def test_identity_command_writes_report_and_sheet_without_modifying_the_database(audit_db, tmp_path):
    audit_db.add_faculty(1, "Suspeito", orcid="0000-0001-0002-0007", educations=DENTAL_CAREER)
    db_path = audit_db.commit()
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    report, sheet = tmp_path / "identidade.md", tmp_path / "revisao.csv"
    code = main(["identity", "--db", str(db_path), "--output", str(report), "--review-sheet", str(sheet)])
    assert code == EXIT_OK
    assert "Suspeito" in report.read_text(encoding="utf-8")
    assert sheet.exists()
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("status", list(IdentityStatus))
def test_every_status_has_a_report_label(status):
    assert identity.STATUS_LABELS_PT[status]
