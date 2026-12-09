"""Deterministic consistency scoring in [-1.0, 1.0] and completeness scoring in [0.0, 1.0]."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_IDENTITY_BASE_WEIGHTS: dict[str, float] = {
    "pinned": 0.80,
    "orcid": 0.70,
    "name_exact": 0.35,
    "name_variant": 0.20,
    "unmatched": 0.00,
}

_LEGACY_CONFIDENCE_SCORES: dict[str, float] = {
    "deterministic_id": 0.95,
    "high": 0.85,
    "medium": 0.45,
    "unmatched": 0.00,
    "review_recommended": -0.50,
}


def clamp_score(value: float) -> float:
    """Clamp a numeric consistency score to [-1.0, 1.0] and round to 3 decimals."""
    return round(max(-1.0, min(1.0, float(value))), 3)


def clamp_unit_score(value: float) -> float:
    """Clamp a numeric completeness score to [0.0, 1.0] and round to 3 decimals."""
    return round(max(0.0, min(1.0, float(value))), 3)


def _has_text(row: Mapping[str, Any], *keys: str) -> bool:
    for key in keys:
        val = row.get(key)
        if val is not None and str(val).strip():
            return True
    return False


def legacy_confidence_to_score(label: str | None) -> float | None:
    """Convert a legacy string `match_confidence` label (or numeric string) into [-1.0, 1.0]."""
    if label is None:
        return None
    cleaned = str(label).strip().lower()
    if not cleaned:
        return None
    if cleaned in _LEGACY_CONFIDENCE_SCORES:
        return _LEGACY_CONFIDENCE_SCORES[cleaned]
    try:
        return clamp_score(float(cleaned))
    except ValueError:
        return None


def compute_faculty_consistency_score(
    *,
    identity_source: str,
    has_usp_affiliation: bool | None = None,
    domain_relevant: bool | None = None,
    year_overlap: bool | None = None,
) -> float:
    """Compute a faculty author match `consistency_score` in [-1.0, 1.0].

    Formula:
        score = clamp(B_id + W_inst + W_domain + W_year, -1.0, 1.0)
        (if identity_source == "unmatched", returns 0.0)
    """
    if identity_source == "unmatched":
        return 0.0

    score = _IDENTITY_BASE_WEIGHTS.get(identity_source, 0.20)
    if has_usp_affiliation is True:
        score += 0.25
    elif has_usp_affiliation is False:
        score -= 0.25

    if domain_relevant is True:
        score += 0.25
    elif domain_relevant is False:
        score -= 0.75

    if year_overlap is True:
        score += 0.10
    elif year_overlap is False:
        score -= 0.15

    return clamp_score(score)


def compute_publication_consistency_score(
    *,
    has_doi: bool,
    has_institutional_handle: bool = False,
    faculty_consistency_score: float | None = None,
    authoritative_source: bool = True,
    used_fallback_scraper: bool = False,
    title_match_only: bool = False,
    doi_resolved_by_title: bool = False,
    missing_date: bool = False,
) -> float:
    """Compute a publication provenance `consistency_score` in [-1.0, 1.0].

    Formula:
        score = clamp(B_ident + W_author + W_source - P_scraper - P_title_only - P_doi_title - P_date, -1.0, 1.0)
    """
    score = 0.50 if (has_doi or has_institutional_handle) else 0.10

    if faculty_consistency_score is None or faculty_consistency_score >= 0.5:
        score += 0.30
    elif faculty_consistency_score >= 0.0:
        score += 0.10
    else:
        score -= 0.70

    if authoritative_source:
        score += 0.20
    if used_fallback_scraper:
        score -= 0.10
    if title_match_only and not has_doi:
        score -= 0.15
    if doi_resolved_by_title:
        score -= 0.05
    if missing_date:
        score -= 0.10

    return clamp_score(score)


def compute_faculty_completeness_score(row: Mapping[str, Any]) -> float:
    """Compute a faculty profile `completeness_score` in [0.0, 1.0].

    Formula:
        score = clamp_unit(W_inst + W_ids + W_biblio + W_topics + W_career)
    """
    score = 0.0
    if _has_text(row, "departamento"):
        score += 0.10
    if _has_text(row, "titulacao", "categoria_principal", "bio", "email"):
        score += 0.10
    if _has_text(row, "openalex_id"):
        score += 0.15
    if _has_text(row, "orcid_url"):
        score += 0.10
    if _has_text(row, "lattes_url", "repec_url", "google_scholar_url"):
        score += 0.05
    if row.get("works_count_openalex") is not None:
        score += 0.10
    if row.get("h_index") is not None:
        score += 0.10
    if _has_text(row, "primary_topic", "topics_summary"):
        score += 0.15
    if _has_text(row, "affiliations_summary", "educations_summary", "employments_summary") or row.get("first_seen_year") is not None:
        score += 0.15
    return clamp_unit_score(score)


def compute_publication_completeness_score(row: Mapping[str, Any]) -> float:
    """Compute a publication record `completeness_score` in [0.0, 1.0].

    Formula:
        score = clamp_unit(W_core + W_ident + W_abstract + W_subjects + W_fulltext + W_impact)
    """
    score = 0.0
    if _has_text(row, "title"):
        score += 0.08
    if _has_text(row, "authors", "fea_authors"):
        score += 0.06
    if _has_text(row, "publication_date") and _has_text(row, "venue", "publisher"):
        score += 0.06
    if _has_text(row, "doi", "isbn", "issn", "openalex_work_id"):
        score += 0.15
    if _has_text(row, "abstract"):
        score += 0.25
    elif _has_text(row, "tldr"):
        score += 0.10
    if _has_text(row, "keywords", "primary_topic", "topics", "jel_codes"):
        score += 0.15
    if str(row.get("download_status") or "").strip().lower() == "downloaded":
        score += 0.15 if row.get("full_text_extracted") else 0.10
    if (
        row.get("cited_by_count") is not None
        or row.get("fwci") is not None
        or _has_text(row, "referenced_works", "qualis_stratum", "sjr_quartile")
    ):
        score += 0.10
    return clamp_unit_score(score)


def compute_mentorship_consistency_score(
    *,
    mentor_exact_match: bool,
    institutional_unit_verified: bool,
    degree_level_known: bool,
    defense_year_known: bool,
    mentor_faculty_score: float | None = None,
) -> float:
    """Compute a mentor–student thesis consistency score in [-1.0, 1.0].

    Formula:
        score = clamp(B_mentor + W_unit + W_degree + W_year - P_mentor_flag, -1.0, 1.0)
    """
    score = 0.45 if mentor_exact_match else 0.25
    score += 0.25 if institutional_unit_verified else -0.20
    if degree_level_known:
        score += 0.15
    if defense_year_known:
        score += 0.15
    if mentor_faculty_score is not None and mentor_faculty_score < 0.0:
        score -= 0.30
    return clamp_score(score)
