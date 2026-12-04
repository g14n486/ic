"""Pure text, identifier, date, and bibliographic normalization helpers."""

from __future__ import annotations

import json
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any

_TITLE_PREFIXES = (
    r"prof\.?\s*dr\.?\s*",
    r"profa\.?\s*dra\.?\s*",
    r"prof\.?\s*titular\s*",
    r"prof\.?\s*associad[oa]\s*",
    r"prof\.?\s*livre-docente\s*",
    r"prof\.?\s*",
    r"profa\.?\s*",
    r"dr\.?\s*",
    r"dra\.?\s*",
)
_TITLE_RE = re.compile(r"^(?:" + "|".join(_TITLE_PREFIXES) + r")+", flags=re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")
_DOI_PREFIX_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/", flags=re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", str(text)).strip()


def normalize_ascii(text: str | None) -> str:
    """Fold unicode accents, lowercase, and keep only ASCII alphanumerics separated by spaces."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", str(text))
    ascii_only = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return _WHITESPACE_RE.sub(" ", re.sub(r"[^a-zA-Z0-9]+", " ", ascii_only.lower())).strip()


def strip_academic_titles(name: str) -> str:
    cleaned = clean_text(name)
    while True:
        updated = _TITLE_RE.sub("", cleaned).strip()
        if updated == cleaned:
            return cleaned
        cleaned = updated


def normalize_name(name: str) -> str:
    """Normalize a person's name for deduplication (no titles, accents, or punctuation)."""
    return normalize_ascii(strip_academic_titles(name))


_PT_NAME_PARTICLES = frozenset({"da", "de", "do", "das", "dos", "e"})


def significant_name_tokens(name: str) -> list[str]:
    """Return normalized tokens excluding Portuguese connector particles."""
    return [tok for tok in normalize_name(name).split() if tok not in _PT_NAME_PARTICLES]


def _edit_distance_le_one(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(ca != cb for ca, cb in zip(a, b, strict=True)) <= 1
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    i = j = diffs = 0
    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def _tokens_near_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    return len(a) >= 5 and len(b) >= 5 and _edit_distance_le_one(a, b)


def _middle_tokens_compatible(a: str, b: str) -> bool:
    if _tokens_near_equal(a, b):
        return True
    return (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b))


def _middle_sequence_compatible(mid_a: list[str], mid_b: list[str]) -> bool:
    if not mid_a or not mid_b:
        return True
    if len(mid_a) != len(mid_b):
        shorter, longer = (mid_a, mid_b) if len(mid_a) < len(mid_b) else (mid_b, mid_a)
        idx = 0
        for tok in longer:
            if idx < len(shorter) and _middle_tokens_compatible(shorter[idx], tok):
                idx += 1
        return idx == len(shorter)
    return all(_middle_tokens_compatible(a, b) for a, b in zip(mid_a, mid_b, strict=True))


def names_match_compatible(name_a: str, name_b: str) -> bool:
    """Check whether two name strings likely refer to the same person."""
    toks_a = significant_name_tokens(name_a)
    toks_b = significant_name_tokens(name_b)
    if len(toks_a) < 2 or len(toks_b) < 2:
        return bool(toks_a and toks_a == toks_b)
    if toks_a[0] != toks_b[0]:
        return False
    if _tokens_near_equal(toks_a[-1], toks_b[-1]):
        return _middle_sequence_compatible(toks_a[1:-1], toks_b[1:-1])

    shorter, longer = (toks_a, toks_b) if len(toks_a) < len(toks_b) else (toks_b, toks_a)
    if (
        len(longer) >= 3
        and len(shorter) < len(longer)
        and len(shorter[-1]) >= 4
        and _tokens_near_equal(shorter[-1], longer[-2])
    ):
        return _middle_sequence_compatible(shorter[1:-1], longer[1:-2])
    return False


def generate_search_name_variants(full_name: str) -> list[str]:
    """Generate ordered query variants for Brazilian academic names (full, first+last, first+penultimate)."""
    cleaned = strip_academic_titles(full_name)
    if not cleaned:
        return []
    raw_words = [w for w in cleaned.split() if normalize_ascii(w) not in _PT_NAME_PARTICLES]
    variants = [cleaned]
    if len(raw_words) >= 2:
        variants.append(f"{raw_words[0]} {raw_words[-1]}")
    if len(raw_words) >= 3:
        variants.append(f"{raw_words[0]} {raw_words[-2]}")
    return list(dict.fromkeys(v for v in variants if v))


