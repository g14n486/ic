"""Recompute persisted consistency scores from audit evidence (E6/D5)."""

import hashlib
import sqlite3

import pytest
from research_audit import rescore
from research_audit.cli import EXIT_OK, EXIT_USAGE, main
from research_audit.database import open_readonly
from research_audit_db import AuditDatabase

ECON_CAREER = "PhD — Universidade de São Paulo Faculdade de Economia Administração e Contabilidade (2016-2020)"
DENTAL_CAREER = "Doutorado em Dentística — Universidade de São Paulo Faculdade de Odontologia de Bauru (1999-2003)"
CLINICAL_TOPIC = "Dental Implant Osseointegration"


@pytest.fixture
def audit_db(tmp_path):
    return AuditDatabase(tmp_path / "audit.sqlite")


def _works(db, person_id, first_id, topic, *, doi=True, count=6):
    for offset in range(count):
        work_id = first_id + offset
        db.add_work(work_id, f"Work {work_id}", primary_topic=topic, doi=f"10.1/{work_id}" if doi else None)
        db.attribute(work_id, person_id)
        db.add_source_record(work_id, "openalex")


def _plan(db):
    db.commit()
    with open_readonly(db.path) as conn:
        return rescore.plan_rescore(conn)


def _after(changes, entity_id):
    return next(c.after for c in changes if c.entity_id == entity_id)


def test_confirmed_person_with_two_ids_and_clean_works_scores_high(audit_db):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", openalex_id="A1", educations=ECON_CAREER)
    _works(audit_db, 1, 100, "Economics and Finance")
    assert _after(_plan(audit_db).persons, 1) == pytest.approx(0.95)


def test_person_without_identifier_keeps_the_name_only_score(audit_db):
    audit_db.add_faculty(1, "Sem Identificador")
    assert _after(_plan(audit_db).persons, 1) == pytest.approx(0.35)


def test_likely_homonym_gets_a_negative_score_and_so_do_their_works(audit_db):
    audit_db.add_faculty(1, "Rodrigo Homonimo", orcid="0000-0001-0002-0002", openalex_id="A1",
                         primary_topic="Dental Materials", primary_field="Dentistry", educations=DENTAL_CAREER)
    _works(audit_db, 1, 100, CLINICAL_TOPIC)
    plan = _plan(audit_db)
    assert _after(plan.persons, 1) < 0.0
    assert all(change.after < 0.0 for change in plan.works)


def test_work_confirmed_by_two_sources_scores_above_single_source_without_doi(audit_db):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", openalex_id="A1", educations=ECON_CAREER)
    _works(audit_db, 1, 100, "Economics and Finance", doi=False)
    audit_db.add_source_record(100, "orcid")
    plan = _plan(audit_db)
    assert _after(plan.works, 100) == pytest.approx(_after(plan.works, 101) + 0.10)


def test_work_with_no_faculty_author_is_scored_as_unknown_author_not_as_distrusted(audit_db):
    audit_db.add_faculty(1, "Ana Economista")
    audit_db.add_work(500, "Orphan", doi="10.1/500")
    audit_db.conn.execute(
        "INSERT INTO work_contributions (contribution_id, work_id, person_id, role, raw_person_name, normalized_person_name,"
        " source_system) VALUES (900, 500, NULL, 'author', 'X', 'x', 'openalex')"
    )
    assert _after(_plan(audit_db).works, 500) == pytest.approx(1.0)  # DOI 0.50 + unknown author 0.30 + authoritative 0.20


def test_second_plan_after_apply_has_no_changes(audit_db):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", openalex_id="A1", educations=ECON_CAREER)
    _works(audit_db, 1, 100, "Economics and Finance")
    plan = _plan(audit_db)
    backup = rescore.apply_rescore(audit_db.path, plan)
    assert backup.exists()
    with open_readonly(audit_db.path) as conn:
        assert rescore.plan_rescore(conn).changed_count == 0


def test_apply_keeps_a_restorable_backup_with_the_old_scores(audit_db):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", openalex_id="A1", educations=ECON_CAREER)
    _works(audit_db, 1, 100, "Economics and Finance")
    plan = _plan(audit_db)
    backup = rescore.apply_rescore(audit_db.path, plan)
    old = sqlite3.connect(backup).execute("SELECT consistency_score FROM persons WHERE person_id = 1").fetchone()[0]
    assert old == 0.35


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_cli_dry_run_never_touches_the_database(audit_db, tmp_path):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", openalex_id="A1", educations=ECON_CAREER)
    _works(audit_db, 1, 100, "Economics and Finance")
    path = audit_db.commit()
    before = _sha(path)
    report = tmp_path / "rescore.md"
    assert main(["rescore", "--db", str(path), "--output", str(report)]) == EXIT_OK
    assert _sha(path) == before
    assert "dry run" in report.read_text(encoding="utf-8").lower()


def test_cli_apply_rewrites_scores_and_reports_the_backup(audit_db, tmp_path, capsys):
    audit_db.add_faculty(1, "Ana Economista", orcid="0000-0001-0002-0001", openalex_id="A1", educations=ECON_CAREER)
    _works(audit_db, 1, 100, "Economics and Finance")
    path = audit_db.commit()
    assert main(["rescore", "--db", str(path), "--apply", "--output", str(tmp_path / "r.md")]) == EXIT_OK
    assert "backup" in capsys.readouterr().err.lower()
    assert sqlite3.connect(path).execute("SELECT consistency_score FROM persons").fetchone()[0] == pytest.approx(0.95)


def test_cli_rejects_a_missing_database(tmp_path):
    assert main(["rescore", "--db", str(tmp_path / "missing.sqlite")]) == EXIT_USAGE
