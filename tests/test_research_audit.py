"""Research-audit behavior: failure semantics, attribution screening, coverage, gold set and CLI."""

import csv
import sqlite3

import pytest
from research_audit import attribution, coverage, gold
from research_audit.cli import EXIT_GATE_FAILED, EXIT_OK, main
from research_audit.database import open_readonly
from research_audit.failure_reasons import (
    FailureNature,
    FulltextOutcome,
    classify_failure,
    classify_fulltext_outcome,
)
from research_audit.gates import GateThresholds, evaluate_gates
from research_audit.lexicon import find_non_economics_terms, has_topic_text
from research_audit_db import AuditDatabase

CURRENT_YEAR = 2026


@pytest.fixture
def audit_db(tmp_path):
    return AuditDatabase(tmp_path / "audit.sqlite")


# --- failure semantics -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "nature"),
    [
        ("http_429", FailureNature.TRANSIENT),
        ("host_circuit_open", FailureNature.TRANSIENT),
        ("read_timeout", FailureNature.TRANSIENT),
        ("http_error", FailureNature.PERMANENT),
        ("endpoint_unavailable", FailureNature.PERMANENT),
        ("parse_error", FailureNature.DEFECT),
        ("something_new", FailureNature.DEFECT),  # unknown codes get investigated, never trusted
    ],
)
def test_failure_reasons_are_classified_by_what_they_allow_us_to_conclude(reason, nature):
    assert classify_failure(reason) is nature


@pytest.mark.parametrize(
    ("downloaded", "reasons", "outcome"),
    [
        (True, {"http_429"}, FulltextOutcome.DOWNLOADED),
        (False, set(), FulltextOutcome.UNTRIED),
        (False, {"http_429", "endpoint_unavailable"}, FulltextOutcome.RETRYABLE),
        (False, {"http_error", "endpoint_unavailable"}, FulltextOutcome.EXHAUSTED),
        (False, {"parse_error", "http_error"}, FulltextOutcome.DEFECTIVE),
        (False, {"parse_error", "http_429"}, FulltextOutcome.RETRYABLE),
    ],
)
def test_fulltext_outcome_never_calls_a_transiently_failed_work_unavailable(downloaded, reasons, outcome):
    assert classify_fulltext_outcome(downloaded, frozenset(reasons)) is outcome


# --- attribution screening ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("judged", "off", "person_off", "verdict"),
    [
        (50, 45, True, attribution.AttributionVerdict.LIKELY_WRONG_IDENTITY),
        (38, 12, False, attribution.AttributionVerdict.PARTIAL_CONTAMINATION),  # right person, homonym works
        (50, 45, False, attribution.AttributionVerdict.PARTIAL_CONTAMINATION),
        (50, 3, True, attribution.AttributionVerdict.PERSON_TOPIC_FLAG_ONLY),
        (50, 3, False, attribution.AttributionVerdict.CLEAN),
        (4, 4, True, attribution.AttributionVerdict.PERSON_TOPIC_FLAG_ONLY),  # too few works to judge
        (4, 4, False, attribution.AttributionVerdict.INSUFFICIENT_EVIDENCE),
    ],
)
def test_attribution_verdict_separates_wrong_identity_from_partial_contamination(judged, off, person_off, verdict):
    assert attribution.classify_attribution(judged_works=judged, off_topic_works=off, person_topic_off=person_off) is verdict


def test_audit_flags_faculty_whose_works_are_mostly_off_topic(audit_db):
    audit_db.add_faculty(1, "Clean Economist", openalex_id="A1")
    audit_db.add_faculty(2, "Surgeon Homonym", openalex_id="A2", primary_topic="Colorectal Cancer Surgical Treatments")
    for work_id in range(10, 16):
        audit_db.add_work(work_id, f"Econ paper {work_id}")
        audit_db.attribute(work_id, 1)
    for work_id in range(20, 26):
        audit_db.add_work(work_id, f"Surgery paper {work_id}", primary_topic="Colorectal Cancer Surgical Treatments")
        audit_db.attribute(work_id, 2)
    audit_db.commit()

    with open_readonly(audit_db.path) as conn:
        findings = {f.full_name: f for f in attribution.audit_faculty_attribution(conn)}

    assert findings["Clean Economist"].verdict is attribution.AttributionVerdict.CLEAN
    surgeon = findings["Surgeon Homonym"]
    assert surgeon.verdict is attribution.AttributionVerdict.LIKELY_WRONG_IDENTITY
    assert (surgeon.off_topic_works, surgeon.judged_works) == (6, 6)
    assert surgeon.needs_review and len(surgeon.sample) == 5


