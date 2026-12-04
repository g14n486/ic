"""Stage 1 USP BDPI collector for older/Portuguese faculty works missed by OpenAlex."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from academic_core.http import ApiRateLimitError, CachedHttpClient
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import clean_text, extract_years, names_match_compatible
from lxml import etree
from lxml import html as lxml_html

from ..config import FacultyConfig
from ..models import PublicationStub
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)

_DEFAULT_BDPI_URL = "https://repositorio.usp.br/result.php"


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
    containers = tree.xpath(
        "//div[contains(@class, 'result') or contains(@class, 'item') or contains(@class, 'artifact-description')]"
        " | //tr[.//a[contains(@href, '/item/') or contains(@href, 'handle/')]]"
    )
    if not containers:
        containers = tree.xpath("//a[contains(@href, '/item/') or contains(@href, 'handle/')]")

    for node in containers:
        if node.tag == "a":
            anchor = node
            parent = node.getparent()
            block_text = clean_text(parent.text_content() if parent is not None else node.text_content())
        else:
            anchors = node.xpath(".//a[contains(@href, '/item/') or contains(@href, 'handle/')]")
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

        # Require author or FEA/USP context when parsing search snippets to reduce false positives
        authors_raw = ""
        if m := re.search(r"(?:Autor(?:es)?|Author(?:s)?)\s*:\s*([^.\n]+)", block_text, flags=re.IGNORECASE):
            authors_raw = clean_text(m.group(1))
        authors = [clean_text(a) for a in re.split(r"[;|]", authors_raw) if clean_text(a)]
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

    def __init__(self, cfg: FacultyConfig, client: CachedHttpClient, repo: FacultyRepository) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
        bdpi_cfg = cfg.sources.get("usp_bdpi", {})
        self.search_url = str(bdpi_cfg.get("search_url", _DEFAULT_BDPI_URL))

    def collect(self, max_authors: int | None = None) -> dict[str, object]:
        faculty_list = self.repo.list_faculty()
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        saved = 0
        rate_limited = False
        try:
            for fac in faculty_list:
                resp = self.client.get(
                    self.search_url,
                    params={"search[]": f'"{fac["full_name"]}" FEA'},
                )
                if resp and resp.status_code == 429:
                    raise ApiRateLimitError("usp_bdpi", self.search_url)
                if not resp or resp.status_code != 200:
                    continue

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
                    self.repo.upsert_publication(
                        PublicationStub(
                            faculty_id=fac["id"],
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
                    saved += 1
        except ApiRateLimitError as exc:
            rate_limited = True
            logger.warning("[USP BDPI] %s — stopping BDPI discovery stage cleanly.", exc)

        logger.info(
            "[USP BDPI] %d works collected across %d faculty (rate_limited=%s)",
            saved,
            len(faculty_list),
            rate_limited,
        )
        return {
            "authors_checked": len(faculty_list),
            "publications_collected": saved,
            "rate_limited": rate_limited,
        }
