"""Evidence-based consistency scores: pure formulas, no database."""

import pytest
from academic_core.scoring import (
    IdentityEvidence,
    compute_person_identity_score,
    compute_publication_consistency_score,
    consistency_band,
)


def _person(ids: int, supporting: int = 0, against: int = 0) -> float:
    return compute_person_identity_score(IdentityEvidence(strong_id_count=ids, supporting_signals=supporting, against_signals=against))


def test_person_without_any_identifier_has_only_the_name_match_weight():
    assert _person(0) == 0.35


def test_two_independent_identifiers_outweigh_one_and_one_outweighs_none():
    assert _person(0) < _person(1) < _person(2)


def test_supporting_signals_raise_the_score_but_stop_counting_after_two():
    assert _person(2, supporting=1) > _person(2)
    assert _person(2, supporting=2) == _person(2, supporting=5)


def test_one_signal_against_demotes_a_fully_identified_person_below_the_high_band():
    assert consistency_band(_person(2, supporting=0, against=1)) != consistency_band(_person(2))
    assert _person(2, against=1) < 0.7


def test_two_signals_against_make_the_score_negative_whatever_the_identifiers():
    assert _person(3, against=2) < 0.0
    assert _person(2, against=2) < 0.0


def test_scores_stay_inside_the_persisted_range():
    assert -1.0 <= _person(9, against=9) <= 1.0
    assert -1.0 <= _person(9, supporting=9) <= 1.0


def test_negative_evidence_is_rejected_loudly():
    with pytest.raises(ValueError, match="against_signals"):
        IdentityEvidence(strong_id_count=1, supporting_signals=0, against_signals=-1)


@pytest.mark.parametrize(
    ("score", "band"),
    [(1.0, "high"), (0.7, "high"), (0.69, "moderate"), (0.3, "moderate"), (0.29, "low"), (0.0, "low"), (-0.01, "inconsistent")],
)
def test_bands_follow_the_documented_cutoffs(score, band):
    assert consistency_band(score) == band


def test_off_topic_work_is_demoted_even_with_doi_and_trusted_author():
    clean = compute_publication_consistency_score(has_doi=True, faculty_consistency_score=0.9)
    off_topic = compute_publication_consistency_score(has_doi=True, faculty_consistency_score=0.9, off_topic=True)
    assert off_topic < clean
    assert off_topic == 0.5


def test_two_independent_sources_separate_records_that_are_not_capped():
    single = compute_publication_consistency_score(has_doi=False, faculty_consistency_score=0.9)
    double = compute_publication_consistency_score(has_doi=False, faculty_consistency_score=0.9, corroborating_sources=2)
    assert double == pytest.approx(single + 0.10)


def test_default_arguments_keep_previous_publication_scores():
    assert compute_publication_consistency_score(has_doi=True, faculty_consistency_score=0.9) == 1.0
    assert compute_publication_consistency_score(has_doi=False, faculty_consistency_score=0.9) == pytest.approx(0.6)
