"""Stage 1 mentor-student thesis collector (`teses.usp.br`, CAPES Open Data, `bdta.abcd.usp.br`)."""

from __future__ import annotations

import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import date
from typing import Any
from urllib.parse import urljoin

import requests
from academic_core.capes_catalog import (
    CAPES_CKAN_SEARCH_URL,
    CapesThesisRecord,
    discover_capes_catalog_urls,
    download_capes_year_csv_streaming,
    iter_capes_csv_text,
    load_usp_capes_records,
    sanitize_local_capes_csv_files,
)
from academic_core.collection_tracking import CollectionRunTracker, TaskOutcome
from academic_core.http import (
    ApiRateLimitError,
    CachedHttpClient,
    HostCircuitOpenError,
    QuotaExhaustedError,
    classify_request_exception_reason,
)
from academic_core.scoring import (
    compute_mentorship_consistency_score,
    compute_publication_consistency_score,
)
from academic_core.text import (
    clean_abstract,
    clean_text,
    extract_years,
    names_match_compatible,
    normalize_ascii,
    to_iso_date,
)
from lxml import etree
from lxml import html as lxml_html

from ..config import FacultyConfig
from ..models import MentorshipLink, PublicationStub
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)

_TESES_USP_SEARCH = "https://www.teses.usp.br/index.php"
_BDTA_USP_SEARCH = "https://bdta.abcd.usp.br/result.php"


def infer_student_department(program: str | None, area: str | None = None, unit: str | None = None) -> str:
    """Normalize a USP/CAPES program or area string into a clean FEA-USP department label."""
    combined = normalize_ascii(" ".join(p for p in (program, area, unit) if p))
    if not combined:
        return "FEA-USP (Outro)"
    if any(tok in combined for tok in ("economia", "ipe", "econometria", "desenvolvimento economico", "historia economica")):
        return "Economia"
    if "atuaria" in combined and "contabil" not in combined:
        return "Contabilidade e Atuária"
    if any(tok in combined for tok in ("contabil", "controladoria", "ciencias contabeis")):
        return "Contabilidade e Atuária"
    if any(tok in combined for tok in ("administracao", "gestao", "financas", "marketing", "estrategia", "empreendedorismo")):
        return "Administração"
    if raw := clean_text(program or area or unit):
        return raw
    return "FEA-USP (Outro)"


def normalize_degree_level(raw_level: str | None) -> str:
    """Normalize degree descriptions into `graduacao_tcc | mestrado | doutorado | livre_docencia`."""
    low = normalize_ascii(raw_level)
    if any(tok in low for tok in ("livre docencia", "livre-docencia", "livredocencia")):
        return "livre_docencia"
    if any(tok in low for tok in ("doutor", "phd", "doctor")):
        return "doutorado"
    if any(tok in low for tok in ("mestr", "master", "profissional")):
        return "mestrado"
    if any(tok in low for tok in ("graduac", "tcc", "monografia", "bacharel", "trabalho de conclusao")):
        return "graduacao_tcc"
    return clean_text(raw_level).lower() or "mestrado"


def _is_fea_usp_unit(unit: str | None, program: str | None = None, ies: str | None = None) -> bool:
    """Return True if metadata indicates FEA-USP (including IPE-USP)."""
    norm_ies = normalize_ascii(ies)
    if norm_ies and not any(tok in norm_ies for tok in ("universidade de sao paulo", "usp")):
        return False
    combined = normalize_ascii(f"{unit or ''} {program or ''}")
    return any(
        tok in combined
        for tok in ("fea", "economia administracao", "ipe", "economia", "administracao", "contabilidade", "controladoria", "atuaria")
    )


def _match_faculty_by_name(
    name: str,
    faculty_rows: list[dict[str, Any]],
    repo: FacultyRepository,
) -> tuple[dict[str, Any] | None, bool]:
    """Match a mentor name string against loaded `faculty` rows; returns `(row, exact_match)`."""
    cleaned = clean_text(name)
    if not cleaned:
        return None, False
    canon = repo.overrides.canonicalize_name(cleaned)
    for row in faculty_rows:
        if row["normalized_name"] == canon:
            return row, True
    for row in faculty_rows:
        if names_match_compatible(cleaned, row["full_name"]):
            return row, False
        alts = [a.strip() for a in (row.get("display_name_alternatives") or "").split(";") if a.strip()]
        if any(names_match_compatible(cleaned, alt) for alt in alts):
            return row, False
    return None, False


