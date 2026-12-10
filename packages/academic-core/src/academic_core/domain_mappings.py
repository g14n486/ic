"""Single source of truth for canonical domain code mappings and normalizers."""

from __future__ import annotations

from .text import clean_text, normalize_ascii

KNOWN_SOURCE_SYSTEMS: frozenset[str] = frozenset(
    {
        "fea_portal",
        "orcid",
        "openalex",
        "unpaywall",
        "crossref",
        "crossref_title",
        "scielo",
        "usp_bdpi",
        "jupiterweb",
        "janus",
        "teses_usp",
        "capes",
        "bdta_usp",
        "repec",
        "semantic_scholar",
        "openaire",
        "core",
        "doab",
        "google_books",
        "open_library",
        "web_scraper",
        "doi_negotiation",
        "playwright",
        "html_meta",
        "local_fulltext",
        "qualis",
        "sjr",
        "manual",
        "legacy_sqlite",
    }
)

SOURCE_ALIASES: dict[str, str] = {
    "fea": "fea_portal",
    "capes_catalog": "capes",
    "wayback": "legacy_sqlite",
}

CATEGORY_TO_WORK_TYPE: dict[str, str] = {
    "journal-article": "journal_article",
    "journal_article": "journal_article",
    "working-paper": "working_paper",
    "working_paper": "working_paper",
    "repository-paper": "working_paper",
    "conference-paper": "conference_paper",
    "conference_paper": "conference_paper",
    "book": "book",
    "book-chapter": "book_chapter",
    "book_chapter": "book_chapter",
    "thesis-dissertation": "thesis",
    "thesis": "thesis",
    "preprint": "working_paper",
    "edited-book": "book",
    "edited_book": "book",
    "conference-abstract": "conference_paper",
    "conference_abstract": "conference_paper",
    "conference-poster": "conference_paper",
    "conference_poster": "conference_paper",
    "white-paper": "report",
    "report": "report",
    "news-and-bulletin": "other",
    "editorial-and-review": "other",
    "dataset-and-software": "other",
    "other": "other",
}

DEGREE_LEVEL_MAP: dict[str, str] = {
    "graduacao_tcc": "undergraduate_capstone",
    "undergraduate_capstone": "undergraduate_capstone",
    "mestrado": "masters",
    "masters": "masters",
    "mestrado_profissional": "professional_masters",
    "professional_masters": "professional_masters",
    "doutorado": "doctorate",
    "doctorate": "doctorate",
    "livre_docencia": "habilitation",
    "habilitation": "habilitation",
}

NOT_COLLECTED_REASON_MAP: dict[str, str] = {
    "rate_limit_preventive": "rate_limit_preventive",
    "http_429": "http_429",
    "host_circuit_open": "host_circuit_open",
    "connect_timeout": "connect_timeout",
    "read_timeout": "read_timeout",
    "timeout": "read_timeout",
    "http_error": "http_error",
    "endpoint_unavailable": "endpoint_unavailable",
    "parse_error": "parse_error",
}

AFFILIATION_ROLE_TO_CATEGORY: dict[str, str] = {
    "student_representative": "Representante Discente (Conselho)",
    "department_council": "Conselho do Departamento",
    "faculty_senior": "Docente Sênior",
    "faculty_emeritus": "Professor Emérito",
    "coordinator": "Coordenador",
    "department_head": "Chefe de Departamento",
    "department_vice_head": "Vice-Chefe de Departamento",
}

_ORGANIZATION_CODE_TO_DEPT: dict[str, str] = {
    "usp.fea.eae": "Economia",
    "usp.fea.ead": "Administração",
    "usp.fea.eac": "Contabilidade e Atuária",
    "usp.fea": "FEA-USP",
}


def normalize_source_system_code(raw: str | None, *, fallback: str = "fea_portal") -> str:
    """Normalize a raw source label or compound `source:section` tag into a valid `source_systems` code."""
    cleaned = clean_text(raw).lower()
    if ":" in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    candidate = SOURCE_ALIASES.get(cleaned, cleaned)
    if candidate in KNOWN_SOURCE_SYSTEMS:
        return candidate
    return fallback


def map_category_to_work_type(raw_category: str | None) -> str:
    """Map hyphenated or underscored publication category/type labels to `work_types` codes."""
    key = clean_text(raw_category).lower()
    return CATEGORY_TO_WORK_TYPE.get(key, "other")


def normalize_degree_level_code(raw_level: str | None) -> str:
    """Map Portuguese/English degree labels or CLI tokens to `degree_levels` codes."""
    key = clean_text(raw_level).lower()
    if key in DEGREE_LEVEL_MAP:
        return DEGREE_LEVEL_MAP[key]
    low = normalize_ascii(raw_level)
    if "graduac" in low or "tcc" in low or "bacharel" in low:
        return "undergraduate_capstone"
    if "livre" in low:
        return "habilitation"
    if "doutor" in low or "phd" in low:
        return "doctorate"
    if "profissional" in low:
        return "professional_masters"
    return "masters"


def normalize_not_collected_reason(raw_reason: str | None, *, fallback: str = "http_error") -> str:
    """Normalize failure/rate-limit reason strings into bounded `not_collected_reasons` codes."""
    key = clean_text(raw_reason).lower()
    return NOT_COLLECTED_REASON_MAP.get(key, fallback)


def map_category_to_affiliation_role(
    category: str | None,
    *,
    is_student_representative: bool | int | None = False,
) -> str:
    """Map a FEA-USP faculty category string to an `affiliation_roles` code."""
    if is_student_representative:
        return "student_representative"
    low = normalize_ascii(category)
    if "senior" in low:
        return "faculty_senior"
    if "emerit" in low:
        return "faculty_emeritus"
    if "conselho" in low:
        return "department_council"
    if "coordenador" in low:
        return "coordinator"
    if "vice" in low:
        return "department_vice_head"
    if "chefe" in low:
        return "department_head"
    return "faculty_active"


def affiliation_role_to_category(role_code: str | None, *, default: str = "Docente") -> str:
    """Map an `affiliation_roles` code back to its Portuguese display category."""
    return AFFILIATION_ROLE_TO_CATEGORY.get(clean_text(role_code), default)


def organization_code_to_department_label(org_code: str | None) -> str | None:
    """Return the Portuguese FEA-USP department display label for a canonical `organization_code`."""
    return _ORGANIZATION_CODE_TO_DEPT.get(clean_text(org_code))


def resolve_fea_organization_code(department_raw: str | None) -> str:
    """Resolve a raw department string to the canonical FEA-USP `organization_code`."""
    low = normalize_ascii(department_raw)
    if "econom" in low or "ipe" in low:
        return "usp.fea.eae"
    if "administr" in low:
        return "usp.fea.ead"
    if "contabil" in low or "atuar" in low:
        return "usp.fea.eac"
    return "usp.fea"
