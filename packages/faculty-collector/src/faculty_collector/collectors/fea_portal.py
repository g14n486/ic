"""Collector for the official FEA-USP portal listings, heads history, and profiles."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any
from urllib.parse import urljoin, urlparse

from academic_core.collection_tracking import CollectionRunTracker
from academic_core.http import (
    CachedHttpClient,
    CachedResponse,
    HostCircuitOpenError,
    QuotaExhaustedError,
)
from academic_core.text import clean_text, extract_years, strip_academic_titles
from lxml import etree, html

from ..config import FacultyConfig
from ..models import FacultyUpsert, HistoricalEntry
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)

_FEA_FOUNDING_YEAR = 1946
_XP_PERSON_CARDS = etree.XPath("//div[contains(@class, 'fea-person-card')]")
_XP_PERSON_NAME = etree.XPath(".//div[contains(@class, 'fea-person-name')]//a | .//div[contains(@class, 'fea-person-name')]")
_XP_PERSON_HREF = etree.XPath(".//div[contains(@class, 'fea-person-name')]//a/@href")
_XP_CARD_P = etree.XPath(".//p")
_XP_CARD_IMG = etree.XPath(".//img/@src")
_XP_CARD_MAILTO = etree.XPath(".//a[starts-with(@href, 'mailto:')]/@href")
_XP_CARD_LATTES = etree.XPath(".//a[contains(@href, 'lattes.cnpq.br') or contains(@href, 'buscatextual.cnpq.br')]/@href")
_XP_CARD_LINKS = etree.XPath(".//a[@href]")
_XP_HEAD_CARDS = etree.XPath("//article[contains(@class, 'fea-head-card')]")
_XP_HEAD_DEPT = etree.XPath(".//*[contains(@class, 'fea-head-card__department')]")
_XP_HEAD_NAME = etree.XPath(".//*[contains(@class, 'fea-head-card__name')]//a | .//*[contains(@class, 'fea-head-card__name')]")
_XP_HEAD_HREF = etree.XPath(".//*[contains(@class, 'fea-head-card__name')]//a/@href")
_XP_HEAD_MANDATE = etree.XPath(".//*[contains(@class, 'fea-head-card__mandate')]")
_XP_HEAD_VICE = etree.XPath(".//*[contains(@class, 'fea-head-card__vice')]")
_XP_BIO_PARAGRAPHS = etree.XPath("//section[contains(@class, 'fea-faculty-bio')]//p")
_XP_PROFILE_LINKS = etree.XPath("//article[contains(@class, 'fea-faculty')]//a[@href]")
_VICE_PREFIX_RE = re.compile(r"^Vice-chefia:\s*", flags=re.IGNORECASE)


def _parse_html(text: str, *, context_url: str = "") -> html.HtmlElement | None:
    if not text or not text.strip():
        return None
    try:
        return html.fromstring(text)
    except (etree.ParserError, ValueError) as exc:
        logger.warning("[FEA Portal] Failed to parse HTML%s: %s", f" ({context_url})" if context_url else "", exc)
        return None


def _classify_external_link(url: str) -> str:
    low = url.lower()
    if "lattes.cnpq.br" in low or "buscatextual.cnpq.br" in low:
        return "lattes"
    if "orcid.org" in low:
        return "orcid"
    if "scholar.google" in low:
        return "google_scholar"
    if "repec" in low:
        return "repec"
    if "linkedin.com" in low:
        return "linkedin"
    return "external"


_FEA_DEPARTMENT_SLUGS = {
    "economia": "Economia",
    "administracao": "Administração",
    "contabilidade-e-atuaria": "Contabilidade e Atuária",
    "contabilidade": "Contabilidade e Atuária",
}


def _infer_department_from_profile_url(profile_url: str | None) -> str | None:
    if not profile_url:
        return None
    parts = [p for p in urlparse(profile_url).path.lower().split("/") if p]
    return _FEA_DEPARTMENT_SLUGS.get(parts[0]) if parts else None


_STUDENT_REP_RE = re.compile(
    r"\b(?:representa[çc][ãa]o\s+discente|representante\s+discente|discente|p[óo]s-graduando|graduando)\b",
    flags=re.IGNORECASE,
)


def _is_student_representative_card(card_text: str, categoria: str) -> bool:
    """Return True when a FEA directory/Conselho card represents a student member rather than faculty."""
    if not card_text and "discente" not in (categoria or "").lower():
        return False
    return bool(_STUDENT_REP_RE.search(f"{categoria} {card_text}"))


class FeaPortalCollector:
    """Scrapes FEA-USP faculty directory, individual profiles, and historical department heads."""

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
        self.portal_cfg = cfg.sources.get("fea_portal", {})
        self.base_url = str(self.portal_cfg.get("base_url", "https://fea.usp.br")).rstrip("/")

    def _skip_flags(self) -> dict[str, bool]:
        s = self.cfg.search
        return {
            "professores_seniors": not s.incluir_seniores or s.departamento_slug != "economia",
            "chefes_historicos": not s.incluir_chefes_historicos,
            "conselho": not s.incluir_conselho,
            "coordenadores": not s.incluir_coordenadores,
            "fea_emeritos": not s.incluir_emeritos,
        }

    def _build_directory_endpoints(self) -> list[dict[str, Any]]:
        s = self.cfg.search
        skip_flags = self._skip_flags()
        endpoints: list[dict[str, Any]] = []
        for ep in self.portal_cfg.get("endpoints_departamento", []):
            key = ep["key"]
            if key == "chefes_historicos" or skip_flags.get(key):
                continue
            path = ep["path"].format(departamento_slug=s.departamento_slug)
            endpoints.append({"key": key, "url": urljoin(self.base_url, path), "categoria": ep["categoria"], "scoped": True})

        for ep in self.portal_cfg.get("endpoints_unidade", []):
            key = ep["key"]
            if key == "chefes_historicos" or skip_flags.get(key):
                continue
            endpoints.append({"key": key, "url": urljoin(self.base_url, ep["path"]), "categoria": ep["categoria"], "scoped": False})

        if s.incluir_todos_fea_fallback or s.departamento_slug.lower() == "fea":
            endpoints.append({
                "key": "fea_corpo_docente_geral",
                "url": urljoin(self.base_url, "/fea/pessoas/corpo-docente"),
                "categoria": "Docente FEA",
                "scoped": False,
            })
        return endpoints

    def _build_leadership_endpoints(self) -> list[dict[str, Any]]:
        s = self.cfg.search
        if not s.incluir_chefes_historicos:
            return []
        endpoints: list[dict[str, Any]] = []
        for ep in self.portal_cfg.get("endpoints_departamento", []):
            if ep["key"] == "chefes_historicos":
                path = ep["path"].format(departamento_slug=s.departamento_slug)
                endpoints.append({"key": ep["key"], "url": urljoin(self.base_url, path)})
        return endpoints

    @staticmethod
    def _extract_max_page(tree: html.HtmlElement) -> int:
        hrefs = tree.xpath("//nav[contains(@class, 'pager')]//a/@href | //ul[contains(@class, 'pager')]//a/@href")
        pages = [int(m.group(1)) for h in hrefs if (m := re.search(r"[?&]page=(\d+)", h))]
        return max(pages, default=0)

    def _collect_paginated_endpoint(
        self,
        ep_key: str,
        base_ep_url: str,
        parse_page_fn: Callable[[html.HtmlElement, str], int],
    ) -> int:
        resp = self.client.get(base_ep_url)
        tree = _parse_html(resp.text, context_url=base_ep_url) if resp and resp.status_code == 200 else None
        if tree is None:
            logger.warning("Endpoint unavailable: %s (status=%s)", base_ep_url, resp.status_code if resp else "ERR")
            return 0

        max_page = self._extract_max_page(tree)
        total = 0
        for page in range(max_page + 1):
            if page == 0:
                page_url, page_tree = base_ep_url, tree
            else:
                page_url = f"{base_ep_url}?page={page}"
                page_resp = self.client.get(page_url)
                page_tree = (
                    _parse_html(page_resp.text, context_url=page_url)
                    if page_resp and page_resp.status_code == 200
                    else None
                )
                if page_tree is None:
                    continue
            total += parse_page_fn(page_tree, page_url)

        logger.info("[FEA Portal] %s: %d records (%d pages)", ep_key, total, max_page + 1)
        return total

    def _parse_person_cards(
        self,
        tree: html.HtmlElement,
        categoria: str,
        scoped: bool,
    ) -> int:
        count = 0
        for card in _XP_PERSON_CARDS(tree):
            name_nodes = _XP_PERSON_NAME(card)
            if not name_nodes:
                continue
            name = clean_text(name_nodes[0].text_content())
            if not name or not self.cfg.search.matches_name(name):
                continue

            fields: dict[str, str] = {}
            for p_el in _XP_CARD_P(card):
                txt = clean_text(p_el.text_content())
                if ":" in txt:
                    label, val = txt.split(":", 1)
                    fields[label.strip().lower()] = clean_text(val)

            prof_href = _XP_PERSON_HREF(card)
            profile_url = urljoin(self.base_url, prof_href[0]) if prof_href else None
            dept = fields.get("departamento") or _infer_department_from_profile_url(profile_url)
            if not scoped and not self.cfg.search.matches_department(dept):
                continue
            if not dept and scoped:
                dept = self.cfg.search.departamento_nome
            photo_src = _XP_CARD_IMG(card)
            foto_url = urljoin(self.base_url, photo_src[0]) if photo_src else None
            email_href = _XP_CARD_MAILTO(card)
            email = email_href[0].removeprefix("mailto:").strip() if email_href else None
            lattes_href = _XP_CARD_LATTES(card)
            lattes_url = clean_text(lattes_href[0]) if lattes_href else None
            card_text = clean_text(card.text_content())
            is_student_rep = _is_student_representative_card(card_text, categoria)
            effective_categoria = "Representante Discente (Conselho)" if is_student_rep else categoria

            fid = self.repo.upsert_faculty(
                FacultyUpsert(
                    full_name=name,
                    unidade=self.cfg.search.unidade_sigla,
                    departamento=dept,
                    titulacao=fields.get("titulação"),
                    categoria_principal=effective_categoria,
                    email=email,
                    telefone=fields.get("telefone"),
                    foto_url=foto_url,
                    profile_url=profile_url,
                    lattes_url=lattes_url,
                    is_student_representative=is_student_rep,
                )
            )

            for anchor in _XP_CARD_LINKS(card):
                href = clean_text(anchor.get("href"))
                if not href or href.startswith(("mailto:", "#")):
                    continue
                full_href = urljoin(self.base_url, href)
                if full_href in (profile_url, lattes_url):
                    continue
                link_type = _classify_external_link(full_href)
                self.repo.add_link(fid, link_type, full_href)

            count += 1
        return count

    def _record_department_head(
        self,
        name: str,
        *,
        department: str,
        role_category: str,
        role_title: str,
        head_url: str,
        source_name: str,
        mandate_text: str,
        start_year: int | None,
        end_year: int | None,
    ) -> int:
        if not name or not self.cfg.search.matches_name(name):
            return 0
        fid = self.repo.upsert_faculty(
            FacultyUpsert(
                full_name=name,
                unidade=self.cfg.search.unidade_sigla,
                departamento=department,
                categoria_principal=role_category,
                seen_year=start_year,
            )
        )
        self.repo.add_historical_record(
            HistoricalEntry(
                faculty_id=fid,
                source_name=source_name,
                source_url=head_url,
                record_type=role_title,
                role_or_title=role_title,
                period_label=mandate_text,
                start_year=start_year,
                end_year=end_year,
            )
        )
        return 1

    def _parse_head_cards(self, tree: html.HtmlElement, source_url: str, ep_key: str) -> int:
        count = 0
        source_name = f"fea_portal:{ep_key}"
        for card in _XP_HEAD_CARDS(tree):
            dept_el = _XP_HEAD_DEPT(card)
            dept = clean_text(dept_el[0].text_content()) if dept_el else self.cfg.search.departamento_nome
            name_el = _XP_HEAD_NAME(card)
            if not name_el:
                continue

            raw_name = clean_text(name_el[0].text_content())
            href = _XP_HEAD_HREF(card)
            head_url = urljoin(self.base_url, href[0]) if href else source_url
            mandate_el = _XP_HEAD_MANDATE(card)
            mandate_txt = clean_text(mandate_el[0].text_content()).replace("Mandato", "").strip() if mandate_el else ""
            years = extract_years(mandate_txt)
            start_yr, end_yr = (min(years), max(years)) if years else (None, None)

            count += self._record_department_head(
                raw_name,
                department=dept,
                role_category="Chefe Histórico",
                role_title="Chefe de Departamento",
                head_url=head_url,
                source_name=source_name,
                mandate_text=mandate_txt,
                start_year=start_yr,
                end_year=end_yr,
            )

            vice_el = _XP_HEAD_VICE(card)
            if vice_el:
                vice_name = _VICE_PREFIX_RE.sub("", clean_text(vice_el[0].text_content())).strip()
                if len(strip_academic_titles(vice_name)) > 3:
                    count += self._record_department_head(
                        vice_name,
                        department=dept,
                        role_category="Vice-Chefe Histórico",
                        role_title="Vice-Chefe de Departamento",
                        head_url=head_url,
                        source_name=source_name,
                        mandate_text=mandate_txt,
                        start_year=start_yr,
                        end_year=end_yr,
                    )
        return count

    def collect_faculty_directory(self) -> dict[str, int]:
        """Collect current faculty listings (`persons` + `affiliations` + links)."""
        stats: dict[str, int] = {}
        for ep in self._build_directory_endpoints():
            ep_key = str(ep["key"])
            cat = str(ep["categoria"])
            scoped = bool(ep["scoped"])

            def _parse_dir(tree: html.HtmlElement, _page_url: str, c: str = cat, s: bool = scoped) -> int:
                return self._parse_person_cards(tree, c, s)

            stats[ep_key] = self._collect_paginated_endpoint(ep_key, str(ep["url"]), _parse_dir)
        return stats

    def collect_leadership_history(self) -> dict[str, int]:
        """Collect dated historical mandates for department heads and vice-heads."""
        stats: dict[str, int] = {}
        for ep in self._build_leadership_endpoints():
            ep_key = str(ep["key"])

            def _parse_lead(tree: html.HtmlElement, page_url: str, k: str = ep_key) -> int:
                return self._parse_head_cards(tree, page_url, k)

            stats[ep_key] = self._collect_paginated_endpoint(ep_key, str(ep["url"]), _parse_lead)
        return stats

    def collect_individual_profiles(self, *, recollect_all: bool = False) -> int:
        enriched = 0
        current_year = date.today().year
        faculty_rows = self.repo.list_faculty_targets(include_student_representatives=True)
        already_done = (
            self.tracker.already_collected_entities(
                source_system_code="fea_portal",
                task_type_code="person_profile",
                ttl_hours=self.cfg.http.cache_ttl_hours,
            )
            if (self.tracker and not recollect_all)
            else set()
        )
        targets = [
            fac
            for fac in faculty_rows
            if (prof_url := fac.get("profile_url"))
            and "fea.usp.br/pessoas/" in prof_url
            and int(fac["id"]) not in already_done
        ]
        if not targets:
            return 0

        def _fetch_profile(fac: dict[str, Any]) -> tuple[dict[str, Any], CachedResponse | None]:
            resp = self.client.get(
                str(fac["profile_url"]),
                service="fea_portal",
                raise_on_quota=True,
                raise_on_circuit_open=True,
            )
            return fac, resp

        fetched: list[tuple[dict[str, Any], CachedResponse | None]] = []
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                fetched = list(pool.map(_fetch_profile, targets))
        except (QuotaExhaustedError, HostCircuitOpenError) as exc:
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in targets
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="fea_portal",
                    task_type_code="person_profile",
                    targets=remaining,
                    reason_code=getattr(exc, "reason_code", "host_circuit_open"),
                    detail=str(exc),
                )
            return 0

        with self.repo.transaction():
            for fac, resp in fetched:
                prof_url = str(fac["profile_url"])
                tree = _parse_html(resp.text, context_url=prof_url) if resp and resp.status_code == 200 else None
                if tree is None:
                    if self.tracker:
                        self.tracker.record_task(
                            source_system_code="fea_portal",
                            task_type_code="person_profile",
                            status="not_collected",
                            entity_id=int(fac["id"]),
                            reason_code="endpoint_unavailable",
                            label=str(fac["full_name"]),
                        )
                    continue

                bio_parts = [clean_text(p.text_content()) for p in _XP_BIO_PARAGRAPHS(tree)]
                bio = "\n".join(p for p in bio_parts if p and p.lower() != "apresentação")

                orcid_url: str | None = None
                lattes_url: str | None = fac.get("lattes_url")
                for anchor in _XP_PROFILE_LINKS(tree):
                    href = clean_text(anchor.get("href"))
                    if not href or href.startswith("mailto:"):
                        continue
                    full_href = urljoin(self.base_url, href)
                    link_type = _classify_external_link(full_href)
                    if link_type == "lattes":
                        lattes_url = full_href
                    elif link_type == "orcid":
                        orcid_url = full_href
                    self.repo.add_link(fac["id"], link_type, full_href)

                years = [y for y in extract_years(bio) if _FEA_FOUNDING_YEAR <= y <= current_year]
                self.repo.upsert_faculty(
                    FacultyUpsert(
                        full_name=fac["full_name"],
                        bio=bio or None,
                        lattes_url=lattes_url,
                        orcid_url=orcid_url,
                        seen_year=min(years) if years else None,
                    )
                )
                if self.tracker:
                    self.tracker.record_task(
                        source_system_code="fea_portal",
                        task_type_code="person_profile",
                        status="collected",
                        entity_id=int(fac["id"]),
                    )
                enriched += 1

        logger.info("[FEA Portal] %d individual profiles enriched", enriched)
        return enriched