def normalize_title(title: str | None) -> str:
    if not title:
        return ""
    stripped = _TAG_RE.sub(" ", title)
    cleaned = re.sub(r"[^a-zA-Z0-9\u00C0-\u024F]+", " ", stripped.lower())
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def title_similarity(first: str | None, second: str | None) -> float:
    norm_a, norm_b = normalize_title(first), normalize_title(second)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    return SequenceMatcher(None, norm_a, norm_b).ratio()


def clean_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    cleaned = _DOI_PREFIX_RE.sub("", doi.strip()).strip().strip("/")
    return cleaned if cleaned and "/" in cleaned else None


def extract_years(text: str | None) -> list[int]:
    if not text:
        return []
    return [int(year) for year in _YEAR_RE.findall(text)]


def to_iso_date(value: str | int | None) -> str | None:
    """Normalize dates to ISO-8601 (`YYYY-MM-DD`, `YYYY-MM`, or `YYYY`)."""
    if value is None:
        return None
    text = clean_text(str(value))
    if not text:
        return None
    if match := re.match(r"^(\d{4}-\d{2}-\d{2})", text):
        return match.group(1)
    if match := re.match(r"^(\d{2})/(\d{2})/(\d{4})$", text):
        return f"{match.group(3)}-{match.group(2)}-{match.group(1)}"
    if match := re.match(r"^(\d{4})(\d{2})(\d{2})$", text):
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    if match := re.match(r"^(\d{4}-\d{2})$", text):
        return match.group(1)
    if match := re.match(r"^(19\d{2}|20\d{2})$", text):
        return match.group(1)
    return None


def parse_date_range_iso(text: str | None) -> tuple[str | None, str | None]:
    """Extract `(start_date, end_date)` in ISO-8601 from ranges like `14/07/2026 - 13/07/2028`."""
    cleaned = clean_text(text)
    if not cleaned:
        return None, None
    br_dates = re.findall(r"\b(\d{2}/\d{2}/\d{4})\b", cleaned)
    if br_dates:
        return to_iso_date(br_dates[0]), to_iso_date(br_dates[1]) if len(br_dates) >= 2 else None
    iso_dates = re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", cleaned)
    if iso_dates:
        return iso_dates[0], iso_dates[1] if len(iso_dates) >= 2 else None
    years = extract_years(cleaned)
    if years:
        return f"{min(years):04d}", f"{max(years):04d}"
    return None, None


def expand_date_range(start_date: str | None, end_date: str | None) -> list[str]:
    """Expand a `(start_date, end_date)` interval into discrete ISO date/year strings."""
    start = to_iso_date(start_date) or ""
    end = to_iso_date(end_date) or ""
    if not start and not end:
        return [""]
    if not start:
        return [end]
    if not end:
        return [start]

    start_yr = int(start[:4]) if len(start) >= 4 and start[:4].isdigit() else None
    end_yr = int(end[:4]) if len(end) >= 4 and end[:4].isdigit() else None
    if start_yr is not None and end_yr is not None and start_yr < end_yr:
        return [f"{year:04d}" for year in range(start_yr, end_yr + 1)]
    return [start]


