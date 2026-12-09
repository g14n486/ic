"""Stage 1 USP BDPI collector with circuit-breaker fail-fast and `not_collected` tracking."""

from __future__ import annotations

import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urljoin

from academic_core.collection_tracking import CollectionRunTracker, TaskOutcome
from academic_core.http import (
    ApiRateLimitError,
    CachedHttpClient,
    HostCircuitOpenError,
    QuotaExhaustedError,
)
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import clean_text, extract_years, names_match_compatible
from lxml import etree
from lxml import html as lxml_html

from ..config import FacultyConfig
from ..models import PublicationStub
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)

_DEFAULT_BDPI_URL = "https://repositorio.usp.br/result.php"
_XP_CONTAINERS = etree.XPath(
    "//div[contains(@class, 'result') or contains(@class, 'item') or contains(@class, 'artifact-description')]"
    " | //tr[.//a[contains(@href, '/item/') or contains(@href, 'handle/')]]"
)
_XP_ALL_ITEM_LINKS = etree.XPath("//a[contains(@href, '/item/') or contains(@href, 'handle/')]")
_XP_CHILD_ITEM_LINKS = etree.XPath(".//a[contains(@href, '/item/') or contains(@href, 'handle/')]")
_AUTHORS_RE = re.compile(r"(?:Autor(?:es)?|Author(?:s)?)\s*:\s*([^.\n]+)", flags=re.IGNORECASE)
_SPLIT_SEMI_RE = re.compile(r"[;|]")


def _parse_bdpi_results(html_text: str, base_url: str, faculty_name: str) -> list[dict[str, str | int | None]]:
    """Parse BDPI search result items matching `faculty_name`."""
    if not html_text or not html_text.strip():
        return []
    try:
        tree = lxml_html.fromstring(html_text)
    except (etree.ParserError, ValueError):
        return []

    records: list[dict[str, str | int | None]] = []
    seen_urls: set[str] = set()
    containers = _XP_CONTAINERS(tree)
    if not containers:
        containers = _XP_ALL_ITEM_LINKS(tree)

    for node in containers:
        if node.tag == "a":
            anchor = node
            parent = node.getparent()
            block_text = clean_text(parent.text_content() if parent is not None else node.text_content())
        else:
            anchors = _XP_CHILD_ITEM_LINKS(node)
            if not anchors:
                continue
            anchor = anchors[0]
            block_text = clean_text(node.text_content())

        href = clean_text(anchor.get("href"))
        title = clean_text(anchor.text_content())
        if not href or len(title) < 5:
            continue
        item_url = urljoin(base_url, href)
        if item_url in seen_urls:
            continue
        seen_urls.add(item_url)

        authors_raw = ""
        if m := _AUTHORS_RE.search(block_text):
            authors_raw = clean_text(m.group(1))
        authors = [clean_text(a) for a in _SPLIT_SEMI_RE.split(authors_raw) if clean_text(a)]
        if authors and not any(names_match_compatible(faculty_name, a) for a in authors):
            continue

        years = [y for y in extract_years(block_text) if 1930 <= y <= 2035]
        pub_year = years[-1] if years else None
        records.append(
            {
                "title": title,
                "url": item_url,
                "year": pub_year,
                "authors": "; ".join(authors) if authors else faculty_name,
            }
        )
    return records


