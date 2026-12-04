"""Collector for USP JúpiterWeb undergraduate disciplines, historical versions, and turmas."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from academic_core.http import CachedHttpClient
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
    """Extracts department disciplines, historical versions, configured extra codes, and turmas from JúpiterWeb."""

    def __init__(self, cfg: FacultyConfig, client: CachedHttpClient, repo: FacultyRepository) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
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

    def _save_discipline_version(self, sgldis: str, verdis: str, disc_url: str) -> tuple[bool, int]:
        detail_resp = self.client.get(disc_url)
        if not detail_resp or detail_resp.status_code != 200 or not is_valid_discipline_page(detail_resp.text):
            return False, 0

        try:
            record, teachers = parse_usp_discipline_page(
                detail_resp.text, sgldis, verdis, disc_url, level="graduacao"
            )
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

    def _collect_turmas(self, code: str) -> int:
        resp = self.client.get(self.turma_url, params={"sgldis": code})
        if not resp or resp.status_code != 200 or not resp.text.strip():
            return 0
        offerings = parse_usp_turma_page(resp.text)
        if not offerings:
            return 0
        return persist_usp_turma_offerings(
            self.repo,
            self.cfg.search,
            code=code,
            offerings=offerings,
            source_name="jupiterweb:turmas",
            source_url=f"{self.turma_url}?sgldis={code}",
            record_type="Docente Ministrante Turma",
        )

    def _configured_extra_codes(self, active_codes: set[str]) -> list[str]:
        return sorted(code for code in set(self.extra_codes) if code not in active_codes)

    def _collect_extra_code_versions(self, code: str) -> tuple[bool, int, int]:
        code_ok = False
        versions_saved = 0
        teacher_links = 0
        for ver_num in range(1, self.max_versions + 1):
            ver = str(ver_num)
            ver_url = f"{self.detail_url}?sgldis={code}&verdis={ver}"
            ok, links = self._save_discipline_version(code, ver, ver_url)
            if not ok:
                break
            code_ok = True
            versions_saved += 1
            teacher_links += links
        return code_ok, versions_saved, teacher_links

    def collect(self) -> dict[str, int]:
        s = self.cfg.search
        resp = self.client.get(
            self.lista_url,
            params={"codcg": str(s.unidade_codigo_usp), "pfxdisval": s.departamento_prefixo_jupiter, "tipo": "D"},
        )
        if not resp or resp.status_code != 200 or not resp.text.strip():
            logger.warning("[JúpiterWeb] Failed to list disciplines for %s", s.departamento_prefixo_jupiter)
            return _empty_stats()

        try:
            tree = html.fromstring(resp.text)
        except (etree.ParserError, ValueError) as exc:
            logger.warning("[JúpiterWeb] Failed to parse discipline listing HTML (%s): %s", self.lista_url, exc)
            return _empty_stats()

        hrefs = list(dict.fromkeys(tree.xpath("//a[contains(@href, 'obterDisciplina')]/@href")))
        logger.info("[JúpiterWeb] Found %d disciplines with prefix %s", len(hrefs), s.departamento_prefixo_jupiter)

        processed = 0
        versions_saved = 0
        teacher_links = 0
        turma_saved = 0
        active_codes: set[str] = set()

        for rel_href in hrefs[: self.max_disciplinas]:
            sgldis = (m.group(1) if (m := re.search(r"sgldis=([A-Z0-9]+)", rel_href)) else rel_href).upper()
            verdis = m.group(1) if (m := re.search(r"verdis=(\d+)", rel_href)) else ""
            active_codes.add(sgldis)

            if self.collect_all_versions and verdis.isdigit() and int(verdis) > 1:
                ver_list = [str(v) for v in range(1, min(int(verdis), self.max_versions) + 1)]
            else:
                ver_list = [verdis]

            code_ok = False
            for ver in ver_list:
                ver_url = (
                    f"{self.detail_url}?sgldis={sgldis}&verdis={ver}"
                    if ver and ver != verdis
                    else urljoin(self.base_url, rel_href)
                )
                ok, links = self._save_discipline_version(sgldis, ver, ver_url)
                if ok:
                    code_ok = True
                    versions_saved += 1
                    teacher_links += links
            if code_ok:
                processed += 1
            if self.collect_turmas:
                turma_saved += self._collect_turmas(sgldis)

        extra_codes = self._configured_extra_codes(active_codes)
        for code in extra_codes:
            code_ok, vers, links = self._collect_extra_code_versions(code)
            if code_ok:
                processed += 1
                versions_saved += vers
                teacher_links += links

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