def test_works_without_topic_are_not_counted_as_off_topic(audit_db):
    audit_db.add_faculty(1, "Sparse Metadata", openalex_id="A1")
    for work_id in range(10, 20):
        audit_db.add_work(work_id, f"Untagged {work_id}", primary_topic=None)
        audit_db.attribute(work_id, 1)
    audit_db.commit()

    with open_readonly(audit_db.path) as conn:
        (finding,) = attribution.audit_faculty_attribution(conn)

    assert (finding.judged_works, finding.off_topic_works) == (0, 0)
    assert finding.verdict is attribution.AttributionVerdict.INSUFFICIENT_EVIDENCE


# --- coverage ----------------------------------------------------------------------------------


@pytest.fixture
def populated_db(audit_db):
    audit_db.add_faculty(1, "Both Ids", orcid="0000-0001-0002-0003", openalex_id="A1", declared_works=10)
    audit_db.add_faculty(2, "Openalex Only", openalex_id="A2", declared_works=20)
    audit_db.add_faculty(3, "No Ids")
    audit_db.add_faculty(4, "Departed", open_affiliation=False)
    for work_id in (10, 11, 12):
        audit_db.add_work(work_id, f"Both {work_id}", year=2021, doi=f"10.1/{work_id}", abstract="text")
        audit_db.attribute(work_id, 1)
    audit_db.add_work(13, "Old", year=1995, retrieval_status="downloaded")
    audit_db.attribute(13, 1)
    audit_db.add_work(14, "Undated", year=None)
    audit_db.add_work(15, "Future", year=CURRENT_YEAR + 1)
    audit_db.add_work(16, "Duplicate Title", year=2000)
    audit_db.add_work(17, "Duplicate Title", year=2001)
    audit_db.fail_fulltext(10, "openalex", "http_429")
    audit_db.fail_fulltext(11, "crossref", "http_error")
    audit_db.fail_fulltext(11, "core", "endpoint_unavailable")
    audit_db.fail_fulltext(12, "core", "parse_error")
    audit_db.commit()
    return audit_db


def test_faculty_panel_exposes_survivorship_and_missing_ids(populated_db):
    with open_readonly(populated_db.path) as conn:
        panel = coverage.faculty_panel(conn)
    assert panel.total == 4
    assert (panel.with_orcid_and_openalex, panel.with_openalex_only, panel.without_strong_id) == (1, 1, 2)
    assert panel.without_open_affiliation == 1
    assert panel.with_no_collected_work == 3


def test_openalex_recall_caps_each_person_at_declared_count(populated_db):
    with open_readonly(populated_db.path) as conn:
        recall = coverage.openalex_recall(conn)
    # Both Ids: declared 10, stored 4 -> 4; Openalex Only: declared 20, stored 0 -> 0.
    assert (recall.declared_total, recall.recovered_total) == (30, 4)
    assert recall.recall == pytest.approx(4 / 30)


def test_coverage_by_id_tier_shows_works_per_faculty_gap(populated_db):
    with open_readonly(populated_db.path) as conn:
        tiers = {t.tier: t for t in coverage.coverage_by_id_tier(conn)}
    assert tiers["orcid+openalex"].works_per_faculty == 4.0
    assert tiers["openalex_only"].works_per_faculty == 0.0


def test_coverage_by_decade_keeps_undated_works_visible(populated_db):
    with open_readonly(populated_db.path) as conn:
        decades = {d.decade: d for d in coverage.coverage_by_decade(conn)}
    assert decades["unknown"].works == 1
    assert decades["2020"].with_doi == 3 and decades["2020"].with_abstract == 3
    assert decades["1990"].downloaded == 1