def clean_discipline_name(code: str, raw_name: str | None) -> str | None:
    """Strip the leading `<CODE> - ` prefix from JúpiterWeb discipline names."""
    cleaned = clean_text(raw_name)
    if not cleaned:
        return None
    if code:
        cleaned = re.sub(rf"^{re.escape(code)}\s*[-–:]\s*", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned or None


def reconstruct_abstract(inverted_index: dict[str, list[int]] | None) -> str | None:
    if not inverted_index or not isinstance(inverted_index, dict):
        return None
    positions = {int(pos): word for word, idxs in inverted_index.items() for pos in idxs}
    if not positions:
        return None
    return " ".join(positions[i] for i in sorted(positions))


def clean_abstract(raw: str | None) -> str | None:
    """Strip markup tags and whitespace; discard trivially short snippets (<20 chars)."""
    if not raw or not isinstance(raw, str):
        return None
    text = _WHITESPACE_RE.sub(" ", _TAG_RE.sub(" ", raw)).strip()
    return text if len(text) >= 20 else None


def merge_nested_dicts(
    base: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
) -> dict[str, Any]:
    """Non-destructively merge dicts: populated values in `base` win; `incoming` fills gaps."""
    def _is_populated(val: Any) -> bool:
        return val is not None and val != "" and val != {} and val != []

    merged = {k: v for k, v in (base or {}).items() if _is_populated(v)} if isinstance(base, dict) else {}
    if not isinstance(incoming, dict):
        return merged

    for key, val in incoming.items():
        if not _is_populated(val):
            continue
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(val, dict):
            merged[key] = merge_nested_dicts(existing, val)
        elif not _is_populated(existing):
            merged[key] = val
    return merged


def merge_semicolon_names(existing: str | None, new_names: list[str]) -> str | None:
    items: list[str] = []
    seen: set[str] = set()
    for raw in (existing.split(";") if existing else []) + list(new_names):
        cleaned = clean_text(raw)
        if not cleaned:
            continue
        norm = normalize_name(cleaned)
        if norm and norm not in seen:
            seen.add(norm)
            items.append(cleaned)
    return "; ".join(items) if items else None


def normalize_semicolon_names(names: str | None) -> str | None:
    """Normalize a semicolon-separated author string into deduplicated canonical `normalize_name` tokens."""
    if not names:
        return None
    seen: list[str] = []
    seen_set: set[str] = set()
    for raw in names.split(";"):
        norm = normalize_name(raw)
        if norm and norm not in seen_set:
            seen_set.add(norm)
            seen.append(norm)
    return "; ".join(seen) if seen else None


_NEWS_VENUE_MARKERS = (
    "folha de s",
    "valor econ",
    "o estado de s",
    "boletim",
    "conjuntura",
    "news",
    "magazine",
)
_WHITE_PAPER_COMBINED_MARKERS = (
    "white paper",
    "policy paper",
    "policy brief",
    "nota técnica",
    "nota tecnica",
    "relatório",
    "relatorio",
)
_WHITE_PAPER_VENUE_MARKERS = ("world bank", "banrep")
_WORKING_PAPER_VENUE_MARKERS = (
    "repec archive",
    "ssrn",
    "nber",
    "national bureau of economic research",
    "working paper",
    "discussion paper",
    "socarxiv",
    "arxiv",
    "authorea",
)
_WORKING_PAPER_TITLE_MARKERS = ("texto para discuss", "working paper", "discussion paper")
_CONFERENCE_VENUE_MARKERS = (
    "proceeding",
    "congresso",
    "encontro ",
    "simpósio",
    "simposio",
    "conference",
)
_REPOSITORY_VENUE_MARKERS = ("la referencia", "reposit", "americanae")


def classify_publication_category(
    work_type: str | None,
    venue: str | None,
    title: str | None,
) -> str:
    """Classify a publication into a normalized category from its type, venue, and title."""
    wt = (work_type or "").strip().lower()
    vn = (venue or "").strip().lower()
    tt = (title or "").strip().lower()
    vt = f"{vn} {tt}"

    if wt == "dissertation" or "digital library of theses" in vn or "dissertations" in vn:
        return "thesis-dissertation"
    if wt == "book":
        return "book"
    if wt == "book-chapter":
        return "book-chapter"
    if wt in ("dataset", "software", "study-registration"):
        return "dataset-and-software"
    if wt in ("editorial", "book-review", "erratum"):
        return "editorial-and-review"
    if any(marker in vn for marker in _NEWS_VENUE_MARKERS):
        return "news-and-bulletin"
    if any(marker in vt for marker in _WHITE_PAPER_COMBINED_MARKERS) or any(
        marker in vn for marker in _WHITE_PAPER_VENUE_MARKERS
    ):
        return "white-paper"
    if (
        wt == "preprint"
        or vn.startswith("repec:")
        or any(marker in vn for marker in _WORKING_PAPER_VENUE_MARKERS)
        or any(marker in tt for marker in _WORKING_PAPER_TITLE_MARKERS)
    ):
        return "working-paper"
    if wt == "report":
        return "white-paper"
    if (
        wt in ("conference-paper", "conference-abstract")
        or vn == "anais"
        or vn.startswith("anais ")
        or " anais" in vn
        or any(marker in vn for marker in _CONFERENCE_VENUE_MARKERS)
    ):
        return "conference-paper"
    if any(marker in vn for marker in _REPOSITORY_VENUE_MARKERS):
        return "repository-paper"
    if wt in ("article", "review"):
        return "journal-article"
    return "other"


ACADEMIC_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "economics",
    "econometrics",
    "finance",
    "business",
    "management",
    "social sciences",
    "statistics",
    "mathematics",
    "history",
    "law",
    "public policy",
    "demography",
)