_TESES_XP_ROWS = None  # compiled lazily via lxml.etree below
_XP_TESES_ROWS = etree.XPath("//div[contains(@class, 'dadosLinha')] | //tr[.//a[contains(@href, 'disponiveis/') or contains(@href, 'tde_busca')]]")
_XP_TESES_LINKS = etree.XPath(".//a[contains(@href, 'disponiveis/') or contains(@href, 'tde_busca') or contains(@href, 'teses.usp.br')]")
_XP_BDTA_BLOCKS = etree.XPath("//div[contains(@class, 'result') or contains(@class, 'item')] | //tr[.//a[contains(@href, '/item/') or contains(@href, 'handle/')]]")
_XP_BDTA_LINKS = etree.XPath(".//a[contains(@href, '/item/') or contains(@href, 'handle/')]")
_BDTA_AUTHOR_RE = re.compile(r"(?:Autor(?:a)?)\s*:\s*([^|.\n]+)", flags=re.IGNORECASE)
_BDTA_COURSE_RE = re.compile(r"(?:Curso|Departamento)\s*:\s*([^|.\n]+)", flags=re.IGNORECASE)


def _parse_teses_usp_list(html_text: str, base_url: str) -> list[dict[str, Any]]:
    """Parse search result rows from `teses.usp.br`."""
    if not html_text or not html_text.strip():
        return []
    try:
        tree = lxml_html.fromstring(html_text)
    except (etree.ParserError, ValueError):
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    rows = _XP_TESES_ROWS(tree)
    for row in rows:
        links = _XP_TESES_LINKS(row)
        if not links:
            continue
        title = clean_text(links[0].text_content())
        href = clean_text(links[0].get("href"))
        if not title or not href:
            continue
        url = urljoin(base_url, href)
        if url in seen:
            continue
        seen.add(url)

        text = clean_text(row.text_content())
        author = ""
        if m := re.search(r"(?:Autor(?:a)?)\s*:\s*([^|;\n]+)", text, flags=re.IGNORECASE):
            author = clean_text(m.group(1))
        mentor_role = "coorientador" if "coorientador" in text.lower() else "orientador"
        unit = ""
        if m := re.search(r"(?:Unidade|Faculdade)\s*:\s*([^|;\n]+)", text, flags=re.IGNORECASE):
            unit = clean_text(m.group(1))
        program = ""
        if m := re.search(r"(?:Programa|Área)\s*:\s*([^|;\n]+)", text, flags=re.IGNORECASE):
            program = clean_text(m.group(1))
        degree = ""
        if m := re.search(r"\b(Doutorado|Mestrado|Livre[- ]Doc[êe]ncia)\b", text, flags=re.IGNORECASE):
            degree = m.group(1)
        years = [y for y in extract_years(text) if 1946 <= y <= 2035]
        abstract = None
        if m := re.search(r"Resumo\s*:\s*(.+)$", text, flags=re.IGNORECASE):
            abstract = clean_abstract(m.group(1))
        keywords = None
        if m := re.search(r"Palavras[- ]chave\s*:\s*([^|\n]+)", text, flags=re.IGNORECASE):
            keywords = clean_text(m.group(1))

        items.append(
            {
                "title": title,
                "url": url,
                "student_name": author,
                "mentor_role": mentor_role,
                "unit": unit,
                "program": program,
                "degree": degree,
                "year": years[-1] if years else None,
                "abstract": abstract,
                "keywords": keywords,
            }
        )
    return items