def test_data_quality_reports_anomalies_and_missing_affiliation_signal(populated_db):
    with open_readonly(populated_db.path) as conn:
        quality = coverage.data_quality(conn, reference_year=CURRENT_YEAR)
    assert (quality.works_without_year, quality.works_with_future_year) == (1, 1)
    assert (quality.duplicate_title_groups, quality.duplicate_title_works) == (1, 2)
    assert quality.authorships_with_affiliation == 0
    assert quality.distinct_confidences_for_name_matches == 1


def test_fulltext_outcomes_separate_transient_defective_and_exhausted_failures(populated_db):
    with open_readonly(populated_db.path) as conn:
        outcomes = coverage.fulltext_outcomes(conn)
    assert outcomes[FulltextOutcome.RETRYABLE] == 1  # work 10: 429
    assert outcomes[FulltextOutcome.EXHAUSTED] == 1  # work 11: both sources answered definitively
    assert outcomes[FulltextOutcome.DEFECTIVE] == 1  # work 12: our parser
    assert outcomes[FulltextOutcome.DOWNLOADED] == 1  # work 13
    assert outcomes[FulltextOutcome.UNTRIED] == 4  # works 14-17 have no recorded attempt


def test_fulltext_outcomes_cover_every_work_exactly_once(populated_db):
    with open_readonly(populated_db.path) as conn:
        assert sum(coverage.fulltext_outcomes(conn).values()) == 8


# --- gates -------------------------------------------------------------------------------------


def test_gates_report_each_violated_threshold(populated_db):
    with open_readonly(populated_db.path) as conn:
        recall = coverage.openalex_recall(conn)
        outcomes = coverage.fulltext_outcomes(conn)
    violations = evaluate_gates(
        GateThresholds(min_openalex_recall=0.8, max_retryable_share=0.05, max_defective_works=0),
        recall=recall,
        outcomes=outcomes,
    )
    assert len(violations) == 3
    assert evaluate_gates(GateThresholds(), recall=recall, outcomes=outcomes) == []


# --- read-only guarantee -----------------------------------------------------------------------


def test_audit_connection_cannot_modify_the_database(populated_db):
    with open_readonly(populated_db.path) as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM works")


def test_opening_a_missing_database_fails_clearly(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_readonly(tmp_path / "absent.sqlite")


# --- gold set ----------------------------------------------------------------------------------


def test_wilson_interval_handles_empty_extreme_and_balanced_samples():
    assert gold.wilson_interval(0, 0) is None
    low, high = gold.wilson_interval(50, 100)
    assert (round(low, 3), round(high, 3)) == (0.404, 0.596)
    low, high = gold.wilson_interval(10, 10)
    assert high == pytest.approx(1.0) and low < 0.75  # a perfect score on a small sample is still uncertain


def _gold_ready_db(audit_db):
    audit_db.add_faculty(1, "Both Ids", orcid="0000-0001-0002-0003", openalex_id="A1")
    audit_db.add_faculty(2, "Flagged", openalex_id="A2")
    for work_id in range(10, 40):
        audit_db.add_work(work_id, f"Work {work_id}")
        audit_db.attribute(work_id, 1 if work_id % 2 else 2)
    return audit_db.commit()


def test_gold_sample_is_reproducible_blind_and_stratified(audit_db, tmp_path):
    path = _gold_ready_db(audit_db)
    first, second, other = tmp_path / "a.csv", tmp_path / "b.csv", tmp_path / "c.csv"
    with open_readonly(path) as conn:
        for target, seed in ((first, 7), (second, 7), (other, 8)):
            gold.export_gold_sample(conn, target, size=9, seed=seed, flagged_person_ids=frozenset({2}))

    assert first.read_text() == second.read_text()
    assert first.read_text() != other.read_text()
    with first.open(newline="") as handle:
        sheet = list(csv.DictReader(handle))
    assert "stratum" not in sheet[0]  # the annotator must not see which rows the screen flagged
    assert all(row["label"] == "" for row in sheet)
    with gold.key_path_for(first).open(newline="") as handle:
        key = list(csv.DictReader(handle))
    assert {row["stratum"] for row in key} == {gold.STRATUM_FLAGGED, gold.STRATUM_BOTH_IDS}
    assert {row["contribution_id"] for row in key} == {row["contribution_id"] for row in sheet}


def _write_annotation(tmp_path, labels, stratum=gold.STRATUM_BOTH_IDS):
    annotated, key = tmp_path / "annotated.csv", tmp_path / "annotated.key.csv"
    with annotated.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(gold.SAMPLE_COLUMNS))
        writer.writeheader()
        for index, label in enumerate(labels):
            writer.writerow({"contribution_id": index, "label": label})
    with key.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(gold.KEY_COLUMNS)
        writer.writerows((index, stratum) for index in range(len(labels)))
    return annotated, key


