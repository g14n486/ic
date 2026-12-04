"""Stage 1 mentor-student thesis collector (`teses.usp.br`, CAPES Open Data, `bdta.abcd.usp.br`)."""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin

from academic_core.http import ApiRateLimitError, CachedHttpClient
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
_CAPES_CKAN_SEARCH = "https://dadosabertos.capes.gov.br/api/3/action/package_search"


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
    if any(tok in combined for tok in ("fea", "economia administracao", "ipe", "economia", "administracao", "contabilidade", "controladoria", "atuaria")):
        return True
    return False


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
    rows = tree.xpath("//div[contains(@class, 'dadosLinha')] | //tr[.//a[contains(@href, 'disponiveis/') or contains(@href, 'tde_busca')]]")
    for row in rows:
        links = row.xpath(".//a[contains(@href, 'disponiveis/') or contains(@href, 'tde_busca') or contains(@href, 'teses.usp.br')]")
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
    blocks = tree.xpath("//div[contains(@class, 'result') or contains(@class, 'item')] | //tr[.//a[contains(@href, '/item/') or contains(@href, 'handle/')]]")
    for block in blocks:
        anchors = block.xpath(".//a[contains(@href, '/item/') or contains(@href, 'handle/')]")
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
        if m := re.search(r"(?:Autor(?:a)?)\s*:\s*([^|.\n]+)", text, flags=re.IGNORECASE):
            author = clean_text(m.group(1))
        program = ""
        if m := re.search(r"(?:Curso|Departamento)\s*:\s*([^|.\n]+)", text, flags=re.IGNORECASE):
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

    def __init__(self, cfg: FacultyConfig, client: CachedHttpClient, repo: FacultyRepository) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
        m_cfg = cfg.sources.get("mentorships", {})
        self.teses_url = str(m_cfg.get("teses_url", _TESES_USP_SEARCH))
        self.bdta_url = str(m_cfg.get("bdta_url", _BDTA_USP_SEARCH))
        self.capes_ckan_url = str(m_cfg.get("capes_ckan_url", _CAPES_CKAN_SEARCH))
        self.enable_teses_usp = bool(m_cfg.get("enable_teses_usp", True))
        self.enable_capes = bool(m_cfg.get("enable_capes", True))
        self.enable_bdta_usp = bool(m_cfg.get("enable_bdta_usp", True))
        self.capes_min_year = int(m_cfg.get("capes_min_year", 1987))
        self.degree_levels = [normalize_degree_level(lvl) for lvl in (m_cfg.get("degree_levels") or []) if str(lvl).strip()]

    def _degree_allowed(self, degree_level: str) -> bool:
        return not self.degree_levels or degree_level in self.degree_levels

    def _save_mentorship_thesis(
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
    ) -> bool:
        if not title or not student_name or not self._degree_allowed(degree_level):
            return False

        pub_score = compute_publication_consistency_score(
            has_doi=False,
            has_institutional_handle=("usp.br" in (url or "").lower()),
            faculty_consistency_score=mentor_row.get("consistency_score"),
            authoritative_source=True,
            missing_date=(defense_year is None),
        )
        pub_id = self.repo.upsert_publication(
            PublicationStub(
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
        )
        if pub_id is None:
            return False

        mentorship_score = compute_mentorship_consistency_score(
            mentor_exact_match=mentor_exact,
            institutional_unit_verified=unit_verified,
            degree_level_known=bool(degree_level),
            defense_year_known=(defense_year is not None),
            mentor_faculty_score=mentor_row.get("consistency_score"),
        )
        self.repo.upsert_mentorship_link(
            MentorshipLink(
                publication_id=pub_id,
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
        )
        return True

    def _collect_teses_usp(self, faculty_rows: list[dict[str, Any]]) -> int:
        saved = 0
        for fac in faculty_rows:
            resp = self.client.get(
                self.teses_url,
                params={"option": "com_jumi", "fileid": "17", "Itemid": "159", "orientador": fac["full_name"]},
            )
            if resp and resp.status_code == 429:
                raise ApiRateLimitError("teses_usp", self.teses_url)
            if not resp or resp.status_code != 200:
                continue

            for item in _parse_teses_usp_list(resp.text, self.teses_url):
                unit_ok = _is_fea_usp_unit(item.get("unit"), item.get("program"), "USP")
                if item.get("unit") and not unit_ok:
                    continue
                dept = infer_student_department(item.get("program"), None, item.get("unit") or fac.get("departamento"))
                degree_level = normalize_degree_level(item.get("degree"))
                if self._save_mentorship_thesis(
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
                    saved += 1
        return saved

    def _collect_bdta_usp(self, faculty_rows: list[dict[str, Any]]) -> int:
        if not self._degree_allowed("graduacao_tcc"):
            return 0
        saved = 0
        for fac in faculty_rows:
            resp = self.client.get(
                self.bdta_url,
                params={"search[]": f'"{fac["full_name"]}" FEA'},
            )
            if resp and resp.status_code == 429:
                raise ApiRateLimitError("bdta_usp", self.bdta_url)
            if not resp or resp.status_code != 200:
                continue

            for item in _parse_bdta_list(resp.text, self.bdta_url):
                dept = infer_student_department(item.get("program"), None, fac.get("departamento"))
                if self._save_mentorship_thesis(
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
                    saved += 1
        return saved

    def process_capes_csv_text(self, csv_text: str, faculty_rows: list[dict[str, Any]]) -> int:
        """Parse a CAPES catalog CSV payload and persist FEA-USP mentorship theses."""
        if not csv_text or not csv_text.strip():
            return 0
        sample = csv_text[:4096]
        delim = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.DictReader(io.StringIO(csv_text), delimiter=delim)
        saved = 0
        for raw in reader:
            row = {str(k).strip().upper(): v for k, v in raw.items() if k}
            ies = clean_text(row.get("NM_ENTIDADE_ENSINO") or row.get("SG_ENTIDADE_ENSINO"))
            program = clean_text(row.get("NM_PROGRAMA") or row.get("NM_AREA_CONCENTRACAO"))
            if not _is_fea_usp_unit(program, row.get("NM_AREA_CONHECIMENTO"), ies):
                continue

            mentor_name = clean_text(row.get("NM_ORIENTADOR"))
            mentor_row, exact = _match_faculty_by_name(mentor_name, faculty_rows, self.repo)
            if mentor_row is None:
                continue

            student_name = clean_text(row.get("NM_DISCENTE"))
            title = clean_text(row.get("NM_PRODUCAO"))
            degree_level = normalize_degree_level(row.get("NM_GRAU_ACADEMICO"))
            year_raw = clean_text(row.get("AN_BASE"))
            defense_year = int(year_raw) if year_raw.isdigit() else None
            defense_date = clean_text(row.get("DT_TITULACAO")) or (str(defense_year) if defense_year else None)
            dept = infer_student_department(program, row.get("NM_AREA_CONCENTRACAO"), ies)
            if self._save_mentorship_thesis(
                mentor_row=mentor_row,
                mentor_exact=exact,
                mentor_role="orientador",
                student_name=student_name,
                title=title,
                degree_level=degree_level,
                defense_year=defense_year,
                defense_date=defense_date,
                department=dept,
                program=program or None,
                abstract=clean_abstract(row.get("DS_RESUMO")),
                keywords=clean_text(row.get("DS_PALAVRA_CHAVE")) or None,
                url=clean_text(row.get("DS_URL_TEXTO_COMPLETO")) or None,
                discovery_source="capes",
                unit_verified=True,
            ):
                saved += 1
        return saved

    def _collect_capes_cached_csvs(self, faculty_rows: list[dict[str, Any]]) -> int:
        """Scan locally cached CAPES CSVs (and discover via CKAN when enabled/missing)."""
        capes_dir = self.cfg.paths.publications_cache_dir / "capes"
        saved = 0
        local_csvs = sorted(capes_dir.glob("capes_*.csv")) if capes_dir.exists() else []
        for csv_path in local_csvs:
            m = re.search(r"capes_(\d{4})\.csv$", csv_path.name)
            if m and int(m.group(1)) < self.capes_min_year:
                continue
            saved += self.process_capes_csv_text(csv_path.read_text(encoding="utf-8", errors="replace"), faculty_rows)

        if local_csvs:
            return saved

        resp = self.client.get(
            self.capes_ckan_url,
            params={"q": "catalogo-de-teses-e-dissertacoes", "rows": "20"},
        )
        if resp and resp.status_code == 429:
            raise ApiRateLimitError("capes", self.capes_ckan_url)
        if not resp or resp.status_code != 200:
            return saved

        try:
            payload = json.loads(resp.text)
        except json.JSONDecodeError:
            return saved

        capes_dir.mkdir(parents=True, exist_ok=True)
        for pkg in (payload.get("result") or {}).get("results") or []:
            for res in pkg.get("resources") or []:
                res_url = clean_text(res.get("url"))
                res_name = clean_text(res.get("name"))
                if not res_url or not res_url.lower().endswith(".csv"):
                    continue
                m = re.search(r"((?:19|20)\d{2})", res_url + " " + res_name)
                if not m or int(m.group(1)) < self.capes_min_year:
                    continue
                year = int(m.group(1))
                csv_resp = self.client.get(res_url)
                if csv_resp and csv_resp.status_code == 429:
                    raise ApiRateLimitError("capes", res_url)
                if csv_resp and csv_resp.status_code == 200 and csv_resp.text:
                    (capes_dir / f"capes_{year}.csv").write_text(csv_resp.text, encoding="utf-8")
                    saved += self.process_capes_csv_text(csv_resp.text, faculty_rows)
        return saved

    def collect(self, max_mentors: int | None = None) -> dict[str, Any]:
        """Collect FEA-USP student theses & mentor relations across configured sources."""
        faculty_rows = self.repo.list_faculty()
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
        except ApiRateLimitError as exc:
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
