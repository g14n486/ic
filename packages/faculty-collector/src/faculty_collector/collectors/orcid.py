"""Isolated collector for ORCID Public API researcher identities and profile links."""

from __future__ import annotations

import json
import logging
from typing import Any

from academic_core.http import ApiRateLimitError, CachedHttpClient
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import (
    clean_doi,
    clean_text,
    generate_search_name_variants,
    names_match_compatible,
    normalize_ascii,
)

from ..config import FacultyConfig
from ..models import FacultyUpsert, PublicationStub
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)

_USP_ORG_MARKERS = ("sao paulo", "usp", "fea", "fipe")
_ECONOMICS_UNIT_MARKERS = ("economia", "fea", "administracao", "contabilidade", "atuaria", "fipe")
_UNRELATED_USP_UNITS = (
    "politecnica",
    "medicina",
    "enfermagem",
    "odontologia",
    "veterinaria",
    "farmacia",
    "saude publica",
    "sao carlos",
    "ribeirao preto",
    "piracicaba",
    "esalq",
    "icmc",
    "ifsc",
    "iqsc",
    "biociencias",
    "biomedicas",
)


def _parse_json(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError as exc:
        logger.warning("[ORCID] Invalid JSON response (%s): %r", exc, (text or "")[:120])
        return None


def _classify_researcher_url(url: str) -> str:
    low = url.lower()
    if "scholar.google" in low:
        return "google_scholar"
    if "repec" in low or "econpapers" in low:
        return "repec"
    if "lattes.cnpq.br" in low or "buscatextual.cnpq.br" in low:
        return "lattes"
    return "external"


def _affiliation_score(institutions: list[str]) -> int:
    """Return 2 for Economics/FEA-USP match, 1 for compatible USP match, 0 if incompatible."""
    norm_insts = [normalize_ascii(inst) for inst in institutions if clean_text(inst)]
    if not norm_insts:
        return 0
    has_usp = any(any(marker in inst for marker in _USP_ORG_MARKERS) for inst in norm_insts)
    if not has_usp:
        return 0

    has_econ_fea = any(any(marker in inst for marker in _ECONOMICS_UNIT_MARKERS) for inst in norm_insts)
    if has_econ_fea:
        return 2

    only_unrelated_units = all(any(bad in inst for bad in _UNRELATED_USP_UNITS) for inst in norm_insts)
    return 0 if only_unrelated_units else 1


class OrcidCollector:
    """Discovers verified USP/FEA-USP ORCID identifiers and profile links via pub.orcid.org."""

    def __init__(self, cfg: FacultyConfig, client: CachedHttpClient, repo: FacultyRepository) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
        oc = cfg.sources.get("orcid", {})
        self.base_url = str(oc.get("base_url", "https://pub.orcid.org/v3.0")).rstrip("/")
        self.affiliation_query = str(oc.get("affiliation_query", "Paulo")).strip() or "Paulo"
        self.fetch_person_links = bool(oc.get("fetch_person_links", True))
        self.rows = int(oc.get("rows", 5))

    def _get_json(self, url: str, *, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        resp = self.client.get(url, params=params, headers={"Accept": "application/json"})
        if resp and resp.status_code == 429:
            raise ApiRateLimitError("orcid", url)
        return _parse_json(resp.text) if resp and resp.status_code == 200 else None

    def _find_orcid(self, faculty: dict[str, Any]) -> str | None:
        pin = self.repo.overrides.get_pin(faculty["full_name"])
        if pinned := clean_text(pin.get("orcid_url")):
            return pinned

        search_url = f"{self.base_url}/expanded-search/"
        best_orcid: str | None = None
        best_score = 0

        for variant in generate_search_name_variants(faculty["full_name"]):
            parts = variant.split()
            if len(parts) < 2:
                continue
            query = f'given-names:{parts[0]} AND family-name:{parts[-1]} AND affiliation-org-name:"{self.affiliation_query}"'
            payload = self._get_json(search_url, params={"q": query, "rows": str(self.rows)})
            for item in (payload or {}).get("expanded-result") or []:
                if not isinstance(item, dict):
                    continue
                orcid_id = clean_text(item.get("orcid-id"))
                cand_name = clean_text(f"{item.get('given-names') or ''} {item.get('family-names') or ''}")
                if not orcid_id or not cand_name or not names_match_compatible(faculty["full_name"], cand_name):
                    continue
                institutions = [str(inst) for inst in (item.get("institution-name") or []) if inst]
                aff_score = _affiliation_score(institutions)
                if aff_score > best_score:
                    best_score = aff_score
                    best_orcid = f"https://orcid.org/{orcid_id}"
            if best_score == 2:
                break
        return best_orcid

    def _collect_person_links(self, faculty_id: int, orcid_url: str) -> int:
        orcid_id = orcid_url.rstrip("/").split("/")[-1]
        if not orcid_id:
            return 0
        payload = self._get_json(f"{self.base_url}/{orcid_id}/person")
        if not payload:
            return 0

        urls_node = payload.get("researcher-urls") or {}
        entries = urls_node.get("researcher-url") or [] if isinstance(urls_node, dict) else []
        saved = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            url_obj = entry.get("url")
            raw_url = url_obj.get("value") if isinstance(url_obj, dict) else url_obj
            link_url = clean_text(raw_url)
            if not link_url.startswith(("http://", "https://")):
                continue
            link_type = _classify_researcher_url(link_url)
            self.repo.add_link(faculty_id, link_type, link_url)
            saved += 1
        return saved

    def collect_identities(self, max_authors: int | None = None) -> dict[str, Any]:
        """Resolve missing ORCID identifiers and extract researcher URLs from ORCID profiles."""
        faculty_list = self.repo.list_faculty()
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        orcid_matched = 0
        person_links_saved = 0
        rate_limited = False
        try:
            for fac in faculty_list:
                orcid_url = clean_text(fac.get("orcid_url"))
                if not orcid_url:
                    orcid_url = self._find_orcid(fac) or ""
                    if orcid_url:
                        self.repo.upsert_faculty(FacultyUpsert(full_name=fac["full_name"], orcid_url=orcid_url))
                        orcid_matched += 1
                if orcid_url and self.fetch_person_links:
                    person_links_saved += self._collect_person_links(fac["id"], orcid_url)
        except ApiRateLimitError as exc:
            rate_limited = True
            logger.warning("[ORCID] %s — stopping identity stage cleanly.", exc)

        logger.info(
            "[ORCID] %d authors checked, %d new ORCIDs matched, %d profile links saved (rate_limited=%s)",
            len(faculty_list),
            orcid_matched,
            person_links_saved,
            rate_limited,
        )
        return {
            "authors_checked": len(faculty_list),
            "orcid_matched": orcid_matched,
            "person_links_saved": person_links_saved,
            "rate_limited": rate_limited,
        }

    def collect_works(self, max_authors: int | None = None) -> dict[str, Any]:
        """Collect ORCID-listed works for faculty members with an `orcid_url`."""
        faculty_list = [f for f in self.repo.list_faculty() if clean_text(f.get("orcid_url"))]
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        works_saved = 0
        rate_limited = False
        try:
            for fac in faculty_list:
                orcid_id = clean_text(fac.get("orcid_url")).rstrip("/").split("/")[-1]
                if not orcid_id:
                    continue
                payload = self._get_json(f"{self.base_url}/{orcid_id}/works")
                for group in (payload or {}).get("group") or []:
                    if not isinstance(group, dict):
                        continue
                    summaries = group.get("work-summary") or []
                    summary = summaries[0] if summaries and isinstance(summaries[0], dict) else None
                    if not summary:
                        continue
                    title = clean_text(((summary.get("title") or {}).get("title") or {}).get("value"))
                    if not title:
                        continue
                    doi: str | None = None
                    url_val = clean_text((summary.get("url") or {}).get("value")) or None
                    for ext in ((summary.get("external-ids") or {}).get("external-id") or []):
                        if isinstance(ext, dict) and str(ext.get("external-id-type") or "").lower() == "doi":
                            doi = clean_doi(ext.get("external-id-value"))
                            if doi:
                                break
                    pub_date_obj = summary.get("publication-date") or {}
                    yr_raw = ((pub_date_obj.get("year") or {}).get("value")) if isinstance(pub_date_obj, dict) else None
                    pub_year = int(yr_raw) if yr_raw and str(yr_raw).isdigit() else None
                    month_raw = ((pub_date_obj.get("month") or {}).get("value")) if isinstance(pub_date_obj, dict) else None
                    day_raw = ((pub_date_obj.get("day") or {}).get("value")) if isinstance(pub_date_obj, dict) else None
                    iso_parts = [str(pub_year)] if pub_year else []
                    if iso_parts and month_raw and str(month_raw).isdigit():
                        iso_parts.append(f"{int(month_raw):02d}")
                        if day_raw and str(day_raw).isdigit():
                            iso_parts.append(f"{int(day_raw):02d}")
                    pub_date = "-".join(iso_parts) if iso_parts else None

                    score = compute_publication_consistency_score(
                        has_doi=bool(doi),
                        faculty_consistency_score=fac.get("consistency_score"),
                        authoritative_source=True,
                        missing_date=not bool(pub_date or pub_year),
                    )
                    self.repo.upsert_publication(
                        PublicationStub(
                            faculty_id=fac["id"],
                            title=title,
                            publication_year=pub_year,
                            publication_date=pub_date,
                            work_type=clean_text(summary.get("type")) or None,
                            venue=clean_text((summary.get("journal-title") or {}).get("value")) or None,
                            doi=doi,
                            url=url_val or (f"https://doi.org/{doi}" if doi else None),
                            discovery_source="orcid",
                            is_faculty_work=True,
                            consistency_score=score,
                        )
                    )
                    works_saved += 1
        except ApiRateLimitError as exc:
            rate_limited = True
            logger.warning("[ORCID Works] %s — stopping ORCID works stage cleanly.", exc)

        logger.info(
            "[ORCID Works] %d works collected across %d ORCID authors (rate_limited=%s)",
            works_saved,
            len(faculty_list),
            rate_limited,
        )
        return {
            "authors_with_orcid": len(faculty_list),
            "publications_collected": works_saved,
            "rate_limited": rate_limited,
        }
