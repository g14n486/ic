"""Consolidation helpers and typed `source_records` persistence (zero JSON)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from .text import clean_text

PERSON_LINK_COLUMNS: tuple[str, ...] = (
    "profile_url",
    "lattes_url",
    "photo_url",
    "website_url",
    "google_scholar_url",
    "repec_url",
    "linkedin_url",
)

_PLACEHOLDER_PHOTO_TOKENS: tuple[str, ...] = ("mercurio-fea.webp",)


def is_placeholder_photo_url(url: str | None) -> bool:
    """Return True for empty or generic template placeholder photo URLs."""
    cleaned = clean_text(url).lower()
    if not cleaned:
        return True
    return any(tok in cleaned for tok in _PLACEHOLDER_PHOTO_TOKENS)


def classify_person_link_column(link_type: str | None, url: str | None) -> str | None:
    """Map a raw link category/URL to its dedicated column on `persons`."""
    cleaned_url = clean_text(url)
    if not cleaned_url:
        return None
    kind = clean_text(link_type).lower()
    lowered = cleaned_url.lower()
    if kind in {"photo", "photo_url"}:
        return None if is_placeholder_photo_url(cleaned_url) else "photo_url"
    if kind in {"fea_profile", "profile", "profile_url"}:
        return "profile_url"
    if kind in {"lattes", "lattes_url"} or "lattes.cnpq.br" in lowered:
        return "lattes_url"
    if kind in {"google_scholar", "google_scholar_url"} or "scholar.google." in lowered:
        return "google_scholar_url"
    if kind in {"repec", "repec_url"} or "repec.org" in lowered or "ideas.repec." in lowered:
        return "repec_url"
    if kind in {"linkedin", "linkedin_url"} or "linkedin.com" in lowered:
        return "linkedin_url"
    if kind in {"website", "website_url", "homepage", "personal_website", "external"}:
        return "website_url"
    return "website_url"


def consolidate_person_links(
    links: Mapping[str, Any] | Iterable[tuple[str, str]],
) -> dict[str, str]:
    """Consolidate link dicts or pairs into `persons` scalar URL column assignments."""
    result: dict[str, str] = {}
    items = links.items() if isinstance(links, Mapping) else links
    for raw_kind, raw_val in items:
        kind = clean_text(raw_kind)
        if isinstance(raw_val, (list, tuple)):
            candidates = [clean_text(str(v)) for v in raw_val if clean_text(str(v))]
        else:
            val = clean_text(str(raw_val)) if raw_val is not None else ""
            candidates = [val] if val else []
        for url in candidates:
            col = classify_person_link_column(kind, url)
            if col and col not in result:
                result[col] = url
    return result


def merge_consolidated_terms(
    existing: str | None,
    new_items: Iterable[str | None],
    *,
    separator: str = "; ",
    case_insensitive: bool = True,
) -> str | None:
    """Merge delimited string terms cleanly in order without duplicates."""
    sep_token = separator.strip() or ";"
    seen: set[str] = set()
    ordered: list[str] = []

    def _add(raw: str | None) -> None:
        cleaned = clean_text(raw)
        if not cleaned:
            return
        key = cleaned.lower() if case_insensitive else cleaned
        if key in seen:
            return
        seen.add(key)
        ordered.append(cleaned)

    if existing:
        for part in str(existing).split(sep_token):
            _add(part)
    for item in new_items:
        _add(item)
    return separator.join(ordered) if ordered else None


def format_career_item(
    title: str | None,
    organization: str | None = None,
    start_year: int | str | None = None,
    end_year: int | str | None = None,
) -> str | None:
    """Format a degree or funding entry consistently into readable text."""
    t_clean = clean_text(title)
    org_clean = clean_text(organization)
    if not t_clean and not org_clean:
        return None
    base = f"{t_clean} — {org_clean}" if (t_clean and org_clean) else (t_clean or org_clean)
    sy = clean_text(str(start_year)) if start_year is not None and str(start_year).strip() else ""
    ey = clean_text(str(end_year)) if end_year is not None and str(end_year).strip() else ""
    if sy or ey:
        return f"{base} ({sy}-{ey})"
    return base


def format_offering_schedule(schedules: Iterable[Any]) -> str | None:
    """Render structured schedule tuples, dicts, or strings into canonical semicolon-separated text."""
    weekday_map = {
        "1": "Seg",
        "2": "Ter",
        "3": "Qua",
        "4": "Qui",
        "5": "Sex",
        "6": "Sab",
        "7": "Dom",
    }
    formatted: list[str] = []
    for item in schedules:
        if isinstance(item, str):
            txt = clean_text(item)
            if txt:
                formatted.append(txt)
            continue
        if isinstance(item, (tuple, list)) and len(item) >= 3:
            raw_day = clean_text(str(item[0]))
            start = clean_text(str(item[1]))
            end = clean_text(str(item[2]))
            room = clean_text(str(item[3])) if len(item) >= 4 else ""
        elif isinstance(item, Mapping):
            raw_day = clean_text(str(item.get("weekday") or item.get("day") or ""))
            start = clean_text(str(item.get("start_time") or ""))
            end = clean_text(str(item.get("end_time") or ""))
            room = clean_text(str(item.get("room") or item.get("location") or ""))
        else:
            continue
        day = weekday_map.get(raw_day, raw_day.capitalize() if raw_day else "")
        time_part = f"{start}-{end}" if start and end else (start or end)
        parts = [p for p in (day, time_part, room) if p]
        if parts:
            formatted.append(" ".join(parts))
    return merge_consolidated_terms(None, formatted)


def normalize_openalex_work_ref(raw_ref: str | None) -> str:
    """Normalize an OpenAlex work URL or ID to bare `W...` token when applicable."""
    cleaned = clean_text(raw_ref)
    if not cleaned:
        return ""
    if cleaned.startswith(("http://", "https://")) and "openalex.org/" in cleaned.lower():
        return cleaned.rstrip("/").split("/")[-1]
    return cleaned


def format_work_grant(grant: Mapping[str, Any]) -> str | None:
    """Render an OpenAlex grant dict into `Funder (Award)` or `Funder` text."""
    funder = clean_text(grant.get("funder_display_name") or grant.get("funder_name") or grant.get("funder"))
    award = clean_text(grant.get("award_id"))
    if funder and award:
        return f"{funder} ({award})"
    return funder or award or None


def record_source_evidence(
    conn: sqlite3.Connection,
    *,
    subject_type: str,
    subject_id: int,
    source_system: str,
    source_key: str,
    now_iso: str,
    source_url: str | None = None,
    raw_label: str | None = None,
    id_provider: str | None = None,
    external_id: str | None = None,
    detail: str | None = None,
) -> None:
    """Upsert a typed provenance record into `source_records`."""
    cleaned_key = clean_text(source_key)
    cleaned_src = clean_text(source_system)
    if not cleaned_key or not cleaned_src:
        return
    clean_url = clean_text(source_url) or None
    clean_label = clean_text(raw_label) or None
    clean_provider = clean_text(id_provider) or None
    clean_ext_id = clean_text(external_id) or None
    clean_detail = clean_text(detail) or None
    existing = conn.execute(
        """
        SELECT source_record_id
        FROM source_records
        WHERE source_system = ? AND subject_type = ? AND source_key = ?
        """,
        (cleaned_src, subject_type, cleaned_key),
    ).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO source_records (
                subject_type, subject_id, source_system, source_key,
                source_url, raw_label, id_provider, external_id, detail,
                first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                subject_type,
                subject_id,
                cleaned_src,
                cleaned_key,
                clean_url,
                clean_label,
                clean_provider,
                clean_ext_id,
                clean_detail,
                now_iso,
                now_iso,
            ),
        )
        return

    conn.execute(
        """
        UPDATE source_records SET
            subject_id = ?,
            source_url = COALESCE(source_url, ?),
            raw_label = COALESCE(raw_label, ?),
            id_provider = COALESCE(id_provider, ?),
            external_id = COALESCE(external_id, ?),
            detail = COALESCE(?, detail),
            last_seen_at = ?
        WHERE source_record_id = ?
        """,
        (
            subject_id,
            clean_url,
            clean_label,
            clean_provider,
            clean_ext_id,
            clean_detail,
            now_iso,
            int(existing["source_record_id"]),
        ),
    )