def parse_semicolon_or_json_list(raw: str | None) -> list[str]:
    """Parse either a legacy JSON string array or a semicolon-delimited string into deduplicated items."""
    if not raw or not raw.strip():
        return []
    stripped = raw.strip()
    items: list[Any]
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            items = parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            items = stripped.split(";")
    else:
        items = stripped.split(";")
    seen: list[str] = []
    seen_set: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = clean_text(item)
        if cleaned and cleaned not in seen_set:
            seen_set.add(cleaned)
            seen.append(cleaned)
    return seen


def summarize_openalex_topics(
    topics: list[dict[str, Any]] | str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Extract `(primary_topic, primary_field, primary_domain, topics_summary)` from OpenAlex topics."""
    if isinstance(topics, str):
        try:
            parsed = json.loads(topics) if topics.strip() else []
        except json.JSONDecodeError:
            parsed = []
    else:
        parsed = topics or []

    items = [t for t in parsed if isinstance(t, dict) and (t.get("display_name") or t.get("field") or t.get("domain"))]
    if not items:
        return None, None, None, None

    first = items[0]
    primary_topic = clean_text(first.get("display_name")) or None
    primary_field = clean_text((first.get("field") or {}).get("display_name") if isinstance(first.get("field"), dict) else None) or None
    primary_domain = clean_text((first.get("domain") or {}).get("display_name") if isinstance(first.get("domain"), dict) else None) or None

    summary_parts: list[str] = []
    for item in items[:5]:
        name = clean_text(item.get("display_name"))
        if not name:
            continue
        count = item.get("count")
        summary_parts.append(f"{name} ({int(count)})" if count is not None else name)
    topics_summary = "; ".join(summary_parts) if summary_parts else None
    return primary_topic, primary_field, primary_domain, topics_summary


def has_relevant_academic_domain(
    topics: list[dict[str, Any]] | str | None,
    *,
    field: str | None = None,
    domain: str | None = None,
    summary: str | None = None,
) -> bool | None:
    """Check whether OpenAlex topics (list or consolidated text fields) overlap FEA-USP Economics domains."""
    if isinstance(topics, list):
        parsed: list[Any] | None = topics
    elif isinstance(topics, str) and topics.strip().startswith("["):
        try:
            loaded = json.loads(topics)
            parsed = loaded if isinstance(loaded, list) else []
        except json.JSONDecodeError:
            parsed = None
    else:
        parsed = None

    if parsed is not None:
        if not parsed:
            return None
        for topic in parsed:
            if not isinstance(topic, dict):
                continue
            texts = [
                str(topic.get("display_name") or ""),
                str((topic.get("subfield") or {}).get("display_name") or ""),
                str((topic.get("field") or {}).get("display_name") or ""),
                str((topic.get("domain") or {}).get("display_name") or ""),
            ]
            joined = " ".join(texts).lower()
            if any(kw in joined for kw in ACADEMIC_DOMAIN_KEYWORDS):
                return True
        return False

    flat_texts = [clean_text(val) for val in (topics if isinstance(topics, str) else None, field, domain, summary) if clean_text(val)]
    if not flat_texts:
        return None
    joined = " ".join(flat_texts).lower()
    return any(kw in joined for kw in ACADEMIC_DOMAIN_KEYWORDS)
