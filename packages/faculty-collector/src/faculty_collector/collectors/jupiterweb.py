"""Collector for USP JúpiterWeb undergraduate disciplines, historical versions, and turmas."""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

from academic_core.collection_tracking import CollectionRunTracker
from academic_core.http import (
    CachedHttpClient,
    CachedResponse,
    HostCircuitOpenError,
    QuotaExhaustedError,
)
from lxml import etree, html

from ..config import FacultyConfig
from ..repository import FacultyRepository
from .usp_academic import (
    is_valid_discipline_page,
    parse_usp_discipline_page,
    parse_usp_turma_page,
    persist_usp_discipline_teachers,
    persist_usp_turma_offerings,
)

logger = logging.getLogger(__name__)


def _empty_stats() -> dict[str, int]:
    return {
        "disciplines_found": 0,
        "disciplines_processed": 0,
        "versions_saved": 0,
        "extinct_codes_found": 0,
        "teacher_links": 0,
        "turma_assignments_saved": 0,
    }


class JupiterWebCollector:
    """Extracts department disciplines, historical versions, extra codes, and turmas from JúpiterWeb."""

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
        jup = cfg.sources.get("jupiterweb", {})
        self.base_url = str(jup.get("base_url", "https://uspdigital.usp.br/jupiterweb")).rstrip("/") + "/"
        self.lista_url = str(jup.get("disciplina_lista_url", f"{self.base_url}jupDisciplinaLista"))
        self.detail_url = str(jup.get("disciplina_detail_url", f"{self.base_url}obterDisciplina"))
        self.turma_url = str(jup.get("turma_url", f"{self.base_url}obterTurma"))
        self.max_disciplinas = int(jup.get("max_disciplinas_detail", 180))
        self.collect_all_versions = bool(jup.get("collect_all_versions", True))
        self.max_versions = int(jup.get("max_versions_per_discipline", 15))
        self.collect_turmas = bool(jup.get("collect_turmas", True))
        self.extra_codes = [str(c).strip().upper() for c in jup.get("extra_codes", []) if str(c).strip()]

    def _fetch_one(self, url: str, params: dict[str, str] | None = None) -> CachedResponse | None:
        return self.client.get(
            url,
            params=params,
            service="jupiterweb",
            raise_on_quota=True,
            raise_on_circuit_open=True,
        )

    def _save_discipline_html(self, sgldis: str, verdis: str, disc_url: str, html_text: str) -> tuple[bool, int]:
        if not is_valid_discipline_page(html_text):
            return False, 0
        try:
            record, teachers = parse_usp_discipline_page(html_text, sgldis, verdis, disc_url, level="graduacao")
        except (etree.ParserError, ValueError) as exc:
            logger.warning("[JúpiterWeb] Failed to parse %s (v%s) at %s: %s", sgldis, verdis, disc_url, exc)
            return False, 0
        links_saved = persist_usp_discipline_teachers(
            self.repo,
            self.cfg.search,
            record=record,
            teachers=teachers,
            source_name="jupiterweb",
            record_type="Docente Responsável Disciplina",
            role_prefix="Responsável por",
        )
        return True, links_saved

    def _configured_extra_codes(self, active_codes: set[str]) -> list[str]:
        return sorted(code for code in set(self.extra_codes) if code not in active_codes)

    def _collect_extra_code_versions(self, code: str) -> tuple[bool, int, int]:
        code_ok = False
        versions_saved = 0
        teacher_links = 0
        for ver_num in range(1, self.max_versions + 1):
            ver = str(ver_num)
            ver_url = f"{self.detail_url}?sgldis={code}&verdis={ver}"
            resp = self._fetch_one(ver_url)
            if not resp or resp.status_code != 200:
                break
            ok, links = self._save_discipline_html(code, ver, ver_url, resp.text)
            if not ok:
                break
            code_ok = True
            versions_saved += 1
            teacher_links += links
        return code_ok, versions_saved, teacher_links

    def collect(self) -> dict[str, int]:
        s = self.cfg.search
        try:
            resp = self._fetch_one(
                self.lista_url,
                params={"codcg": str(s.unidade_codigo_usp), "pfxdisval": s.departamento_prefixo_jupiter, "tipo": "D"},
            )
        except (QuotaExhaustedError, HostCircuitOpenError) as exc:
            if self.tracker:
                self.tracker.record_task(
                    source_system_code="jupiterweb",
                    task_type_code="jupiterweb_catalog",
                    status="not_collected",
                    target_key=f"jupiterweb:{s.departamento_prefixo_jupiter}",
                    reason_code=getattr(exc, "reason_code", "endpoint_unavailable"),
                    detail=str(exc),
                )
            return _empty_stats()

        if not resp or resp.status_code != 200 or not resp.text.strip():
            logger.warning("[JúpiterWeb] Failed to list disciplines for %s", s.departamento_prefixo_jupiter)
            if self.tracker:
                self.tracker.record_task(
                    source_system_code="jupiterweb",
                    task_type_code="jupiterweb_catalog",
                    status="not_collected",
                    target_key=f"jupiterweb:{s.departamento_prefixo_jupiter}",
                    reason_code="endpoint_unavailable",
                    detail=f"HTTP {resp.status_code if resp else 'ERR'}",
                )
            return _empty_stats()

        try:
            tree = html.fromstring(resp.text)
        except (etree.ParserError, ValueError) as exc:
            logger.warning("[JúpiterWeb] Failed to parse discipline listing HTML (%s): %s", self.lista_url, exc)
            return _empty_stats()

        hrefs = list(dict.fromkeys(tree.xpath("//a[contains(@href, 'obterDisciplina')]/@href")))
        logger.info("[JúpiterWeb] Found %d disciplines with prefix %s", len(hrefs), s.departamento_prefixo_jupiter)

        targets = hrefs[: self.max_disciplinas]
        fetch_specs: list[tuple[str, str, str]] = []
        active_codes: set[str] = set()
        code_order: list[str] = []

        for rel_href in targets:
            sgldis = (m.group(1) if (m := re.search(r"sgldis=([A-Z0-9]+)", rel_href)) else rel_href).upper()
            verdis = m.group(1) if (m := re.search(r"verdis=(\d+)", rel_href)) else ""
            active_codes.add(sgldis)
            code_order.append(sgldis)
            if self.collect_all_versions and verdis.isdigit() and int(verdis) > 1:
                ver_list = [str(v) for v in range(1, min(int(verdis), self.max_versions) + 1)]
            else:
                ver_list = [verdis]
            for ver in ver_list:
                ver_url = (
                    f"{self.detail_url}?sgldis={sgldis}&verdis={ver}"
                    if ver and ver != verdis
                    else urljoin(self.base_url, rel_href)
                )
                fetch_specs.append((sgldis, ver, ver_url))

        def _fetch_detail(spec: tuple[str, str, str]) -> tuple[str, str, str, CachedResponse | None]:
            sgldis, ver, url = spec
            return sgldis, ver, url, self._fetch_one(url)

        def _fetch_turma(code: str) -> tuple[str, CachedResponse | None]:
            return code, self._fetch_one(self.turma_url, params={"sgldis": code})

        processed = 0
        versions_saved = 0
        teacher_links = 0
        turma_saved = 0
        processed_codes: set[str] = set()

        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                detail_results = list(pool.map(_fetch_detail, fetch_specs))
                turma_results = list(pool.map(_fetch_turma, code_order)) if self.collect_turmas else []
        except (QuotaExhaustedError, HostCircuitOpenError) as exc:
            if self.tracker:
                self.tracker.record_task(
                    source_system_code="jupiterweb",
                    task_type_code="jupiterweb_catalog",
                    status="not_collected",
                    target_key=f"jupiterweb:{s.departamento_prefixo_jupiter}",
                    reason_code=getattr(exc, "reason_code", "host_circuit_open"),
                    detail=str(exc),
                )
            return _empty_stats()

        with self.repo.transaction():
            for sgldis, ver, ver_url, detail_resp in detail_results:
                if not detail_resp or detail_resp.status_code != 200:
                    continue
                ok, links = self._save_discipline_html(sgldis, ver, ver_url, detail_resp.text)
                if ok:
                    processed_codes.add(sgldis)
                    versions_saved += 1
                    teacher_links += links
            processed = len(processed_codes)

            for code, t_resp in turma_results:
                if not t_resp or t_resp.status_code != 200 or not t_resp.text.strip():
                    continue
                offerings = parse_usp_turma_page(t_resp.text)
                if offerings:
                    turma_saved += persist_usp_turma_offerings(
                        self.repo,
                        self.cfg.search,
                        code=code,
                        offerings=offerings,
                        source_name="jupiterweb:turmas",
                        source_url=f"{self.turma_url}?sgldis={code}",
                        record_type="Docente Ministrante Turma",
                    )

        extra_codes = self._configured_extra_codes(active_codes)
        try:
            for code in extra_codes:
                code_ok, vers, links = self._collect_extra_code_versions(code)
                if code_ok:
                    processed += 1
                    versions_saved += vers
                    teacher_links += links
        except (QuotaExhaustedError, HostCircuitOpenError) as exc:
            logger.warning("[JúpiterWeb] Extra codes halted early: %s", exc)

        if self.tracker:
            self.tracker.record_task(
                source_system_code="jupiterweb",
                task_type_code="jupiterweb_catalog",
                status="collected" if processed > 0 else "no_data",
                target_key=f"jupiterweb:{s.departamento_prefixo_jupiter}",
            )

        logger.info(
            "[JúpiterWeb] %d disciplines processed (%d versions, %d extra codes, %d teacher links, %d turmas)",
            processed,
            versions_saved,
            len(extra_codes),
            teacher_links,
            turma_saved,
        )
        return {
            "disciplines_found": len(hrefs),
            "disciplines_processed": processed,
            "versions_saved": versions_saved,
            "extinct_codes_found": len(extra_codes),
            "teacher_links": teacher_links,
            "turma_assignments_saved": turma_saved,
        }
