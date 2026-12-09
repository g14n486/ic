"""Isolated collector for ORCID Public API researcher identities, career, and works."""

from __future__ import annotations

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from typing import Any

from academic_core.collection_tracking import CollectionRunTracker, TaskOutcome
from academic_core.http import (
    ApiRateLimitError,
    CachedHttpClient,
    HostCircuitOpenError,
    QuotaExhaustedError,
)
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import (
    clean_doi,
    clean_text,
    generate_search_name_variants,
    merge_semicolon_values,
    names_match_compatible,
    normalize_ascii,
)

from ..config import FacultyConfig
from ..models import FacultyUpsert, HistoricalEntry, PublicationStub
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


def _extract_orcid_year(date_node: Any) -> int | None:
    if not isinstance(date_node, dict):
        return None
    year_node = date_node.get("year")
    val = year_node.get("value") if isinstance(year_node, dict) else None
    return int(val) if val and str(val).isdigit() else None


def _format_orcid_period(start_yr: int | None, end_yr: int | None) -> str:
    if start_yr and end_yr:
        return f"{start_yr}-{end_yr}"
    if start_yr:
        return f"{start_yr}-"
    if end_yr:
        return f"-{end_yr}"
    return ""


def _extract_orcid_affiliations(
    payload: dict[str, Any] | None,
    summary_key: str,
) -> tuple[str | None, list[dict[str, Any]]]:
    if not isinstance(payload, dict):
        return None, []
    labels: list[str] = []
    entries: list[dict[str, Any]] = []
    for group in payload.get("affiliation-group") or []:
        if not isinstance(group, dict):
            continue
        for item in group.get("summaries") or []:
            summary = item.get(summary_key) if isinstance(item, dict) else None
            if not isinstance(summary, dict):
                continue
            org = clean_text((summary.get("organization") or {}).get("name"))
            role = clean_text(summary.get("role-title") or summary.get("department-name"))
            if not org and not role:
                continue
            start_yr = _extract_orcid_year(summary.get("start-date"))
            end_yr = _extract_orcid_year(summary.get("end-date"))
            period = _format_orcid_period(start_yr, end_yr)
            title = f"{role} — {org}" if (role and org) else (org or role)
            labels.append(f"{title} ({period})" if period else title)
            entries.append({"title": title, "start_year": start_yr, "end_year": end_yr})
    return merge_semicolon_values(None, labels), entries


def _extract_orcid_fundings(payload: dict[str, Any] | None) -> tuple[str | None, list[dict[str, Any]]]:
    if not isinstance(payload, dict):
        return None, []
    labels: list[str] = []
    entries: list[dict[str, Any]] = []
    for group in payload.get("group") or []:
        if not isinstance(group, dict):
            continue
        summaries = group.get("funding-summary") or []
        summary = summaries[0] if summaries and isinstance(summaries[0], dict) else None
        if not summary:
            continue
        title = clean_text(((summary.get("title") or {}).get("title") or {}).get("value"))
        org = clean_text((summary.get("organization") or {}).get("name"))
        if not title and not org:
            continue
        start_yr = _extract_orcid_year(summary.get("start-date"))
        end_yr = _extract_orcid_year(summary.get("end-date"))
        period = _format_orcid_period(start_yr, end_yr)
        label_base = f"{title} — {org}" if (title and org) else (title or org)
        labels.append(f"{label_base} ({period})" if period else label_base)
        entries.append({"title": label_base, "start_year": start_yr, "end_year": end_yr})
    return merge_semicolon_values(None, labels), entries