class UspBdpiFacultyCollector:
    """Discovers faculty publications in USP's institutional repository (BDPI)."""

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
        bdpi_cfg = cfg.sources.get("usp_bdpi", {})
        self.search_url = str(bdpi_cfg.get("search_url", _DEFAULT_BDPI_URL))

    def collect(
        self,
        max_authors: int | None = None,
        *,
        recollect_all: bool = False,
    ) -> dict[str, object]:
        faculty_list = self.repo.list_faculty_targets(include_student_representatives=False)
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        already_done = (
            self.tracker.already_collected_entities(
                source_system_code="usp_bdpi",
                task_type_code="bdpi_works",
                ttl_hours=self.cfg.http.cache_ttl_hours,
            )
            if (self.tracker and not recollect_all)
            else set()
        )
        pending = [f for f in faculty_list if int(f["id"]) not in already_done]

        saved = 0
        rate_limited = False
        circuit_open = False
        trip_exc: Exception | None = None
        processed_ids: set[int] = set()
        outcomes: list[TaskOutcome] = []
        all_stubs: list[PublicationStub] = []

        def _fetch_parse(fac: dict[str, Any]) -> tuple[dict[str, Any], list[PublicationStub], str | None]:
            resp = self.client.get(
                self.search_url,
                params={"search[]": f'"{fac["full_name"]}" FEA'},
                service="usp_bdpi",
                raise_on_quota=True,
                raise_on_circuit_open=True,
            )
            if resp and resp.status_code == 429:
                raise ApiRateLimitError("usp_bdpi", self.search_url)
            if not resp or resp.status_code != 200:
                return fac, [], ("connect_timeout" if resp is None else "http_error")

            fid = int(fac["id"])
            batch: list[PublicationStub] = []
            for item in _parse_bdpi_results(resp.text, self.search_url, fac["full_name"]):
                pub_year = item["year"] if isinstance(item["year"], int) else None
                authors_str = str(item["authors"] or fac["full_name"])
                score = compute_publication_consistency_score(
                    has_doi=False,
                    has_institutional_handle=True,
                    faculty_consistency_score=fac.get("consistency_score"),
                    authoritative_source=True,
                    missing_date=(pub_year is None),
                )
                batch.append(
                    PublicationStub(
                        faculty_id=fid,
                        title=str(item["title"]),
                        publication_year=pub_year,
                        publication_date=str(pub_year) if pub_year else None,
                        work_type="article",
                        venue="Repositório da Produção USP (BDPI)",
                        url=str(item["url"]),
                        authors=[a.strip() for a in authors_str.split(";") if a.strip()],
                        discovery_source="usp_bdpi",
                        is_faculty_work=True,
                        consistency_score=score,
                    )
                )
            return fac, batch, None

        if pending:
            with ThreadPoolExecutor(max_workers=4) as pool:
                future_map: dict[Future[tuple[dict[str, Any], list[PublicationStub], str | None]], dict[str, Any]] = {
                    pool.submit(_fetch_parse, fac): fac for fac in pending
                }
                for fut in as_completed(future_map):
                    try:
                        fac, batch, err_reason = fut.result()
                    except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
                        trip_exc = exc
                        if isinstance(exc, HostCircuitOpenError):
                            circuit_open = True
                        else:
                            rate_limited = True
                        for other in future_map:
                            other.cancel()
                        break
                    fid = int(fac["id"])
                    processed_ids.add(fid)
                    if err_reason is not None:
                        outcomes.append(
                            TaskOutcome(
                                source_system_code="usp_bdpi",
                                task_type_code="bdpi_works",
                                status="not_collected",
                                entity_id=fid,
                                reason_code=err_reason,
                                label=str(fac["full_name"]),
                            )
                        )
                    else:
                        all_stubs.extend(batch)
                        outcomes.append(
                            TaskOutcome(
                                source_system_code="usp_bdpi",
                                task_type_code="bdpi_works",
                                status="collected" if batch else "no_data",
                                entity_id=fid,
                            )
                        )

        if all_stubs:
            with self.repo.transaction() as conn:
                self.repo.upsert_publications_batch(all_stubs, conn=conn)
            saved = len(all_stubs)
        if self.tracker and outcomes:
            self.tracker.record_tasks_batch(outcomes)

        if trip_exc is not None:
            logger.warning("[USP BDPI] %s — stopping BDPI discovery stage immediately.", trip_exc)
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in pending
                    if int(f["id"]) not in processed_ids
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="usp_bdpi",
                    task_type_code="bdpi_works",
                    targets=remaining,
                    reason_code=getattr(trip_exc, "reason_code", "host_circuit_open"),
                    detail=str(trip_exc),
                )

        logger.info(
            "[USP BDPI] %d works collected across %d faculty (rate_limited=%s, circuit_open=%s)",
            saved,
            len(pending),
            rate_limited,
            circuit_open,
        )
        return {
            "authors_checked": len(pending),
            "publications_collected": saved,
            "rate_limited": rate_limited,
            "circuit_open": circuit_open,
        }
