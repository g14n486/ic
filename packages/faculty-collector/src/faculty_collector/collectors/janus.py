"""Collector for USP Janus postgraduate disciplines, historical versions, and offerings."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from urllib.parse import urljoin

from academic_core.collection_tracking import CollectionRunTracker
from academic_core.http import CachedHttpClient, HostCircuitOpenError, QuotaExhaustedError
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


def _parse_janus_listing(html_text: str, prefixes: Sequence[str]) -> list[tuple[str, str, str]]:
    """Extract `(code, version, href)` tuples for postgraduate disciplines matching `prefixes`."""
    if not html_text or not html_text.strip():
        return []
    try:
        tree = html.fromstring(html_text)
    except (etree.ParserError, ValueError) as exc:
        logger.warning("[Janus] Failed to parse listing HTML: %s", exc)
        return []

    norm_prefixes = tuple(p.strip().upper() for p in prefixes if p.strip())
    seen_codes: set[str] = set()
    items: list[tuple[str, str, str]] = []
    for anchor in tree.xpath("//a[@href]"):
        href = (anchor.get("href") or "").strip()
        if "sgldis=" not in href:
            continue
        code_m = re.search(r"sgldis=([A-Z0-9]+)", href, flags=re.IGNORECASE)
        if not code_m:
            continue
        code = code_m.group(1).upper()
        if norm_prefixes and not code.startswith(norm_prefixes):
            continue
        if code in seen_codes:
            continue
        seen_codes.add(code)
        ver_m = re.search(r"verdis=(\d+)", href, flags=re.IGNORECASE)
        version = ver_m.group(1) if ver_m else "1"
        items.append((code, version, href))
    return items


class JanusCollector:
    """Extracts postgraduate disciplines, historical versions, and offerings from USP Janus."""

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
        jan = cfg.sources.get("janus", {})
        self.base_url = str(jan.get("base_url", "https://uspdigital.usp.br/janus")).rstrip("/") + "/"
        self.catalog_url = str(jan.get("catalog_url", f"{self.base_url}catalogoDisciplinas"))
        self.offerings_url = str(jan.get("offerings_url", f"{self.base_url}disciplinasOferecidas.jsf"))
        self.area_codes = [str(a).strip() for a in jan.get("area_codes", ["12131", "12133", "12134"]) if str(a).strip()]
        raw_prefixes = jan.get("prefixes")
        if isinstance(raw_prefixes, list) and raw_prefixes:
            self.prefixes = [str(p).strip().upper() for p in raw_prefixes if str(p).strip()]
        elif single := str(jan.get("prefix", "")).strip().upper():
            self.prefixes = [single]
        else:
            self.prefixes = ["EAE5", "EAE6", "ECO5"]
        self.max_disciplinas = int(jan.get("max_disciplinas", 120))
        self.collect_all_versions = bool(jan.get("collect_all_versions", True))
        self.max_versions = int(jan.get("max_versions_per_discipline", 10))
        self.collect_turmas = bool(jan.get("collect_turmas", True))

    def _save_version(self, code: str, ver: str, detail_url: str) -> tuple[bool, int]:
        resp = self.client.get(detail_url, service="janus", raise_on_quota=True, raise_on_circuit_open=True)
        if not resp or resp.status_code != 200 or not is_valid_discipline_page(resp.text):
            return False, 0

        try:
            record, teachers = parse_usp_discipline_page(resp.text, code, ver, detail_url, level="pos_graduacao")
        except (etree.ParserError, ValueError) as exc:
            logger.warning("[Janus] Failed to parse %s (v%s) at %s: %s", code, ver, detail_url, exc)
            return False, 0

        with self.repo.transaction():
            links_saved = persist_usp_discipline_teachers(
                self.repo,
                self.cfg.search,
                record=record,
                teachers=teachers,
                source_name="janus",
                record_type="Docente Responsável Pós-Graduação",
                role_prefix="Responsável Pós-Grad",
            )
        return True, links_saved

    def _collect_turmas(self, code: str) -> int:
        resp = self.client.get(
            self.offerings_url,
            params={"sgldis": code},
            service="janus",
            raise_on_quota=True,
            raise_on_circuit_open=True,
        )
        if not resp or resp.status_code != 200 or not resp.text.strip():
            return 0
        offerings = parse_usp_turma_page(resp.text)
        if not offerings:
            return 0
        with self.repo.transaction():
            return persist_usp_turma_offerings(
                self.repo,
                self.cfg.search,
                code=code,
                offerings=offerings,
                source_name="janus:turmas",
                source_url=f"{self.offerings_url}?sgldis={code}",
                record_type="Docente Ministrante Pós-Graduação",
            )

    def collect(self) -> dict[str, int]:
        discovered: list[tuple[str, str, str]] = []
        seen_codes: set[str] = set()
        failed_areas: list[str] = []

        # Warm up JSF session if hitting live Janus portal
        try:
            self.client.get(
                f"{self.base_url}catalogoDisciplinas",
                params={"cultura": "pt-BR"},
                service="janus",
                raise_on_quota=True,
                raise_on_circuit_open=True,
            )
            for area_code in self.area_codes:
                resp = self.client.get(
                    self.catalog_url,
                    params={"codare": area_code},
                    service="janus",
                    raise_on_quota=True,
                    raise_on_circuit_open=True,
                )
                expired = bool(resp and ("sessaoexpirada" in (resp.final_url or "").lower() or "sessaoexpirada" in (resp.text or "").lower()))
                if not resp or resp.status_code != 200 or not resp.text.strip() or expired:
                    logger.warning("[Janus] Failed to list postgraduate disciplines for area %s", area_code)
                    failed_areas.append(area_code)
                    if self.tracker:
                        self.tracker.record_task(
                            source_system_code="janus",
                            task_type_code="janus_catalog",
                            status="not_collected",
                            target_key=f"janus_area:{area_code}",
                            reason_code="endpoint_unavailable",
                            detail="Janus session expired or 404",
                        )
                    continue
                area_items = _parse_janus_listing(resp.text, self.prefixes)
                for code, ver, href in area_items:
                    if code not in seen_codes:
                        seen_codes.add(code)
                        discovered.append((code, ver, href))
                if self.tracker:
                    self.tracker.record_task(
                        source_system_code="janus",
                        task_type_code="janus_catalog",
                        status="collected" if area_items else "no_data",
                        target_key=f"janus_area:{area_code}",
                    )
        except (QuotaExhaustedError, HostCircuitOpenError) as exc:
            if self.tracker:
                remaining = [
                    (None, f"janus_area:{a}", a)
                    for a in self.area_codes
                    if a not in failed_areas
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="janus",
                    task_type_code="janus_catalog",
                    targets=remaining,
                    reason_code=getattr(exc, "reason_code", "host_circuit_open"),
                    detail=str(exc),
                )

        versions_saved = 0
        teacher_links = 0
        turma_saved = 0
        try:
            for code, latest_ver, rel_href in discovered[: self.max_disciplinas]:
                base_detail_url = urljoin(self.base_url, rel_href)
                if self.collect_all_versions and latest_ver.isdigit() and int(latest_ver) > 1:
                    versions = [str(v) for v in range(1, min(int(latest_ver), self.max_versions) + 1)]
                else:
                    versions = [latest_ver]

                for ver in versions:
                    ver_url = re.sub(r"verdis=\d+", f"verdis={ver}", base_detail_url) if ver != latest_ver else base_detail_url
                    ok, links = self._save_version(code, ver, ver_url)
                    if ok:
                        versions_saved += 1
                        teacher_links += links
                if self.collect_turmas:
                    turma_saved += self._collect_turmas(code)
        except (QuotaExhaustedError, HostCircuitOpenError) as exc:
            logger.warning("[Janus] Stopped detail collection early: %s", exc)

        logger.info(
            "[Janus] %d postgraduate disciplines found, %d versions saved, %d teacher links, %d turmas",
            len(discovered),
            versions_saved,
            teacher_links,
            turma_saved,
        )
        return {
            "disciplines_found": len(discovered),
            "versions_saved": versions_saved,
            "teacher_links": teacher_links,
            "turma_assignments_saved": turma_saved,
        }