class OrcidCollector:
    """Discovers verified USP/FEA-USP ORCID identifiers, profile links, career, and works."""

    def __init__(
        self,
        cfg: FacultyConfig,
        client: CachedHttpClient,
        repo: FacultyRepository,
        *,
        tracker: CollectionRunTracker | None = None,
    ) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
        self.tracker = tracker
        oc = cfg.sources.get("orcid", {})
        self.base_url = str(oc.get("base_url", "https://pub.orcid.org/v3.0")).rstrip("/")
        self.affiliation_query = str(oc.get("affiliation_query", "Paulo")).strip() or "Paulo"
        self.fetch_person_links = bool(oc.get("fetch_person_links", True))
        self.rows = int(oc.get("rows", 5))

    def _get_json(self, url: str, *, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        resp = self.client.get(
            url,
            params=params,
            headers={"Accept": "application/json"},
            service="orcid",
            raise_on_quota=True,
            raise_on_circuit_open=True,
        )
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

    def _fetch_person_links_data(self, orcid_url: str) -> list[tuple[str, str]]:
        orcid_id = orcid_url.rstrip("/").split("/")[-1]
        if not orcid_id:
            return []
        payload = self._get_json(f"{self.base_url}/{orcid_id}/person")
        if not payload:
            return []

        urls_node = payload.get("researcher-urls") or {}
        entries = urls_node.get("researcher-url") or [] if isinstance(urls_node, dict) else []
        links: list[tuple[str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            url_obj = entry.get("url")
            raw_url = url_obj.get("value") if isinstance(url_obj, dict) else url_obj
            link_url = clean_text(raw_url)
            if not link_url.startswith(("http://", "https://")):
                continue
            links.append((_classify_researcher_url(link_url), link_url))
        return links

    def _fetch_career_sections_data(
        self,
        faculty: dict[str, Any],
        orcid_url: str,
    ) -> tuple[FacultyUpsert | None, list[HistoricalEntry]]:
        orcid_id = orcid_url.rstrip("/").split("/")[-1]
        if not orcid_id:
            return None, []
        edu_summary, edu_entries = _extract_orcid_affiliations(
            self._get_json(f"{self.base_url}/{orcid_id}/educations"),
            "education-summary",
        )
        emp_summary, emp_entries = _extract_orcid_affiliations(
            self._get_json(f"{self.base_url}/{orcid_id}/employments"),
            "employment-summary",
        )
        fund_summary, fund_entries = _extract_orcid_fundings(
            self._get_json(f"{self.base_url}/{orcid_id}/fundings"),
        )
        upsert = (
            FacultyUpsert(
                full_name=faculty["full_name"],
                orcid_url=orcid_url,
                educations_summary=edu_summary,
                employments_summary=emp_summary,
                fundings_summary=fund_summary,
            )
            if any((edu_summary, emp_summary, fund_summary))
            else None
        )
        history_entries: list[HistoricalEntry] = []
        section_specs = (
            ("educations", "Formação Acadêmica (ORCID)", edu_entries),
            ("employments", "Vínculo Profissional (ORCID)", emp_entries),
            ("fundings", "Financiamento/Projeto (ORCID)", fund_entries),
        )
        for key, record_type, rows in section_specs:
            src_url = f"{orcid_url}/{key}"
            for item in rows:
                if item["start_year"] is None and item["end_year"] is None:
                    continue
                history_entries.append(
                    HistoricalEntry(
                        faculty_id=int(faculty["id"]),
                        source_name=f"orcid:{key}",
                        source_url=src_url,
                        record_type=record_type,
                        role_or_title=item["title"],
                        start_year=item["start_year"],
                        end_year=item["end_year"] or item["start_year"],
                    )
                )
        return upsert, history_entries

    def _fetch_identity_bundle(
        self,
        fac: dict[str, Any],
    ) -> tuple[str, bool, list[tuple[str, str]], FacultyUpsert | None, list[HistoricalEntry]]:
        orcid_url = clean_text(fac.get("orcid_url"))
        matched_new = False
        if not orcid_url:
            orcid_url = self._find_orcid(fac) or ""
            matched_new = bool(orcid_url)
        links: list[tuple[str, str]] = []
        career_upsert: FacultyUpsert | None = None
        history_entries: list[HistoricalEntry] = []
        if orcid_url and self.fetch_person_links:
            links = self._fetch_person_links_data(orcid_url)
            career_upsert, history_entries = self._fetch_career_sections_data(fac, orcid_url)
        return orcid_url, matched_new, links, career_upsert, history_entries

    def _parse_works_for_faculty(self, fac: dict[str, Any]) -> list[PublicationStub]:
        fid = int(fac["id"])
        orcid_id = clean_text(fac.get("orcid_url")).rstrip("/").split("/")[-1]
        if not orcid_id:
            return []
        payload = self._get_json(f"{self.base_url}/{orcid_id}/works")
        batch: list[PublicationStub] = []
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
            batch.append(
                PublicationStub(
                    faculty_id=fid,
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
        return batch

    def collect_identities(
        self,
        max_authors: int | None = None,
        *,
        recollect_all: bool = False,
    ) -> dict[str, Any]:
        """Resolve missing ORCID identifiers and extract researcher URLs/career sections."""
        faculty_list = self.repo.list_faculty_targets(include_student_representatives=False)
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        already_done = (
            self.tracker.already_collected_entities(
                source_system_code="orcid",
                task_type_code="orcid_identity",
                ttl_hours=self.cfg.http.cache_ttl_hours,
            )
            if (self.tracker and not recollect_all)
            else set()
        )
        pending = [f for f in faculty_list if int(f["id"]) not in already_done]

        orcid_matched = 0
        person_links_saved = 0
        rate_limited = False
        trip_exc: Exception | None = None
        processed_ids: set[int] = set()
        results: list[
            tuple[dict[str, Any], str, bool, list[tuple[str, str]], FacultyUpsert | None, list[HistoricalEntry]]
        ] = []

        if pending:
            with ThreadPoolExecutor(max_workers=4) as pool:
                future_map: dict[Future[Any], dict[str, Any]] = {
                    pool.submit(self._fetch_identity_bundle, fac): fac for fac in pending
                }
                for fut in as_completed(future_map):
                    fac = future_map[fut]
                    try:
                        orcid_url, matched_new, links, career_upsert, history_entries = fut.result()
                    except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
                        rate_limited = True
                        trip_exc = exc
                        for other in future_map:
                            other.cancel()
                        break
                    processed_ids.add(int(fac["id"]))
                    results.append((fac, orcid_url, matched_new, links, career_upsert, history_entries))

        if results:
            outcomes: list[TaskOutcome] = []
            with self.repo.transaction() as conn:
                for fac, orcid_url, matched_new, links, career_upsert, history_entries in results:
                    fid = int(fac["id"])
                    if matched_new and orcid_url:
                        self.repo.upsert_faculty(FacultyUpsert(full_name=fac["full_name"], orcid_url=orcid_url), conn=conn)
                        orcid_matched += 1
                    for link_type, link_url in links:
                        self.repo.add_link(fid, link_type, link_url, conn=conn)
                        person_links_saved += 1
                    if career_upsert is not None:
                        self.repo.upsert_faculty(career_upsert, conn=conn)
                    for hist in history_entries:
                        self.repo.add_historical_record(hist, conn=conn)
                    outcomes.append(
                        TaskOutcome(
                            source_system_code="orcid",
                            task_type_code="orcid_identity",
                            status="collected" if orcid_url else "no_data",
                            entity_id=fid,
                        )
                    )
            if self.tracker:
                self.tracker.record_tasks_batch(outcomes)

        if trip_exc is not None:
            logger.warning("[ORCID] %s — stopping identity stage cleanly.", trip_exc)
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in pending
                    if int(f["id"]) not in processed_ids
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="orcid",
                    task_type_code="orcid_identity",
                    targets=remaining,
                    reason_code=getattr(trip_exc, "reason_code", "http_429"),
                    detail=str(trip_exc),
                )

        logger.info(
            "[ORCID] %d authors checked, %d new ORCIDs matched, %d profile links saved (rate_limited=%s)",
            len(pending),
            orcid_matched,
            person_links_saved,
            rate_limited,
        )
        return {
            "authors_checked": len(pending),
            "orcid_matched": orcid_matched,
            "person_links_saved": person_links_saved,
            "rate_limited": rate_limited,
        }

    def collect_works(
        self,
        max_authors: int | None = None,
        *,
        recollect_all: bool = False,
    ) -> dict[str, Any]:
        """Collect ORCID-listed works for faculty members with an `orcid_url`."""
        faculty_list = [
            f
            for f in self.repo.list_faculty_targets(include_student_representatives=False)
            if clean_text(f.get("orcid_url"))
        ]
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        already_done = (
            self.tracker.already_collected_entities(
                source_system_code="orcid",
                task_type_code="orcid_works",
                ttl_hours=self.cfg.http.cache_ttl_hours,
            )
            if (self.tracker and not recollect_all)
            else set()
        )
        pending = [f for f in faculty_list if int(f["id"]) not in already_done]

        works_saved = 0
        rate_limited = False
        trip_exc: Exception | None = None
        processed_ids: set[int] = set()
        parsed_batches: list[tuple[int, list[PublicationStub]]] = []

        if pending:
            with ThreadPoolExecutor(max_workers=4) as pool:
                future_map: dict[Future[list[PublicationStub]], dict[str, Any]] = {
                    pool.submit(self._parse_works_for_faculty, fac): fac for fac in pending
                }
                for fut in as_completed(future_map):
                    fac = future_map[fut]
                    try:
                        batch = fut.result()
                    except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
                        rate_limited = True
                        trip_exc = exc
                        for other in future_map:
                            other.cancel()
                        break
                    fid = int(fac["id"])
                    processed_ids.add(fid)
                    parsed_batches.append((fid, batch))

        if parsed_batches:
            all_stubs = [stub for _, batch in parsed_batches for stub in batch]
            if all_stubs:
                with self.repo.transaction() as conn:
                    self.repo.upsert_publications_batch(all_stubs, conn=conn)
                works_saved = len(all_stubs)
            if self.tracker:
                self.tracker.record_tasks_batch(
                    [
                        TaskOutcome(
                            source_system_code="orcid",
                            task_type_code="orcid_works",
                            status="collected" if batch else "no_data",
                            entity_id=fid,
                        )
                        for fid, batch in parsed_batches
                    ]
                )

        if trip_exc is not None:
            logger.warning("[ORCID Works] %s — stopping ORCID works stage cleanly.", trip_exc)
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in pending
                    if int(f["id"]) not in processed_ids
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="orcid",
                    task_type_code="orcid_works",
                    targets=remaining,
                    reason_code=getattr(trip_exc, "reason_code", "http_429"),
                    detail=str(trip_exc),
                )

        logger.info(
            "[ORCID Works] %d works collected across %d ORCID authors (rate_limited=%s)",
            works_saved,
            len(pending),
            rate_limited,
        )
        return {
            "authors_with_orcid": len(pending),
            "publications_collected": works_saved,
            "rate_limited": rate_limited,
        }