def test_precision_is_computed_with_uncertain_rows_reported_not_hidden(tmp_path):
    labels = ["correct"] * 8 + ["incorrect"] * 1 + ["uncertain"] * 1 + [""] * 2
    report = gold.evaluate_precision(*_write_annotation(tmp_path, labels))

    assert (report.labeled, report.unlabeled, report.uncertain) == (10, 2, 1)
    assert report.overall.estimate == pytest.approx(8 / 9)
    assert report.lower_bound_if_uncertain_wrong.estimate == pytest.approx(0.8)
    assert report.by_stratum[gold.STRATUM_BOTH_IDS].total == 9


def test_precision_rejects_rows_missing_from_the_key(tmp_path):
    annotated, key = _write_annotation(tmp_path, ["correct", "correct"])
    key.write_text("contribution_id,stratum\n0,orcid+openalex\n")  # row 1 missing
    with pytest.raises(ValueError, match="not in the key file"):
        gold.evaluate_precision(annotated, key)


def test_precision_rejects_unknown_labels(tmp_path):
    with pytest.raises(ValueError, match="Invalid label"):
        gold.evaluate_precision(*_write_annotation(tmp_path, ["maybe"]))


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_coverage_writes_report_and_fails_the_gate_with_distinct_exit_code(populated_db, tmp_path):
    report_path = tmp_path / "coverage.md"
    ok = main(["coverage", "--db", str(populated_db.path), "--output", str(report_path)])
    assert ok == EXIT_OK
    text = report_path.read_text()
    assert "SHA-256 do banco" in text and "Alerta E7" in text and "Alerta E3" in text

    failed = main(["coverage", "--db", str(populated_db.path), "--output", str(report_path), "--min-openalex-recall", "0.9"])
    assert failed == EXIT_GATE_FAILED


def test_cli_does_not_alter_the_audited_database(populated_db, tmp_path):
    before = populated_db.path.read_bytes()
    main(["coverage", "--db", str(populated_db.path), "--output", str(tmp_path / "c.md")])
    main(["attribution", "--db", str(populated_db.path), "--output", str(tmp_path / "a.md")])
    assert populated_db.path.read_bytes() == before


# --- lexicon -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "topic",
    [
        "Monetary Policy and Economic Impact",  # regression: a relevant-term whitelist rejected these
        "Labor market dynamics and wage inequality",
        "Banking stability, regulation, efficiency",
        "Global Financial Crisis and Policies",
        "Economic evaluation of cancer treatment costs",  # economics context wins over clinical words
        "Insurgent violence and conflict",  # stems match at word start only ("surg" must not match "insurgent")
        "Renewable energy and sustainable power systems",
    ],
)
def test_lexicon_does_not_flag_economics_topics(topic):
    assert find_non_economics_terms(topic) == ()


@pytest.mark.parametrize(
    ("topic", "expected_term"),
    [
        ("Colorectal Cancer Surgical Treatments", "cancer"),
        ("Dental materials and restorations", "dental"),
        ("Cardiac electrophysiology and arrhythmias", "cardiac"),
        ("Layered Double Hydroxides Synthesis and Applications", "hydroxide"),
    ],
)
def test_lexicon_flags_clearly_clinical_or_laboratory_topics_and_names_the_match(topic, expected_term):
    assert expected_term in find_non_economics_terms(topic)


def test_lexicon_ignores_missing_topic_text():
    assert find_non_economics_terms(None, "") == ()
    assert not has_topic_text(None, "  ")