def _parse_bdta_list(html_text: str, base_url: str) -> list[dict[str, Any]]:
    """Parse search results from `bdta.abcd.usp.br` (undergraduate TCCs)."""
    if not html_text or not html_text.strip():
        return []
    try:
        tree = lxml_html.fromstring(html_text)
    except (etree.ParserError, ValueError):
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    blocks = _XP_BDTA_BLOCKS(tree)
    for block in blocks:
        anchors = _XP_BDTA_LINKS(block)
        if not anchors:
            continue
        title = clean_text(anchors[0].text_content())
        href = clean_text(anchors[0].get("href"))
        if not title or not href:
            continue
        url = urljoin(base_url, href)
        if url in seen:
            continue
        seen.add(url)

        text = clean_text(block.text_content())
        author = ""
        if m := _BDTA_AUTHOR_RE.search(text):
            author = clean_text(m.group(1))
        program = ""
        if m := _BDTA_COURSE_RE.search(text):
            program = clean_text(m.group(1))
        years = [y for y in extract_years(text) if 1946 <= y <= 2035]
        items.append(
            {
                "title": title,
                "url": url,
                "student_name": author,
                "program": program,
                "year": years[-1] if years else None,
            }
        )
    return items


class MentorshipCollector:
    """Collects FEA-USP faculty-mentored student theses (`teses.usp.br`, CAPES, `bdta.abcd.usp.br`)."""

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
        m_cfg = cfg.sources.get("mentorships", {})
        self.teses_url = str(m_cfg.get("teses_url", _TESES_USP_SEARCH))
        self.bdta_url = str(m_cfg.get("bdta_url", _BDTA_USP_SEARCH))
        self.capes_ckan_url = str(m_cfg.get("capes_ckan_url", CAPES_CKAN_SEARCH_URL))
        self.enable_teses_usp = bool(m_cfg.get("enable_teses_usp", True))
        self.enable_capes = bool(m_cfg.get("enable_capes", True))
        self.enable_bdta_usp = bool(m_cfg.get("enable_bdta_usp", True))
        self.capes_min_year = int(m_cfg.get("capes_min_year", 1987))
        self.degree_levels = [normalize_degree_level(lvl) for lvl in (m_cfg.get("degree_levels") or []) if str(lvl).strip()]

    def _degree_allowed(self, degree_level: str) -> bool:
        return not self.degree_levels or degree_level in self.degree_levels

    def _build_mentorship_pair(
        self,
        *,
        mentor_row: dict[str, Any],
        mentor_exact: bool,
        mentor_role: str,
        student_name: str,
        title: str,
        degree_level: str,
        defense_year: int | None,
        defense_date: str | None,
        department: str,
        program: str | None,
        abstract: str | None,
        keywords: str | None,
        url: str | None,
        discovery_source: str,
        unit_verified: bool,
    ) -> tuple[PublicationStub, MentorshipLink] | None:
        if not title or not student_name or not self._degree_allowed(degree_level):
            return None

        pub_score = compute_publication_consistency_score(
            has_doi=False,
            has_institutional_handle=("usp.br" in (url or "").lower()),
            faculty_consistency_score=mentor_row.get("consistency_score"),
            authoritative_source=True,
            missing_date=(defense_year is None),
        )
        stub = PublicationStub(
            title=title,
            faculty_id=None,
            is_faculty_work=False,
            publication_year=defense_year,
            publication_date=to_iso_date(defense_date) or (str(defense_year) if defense_year else None),
            work_type="dissertation",
            venue=program or "FEA-USP",
            language="pt",
            url=url,
            authors=[student_name],
            discovery_source=discovery_source,
            keywords=keywords,
            abstract=abstract,
            consistency_score=pub_score,
        )
        mentorship_score = compute_mentorship_consistency_score(
            mentor_exact_match=mentor_exact,
            institutional_unit_verified=unit_verified,
            degree_level_known=bool(degree_level),
            defense_year_known=(defense_year is not None),
            mentor_faculty_score=mentor_row.get("consistency_score"),
        )
        link = MentorshipLink(
            publication_id=0,
            mentor_faculty_id=int(mentor_row["id"]),
            mentor_name=mentor_row["full_name"],
            mentor_role=mentor_role,
            student_name=student_name,
            student_department=department,
            student_program=clean_text(program) or None,
            degree_level=degree_level,
            defense_year=defense_year,
            relation_type="student_thesis",
            is_mentor_coauthored=False,
            consistency_score=mentorship_score,
            discovery_source=discovery_source,
        )
        return stub, link

    def _collect_teses_usp(self, faculty_rows: list[dict[str, Any]]) -> int:
        if not faculty_rows:
            return 0
        saved = 0
        consecutive_404 = 0
        processed_ids: set[int] = set()
        outcomes: list[TaskOutcome] = []
        all_pairs: list[tuple[PublicationStub, MentorshipLink]] = []
        trip_exc: Exception | None = None
        retired_404 = False

        def _fetch_parse(fac: dict[str, Any]) -> tuple[dict[str, Any], int | None, list[tuple[PublicationStub, MentorshipLink]]]:
            resp = self.client.get(
                self.teses_url,
                params={"option": "com_jumi", "fileid": "17", "Itemid": "159", "orientador": fac["full_name"]},
                service="teses_usp",
                raise_on_quota=True,
                raise_on_circuit_open=True,
            )
            if not resp or resp.status_code != 200:
                return fac, (resp.status_code if resp else None), []
            batch: list[tuple[PublicationStub, MentorshipLink]] = []
            for item in _parse_teses_usp_list(resp.text, self.teses_url):
                unit_ok = _is_fea_usp_unit(item.get("unit"), item.get("program"), "USP")
                if item.get("unit") and not unit_ok:
                    continue
                dept = infer_student_department(item.get("program"), None, item.get("unit") or fac.get("departamento"))
                degree_level = normalize_degree_level(item.get("degree"))
                if pair := self._build_mentorship_pair(
                    mentor_row=fac,
                    mentor_exact=True,
                    mentor_role=str(item.get("mentor_role") or "orientador"),
                    student_name=str(item.get("student_name") or ""),
                    title=str(item.get("title") or ""),
                    degree_level=degree_level,
                    defense_year=item.get("year"),
                    defense_date=str(item["year"]) if item.get("year") else None,
                    department=dept,
                    program=item.get("program"),
                    abstract=item.get("abstract"),
                    keywords=item.get("keywords"),
                    url=item.get("url"),
                    discovery_source="teses_usp",
                    unit_verified=unit_ok or True,
                ):
                    batch.append(pair)
            return fac, 200, batch

        with ThreadPoolExecutor(max_workers=4) as pool:
            future_map: dict[
                Future[tuple[dict[str, Any], int | None, list[tuple[PublicationStub, MentorshipLink]]]],
                dict[str, Any],
            ] = {pool.submit(_fetch_parse, fac): fac for fac in faculty_rows}
            for fut in as_completed(future_map):
                try:
                    fac, status_code, batch = fut.result()
                except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
                    trip_exc = exc
                    for other in future_map:
                        other.cancel()
                    break
                fid = int(fac["id"])
                processed_ids.add(fid)
                if status_code != 200:
                    if status_code == 404:
                        consecutive_404 += 1
                    else:
                        consecutive_404 = 0
                    outcomes.append(
                        TaskOutcome(
                            source_system_code="teses_usp",
                            task_type_code="teses_usp_mentor",
                            status="not_collected",
                            entity_id=fid,
                            reason_code="endpoint_unavailable" if status_code == 404 else "connect_timeout",
                            label=str(fac["full_name"]),
                        )
                    )
                    if consecutive_404 >= 3:
                        retired_404 = True
                        for other in future_map:
                            other.cancel()
                        break
                    continue

                consecutive_404 = 0
                all_pairs.extend(batch)
                outcomes.append(
                    TaskOutcome(
                        source_system_code="teses_usp",
                        task_type_code="teses_usp_mentor",
                        status="collected" if batch else "no_data",
                        entity_id=fid,
                    )
                )

        if all_pairs:
            with self.repo.transaction():
                saved = self.repo.upsert_mentorships_batch(all_pairs)
        if self.tracker and outcomes:
            self.tracker.record_tasks_batch(outcomes)
        if retired_404:
            logger.warning("[Teses USP] Endpoint returned 404 repeatedly — skipping remaining mentors.")
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in faculty_rows
                    if int(f["id"]) not in processed_ids
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="teses_usp",
                    task_type_code="teses_usp_mentor",
                    targets=remaining,
                    reason_code="endpoint_unavailable",
                    detail="teses.usp.br legacy search URL retired (HTTP 404)",
                )
        elif trip_exc is not None and self.tracker:
            remaining = [
                (int(f["id"]), None, str(f["full_name"]))
                for f in faculty_rows
                if int(f["id"]) not in processed_ids
            ]
            self.tracker.mark_remaining_not_collected(
                source_system_code="teses_usp",
                task_type_code="teses_usp_mentor",
                targets=remaining,
                reason_code=getattr(trip_exc, "reason_code", "host_circuit_open"),
                detail=str(trip_exc),
            )
        return saved

    def _collect_bdta_usp(self, faculty_rows: list[dict[str, Any]]) -> int:
        if not self._degree_allowed("graduacao_tcc") or not faculty_rows:
            return 0
        saved = 0
        processed_ids: set[int] = set()
        outcomes: list[TaskOutcome] = []
        all_pairs: list[tuple[PublicationStub, MentorshipLink]] = []
        trip_exc: Exception | None = None

        def _fetch_parse(fac: dict[str, Any]) -> tuple[dict[str, Any], int | None, list[tuple[PublicationStub, MentorshipLink]]]:
            resp = self.client.get(
                self.bdta_url,
                params={"search[]": f'"{fac["full_name"]}" FEA'},
                service="bdta_usp",
                raise_on_quota=True,
                raise_on_circuit_open=True,
            )
            if not resp or resp.status_code != 200:
                return fac, (resp.status_code if resp else None), []
            batch: list[tuple[PublicationStub, MentorshipLink]] = []
            for item in _parse_bdta_list(resp.text, self.bdta_url):
                dept = infer_student_department(item.get("program"), None, fac.get("departamento"))
                if pair := self._build_mentorship_pair(
                    mentor_row=fac,
                    mentor_exact=True,
                    mentor_role="orientador",
                    student_name=str(item.get("student_name") or ""),
                    title=str(item.get("title") or ""),
                    degree_level="graduacao_tcc",
                    defense_year=item.get("year"),
                    defense_date=str(item["year"]) if item.get("year") else None,
                    department=dept,
                    program=item.get("program") or "Graduação FEA-USP",
                    abstract=None,
                    keywords=None,
                    url=item.get("url"),
                    discovery_source="bdta_usp",
                    unit_verified=True,
                ):
                    batch.append(pair)
            return fac, 200, batch

        with ThreadPoolExecutor(max_workers=4) as pool:
            future_map: dict[
                Future[tuple[dict[str, Any], int | None, list[tuple[PublicationStub, MentorshipLink]]]],
                dict[str, Any],
            ] = {pool.submit(_fetch_parse, fac): fac for fac in faculty_rows}
            for fut in as_completed(future_map):
                try:
                    fac, status_code, batch = fut.result()
                except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
                    trip_exc = exc
                    for other in future_map:
                        other.cancel()
                    break
                fid = int(fac["id"])
                processed_ids.add(fid)
                if status_code != 200:
                    outcomes.append(
                        TaskOutcome(
                            source_system_code="bdta_usp",
                            task_type_code="bdta_mentor",
                            status="not_collected",
                            entity_id=fid,
                            reason_code="connect_timeout" if status_code is None else "http_error",
                            label=str(fac["full_name"]),
                        )
                    )
                    continue
                all_pairs.extend(batch)
                outcomes.append(
                    TaskOutcome(
                        source_system_code="bdta_usp",
                        task_type_code="bdta_mentor",
                        status="collected" if batch else "no_data",
                        entity_id=fid,
                    )
                )

        if all_pairs:
            with self.repo.transaction():
                saved = self.repo.upsert_mentorships_batch(all_pairs)
        if self.tracker and outcomes:
            self.tracker.record_tasks_batch(outcomes)
        if trip_exc is not None and self.tracker:
            remaining = [
                (int(f["id"]), None, str(f["full_name"]))
                for f in faculty_rows
                if int(f["id"]) not in processed_ids
            ]
            self.tracker.mark_remaining_not_collected(
                source_system_code="bdta_usp",
                task_type_code="bdta_mentor",
                targets=remaining,
                reason_code=getattr(trip_exc, "reason_code", "host_circuit_open"),
                detail=str(trip_exc),
            )
        return saved

    def _capes_records_to_batch(
        self,
        records: list[CapesThesisRecord],
        faculty_rows: list[dict[str, Any]],
    ) -> list[tuple[PublicationStub, MentorshipLink]]:
        batch: list[tuple[PublicationStub, MentorshipLink]] = []
        for rec in records:
            if not _is_fea_usp_unit(rec.program, rec.knowledge_area, rec.ies or rec.ies_acronym):
                continue
            degree_level = normalize_degree_level(rec.degree_raw)
            dept = infer_student_department(rec.program, rec.knowledge_area, rec.ies)
            mentor_pairs = [(m, "orientador") for m in rec.advisors] + [(m, "coorientador") for m in rec.co_advisors]
            for mentor_name, m_role in mentor_pairs:
                mentor_row, exact = _match_faculty_by_name(mentor_name, faculty_rows, self.repo)
                if mentor_row is None:
                    continue
                if pair := self._build_mentorship_pair(
                    mentor_row=mentor_row,
                    mentor_exact=exact,
                    mentor_role=m_role,
                    student_name=rec.student_name,
                    title=rec.title,
                    degree_level=degree_level,
                    defense_year=rec.year,
                    defense_date=rec.defense_date or (str(rec.year) if rec.year else None),
                    department=dept,
                    program=rec.program or None,
                    abstract=rec.abstract or None,
                    keywords=rec.keywords or None,
                    url=rec.fulltext_url or None,
                    discovery_source="capes",
                    unit_verified=True,
                ):
                    batch.append(pair)
        return batch

    def process_capes_csv_text(self, csv_text: str, faculty_rows: list[dict[str, Any]]) -> int:
        """Parse a CAPES catalog CSV payload (1987-2012 or 2013+) and persist FEA-USP mentorship theses."""
        records = list(iter_capes_csv_text(csv_text))
        batch = self._capes_records_to_batch(records, faculty_rows)
        return self.repo.upsert_mentorships_batch(batch)

    def _collect_capes_cached_csvs(self, faculty_rows: list[dict[str, Any]]) -> int:
        """Sanitize local CAPES CSVs, fetch missing thesis catalog years via streaming, and persist in batch."""
        capes_dir = self.cfg.paths.publications_cache_dir / "capes"
        capes_dir.mkdir(parents=True, exist_ok=True)
        sanitize_local_capes_csv_files(capes_dir)

        saved = 0
        local_years: set[int] = set()
        for path in sorted(capes_dir.glob("capes_*.csv")):
            if m := re.search(r"capes_(\d{4})\.csv$", path.name):
                yr = int(m.group(1))
                if yr >= self.capes_min_year and path.stat().st_size > 1024:
                    local_years.add(yr)

        for yr in sorted(local_years):
            records = load_usp_capes_records(capes_dir, yr)
            batch = self._capes_records_to_batch(records, faculty_rows)
            if batch:
                saved += self.repo.upsert_mentorships_batch(batch)
            if self.tracker:
                self.tracker.record_task(
                    source_system_code="capes",
                    task_type_code="capes_year_catalog",
                    status="collected" if batch else "no_data",
                    target_key=f"capes_catalog:{yr}",
                )

        # Discover remote thesis catalog URLs only for missing years (or when cache is empty)
        max_expected_year = date.today().year
        if len(local_years) >= (max_expected_year - self.capes_min_year):
            return saved

        try:
            catalog_urls = discover_capes_catalog_urls(
                self.client.session,
                ckan_url=self.capes_ckan_url,
                timeout=(self.cfg.http.connect_timeout_seconds, self.cfg.http.read_timeout_seconds),
                min_year=self.capes_min_year,
            )
        except requests.RequestException as exc:
            logger.warning("[CAPES] CKAN catalog lookup failed (%s) — keeping local years.", exc)
            if self.tracker:
                self.tracker.record_task(
                    source_system_code="capes",
                    task_type_code="capes_year_catalog",
                    status="not_collected",
                    target_key="capes_catalog:ckan_index",
                    reason_code=classify_request_exception_reason(exc),
                    detail=str(exc),
                )
            return saved

        missing_years = [(yr, url) for yr, url in sorted(catalog_urls.items()) if yr not in local_years]
        processed_missing: set[int] = set()
        for yr, url in missing_years:
            if self.client.circuit_breaker.is_blocked(url):
                break
            dest = capes_dir / f"capes_{yr}.csv"
            try:
                downloaded = download_capes_year_csv_streaming(
                    self.client.session,
                    url,
                    dest,
                    connect_timeout=self.cfg.http.connect_timeout_seconds,
                    read_timeout=max(20.0, self.cfg.http.read_timeout_seconds),
                )
                self.client.circuit_breaker.record_success(url)
            except requests.RequestException as exc:
                self.client.circuit_breaker.record_failure(url, str(exc))
                reason = classify_request_exception_reason(exc)
                logger.warning("[CAPES] Year %d download failed (%s) — marking not_collected.", yr, exc)
                if self.tracker:
                    self.tracker.record_task(
                        source_system_code="capes",
                        task_type_code="capes_year_catalog",
                        status="not_collected",
                        target_key=f"capes_catalog:{yr}",
                        reason_code=reason,
                        detail=str(exc),
                        label=f"capes_{yr}.csv",
                    )
                processed_missing.add(yr)
                continue

            processed_missing.add(yr)
            if downloaded:
                records = load_usp_capes_records(capes_dir, yr)
                batch = self._capes_records_to_batch(records, faculty_rows)
                if batch:
                    saved += self.repo.upsert_mentorships_batch(batch)
                if self.tracker:
                    self.tracker.record_task(
                        source_system_code="capes",
                        task_type_code="capes_year_catalog",
                        status="collected" if batch else "no_data",
                        target_key=f"capes_catalog:{yr}",
                    )

        unprocessed = [(None, f"capes_catalog:{yr}", f"capes_{yr}.csv") for yr, _ in missing_years if yr not in processed_missing]
        if unprocessed and self.tracker:
            self.tracker.mark_remaining_not_collected(
                source_system_code="capes",
                task_type_code="capes_year_catalog",
                targets=unprocessed,
                reason_code="host_circuit_open",
                detail="dadosabertos.capes.gov.br circuit breaker opened",
            )
        return saved

    def collect(self, max_mentors: int | None = None) -> dict[str, Any]:
        """Collect FEA-USP student theses & mentor relations across configured sources."""
        faculty_rows = self.repo.list_faculty_targets(include_student_representatives=False)
        if max_mentors is not None:
            faculty_rows = faculty_rows[:max_mentors]

        teses_saved = 0
        capes_saved = 0
        bdta_saved = 0
        rate_limited = False
        try:
            if self.enable_teses_usp:
                teses_saved = self._collect_teses_usp(faculty_rows)
            if self.enable_capes:
                capes_saved = self._collect_capes_cached_csvs(faculty_rows)
            if self.enable_bdta_usp:
                bdta_saved = self._collect_bdta_usp(faculty_rows)
        except (QuotaExhaustedError, ApiRateLimitError) as exc:
            rate_limited = True
            logger.warning("[Mentorships] %s — stopping mentorship stage cleanly.", exc)

        total = teses_saved + capes_saved + bdta_saved
        logger.info(
            "[Mentorships] %d theses collected (teses_usp=%d, capes=%d, bdta_usp=%d, rate_limited=%s)",
            total,
            teses_saved,
            capes_saved,
            bdta_saved,
            rate_limited,
        )
        return {
            "mentors_checked": len(faculty_rows),
            "teses_usp_saved": teses_saved,
            "capes_saved": capes_saved,
            "bdta_usp_saved": bdta_saved,
            "total_theses_saved": total,
            "rate_limited": rate_limited,
        }
