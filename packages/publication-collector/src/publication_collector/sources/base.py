"""Base source interface, request context, and publisher URL heuristics."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

from academic_core.text import clean_doi

from ..config import PubHttpSettings
from ..models import PublicationTarget, SourceResult


@dataclass(slots=True)
class SourceContext:
    """Input context passed to every source plugin when resolving a publication."""

    session: requests.Session
    http_cfg: PubHttpSettings
    target: PublicationTarget
    cache_dir: Path | None = None
    source_cfg: dict[str, Any] = field(default_factory=dict)

    @property
    def cleaned_doi(self) -> str | None:
        return self.target.cleaned_doi


class BaseSource(ABC):
    """Abstract base class for publication discovery sources."""

    name: str = ""
    description: str = ""
    tier: str = "free_api"  # free_api | repository | institutional | paid_api | scraper
    phase: str = "extended"  # primary | extended | fallback
    priority: int = 50
    requires_doi: bool = False
    default_enabled: bool = True

    def is_enabled(self, source_cfg: dict[str, Any]) -> bool:
        return bool(source_cfg["enabled"]) if "enabled" in source_cfg else self.default_enabled

    def can_handle(self, ctx: SourceContext) -> bool:
        return bool(ctx.cleaned_doi) if self.requires_doi else True

    @abstractmethod
    def fetch(self, ctx: SourceContext) -> SourceResult:
        """Query the source and return candidate URLs plus any discovered metadata."""


def safe_json(resp: requests.Response) -> dict[str, Any]:
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


_DOI_PDF_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("10.1007/", "https://link.springer.com/content/pdf/{doi}.pdf"),
    ("10.1111/", "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}"),
    ("10.1002/", "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}"),
    ("10.1080/", "https://www.tandfonline.com/doi/pdf/{doi}"),
    ("10.1177/", "https://journals.sagepub.com/doi/pdf/{doi}"),
    ("10.1108/", "https://www.emerald.com/insight/content/doi/{doi}/full/pdf"),
    ("10.3389/", "https://www.frontiersin.org/articles/{doi}/pdf"),
)


def derive_publisher_candidates(
    doi: str | None,
    landing_urls: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Derive known direct PDF and landing URLs from a DOI and publisher landing URLs."""
    pdfs: list[str] = []
    landings: list[str] = []

    if c_doi := clean_doi(doi):
        low = c_doi.lower()
        if m := re.search(r"arxiv\.([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", low):
            pdfs.append(f"https://arxiv.org/pdf/{m.group(1)}.pdf")
            landings.append(f"https://arxiv.org/abs/{m.group(1)}")
        if m := re.search(r"ssrn\.(\d+)", low):
            sid = m.group(1)
            pdfs.append(f"https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID{sid}_code.pdf?abstractid={sid}&mirid=1")
            landings.append(f"https://papers.ssrn.com/sol3/papers.cfm?abstract_id={sid}")

        for prefix, template in _DOI_PDF_TEMPLATES:
            if low.startswith(prefix):
                pdfs.append(template.format(doi=c_doi))
                break
        else:
            if low.startswith("10.1038/"):
                pdfs.append(f"https://www.nature.com/articles/{c_doi.split('/', 1)[1]}.pdf")
            elif low.startswith("10.1371/"):
                pdfs.append(f"https://journals.plos.org/plosone/article/file?id={quote(c_doi, safe='')}&type=printable")
            elif low.startswith("10.1590/"):
                landings.append(f"https://doi.org/{c_doi}")

    for url in landing_urls or ():
        if not url or not url.startswith("http"):
            continue
        low = url.lower()
        parsed = urlparse(url)
        host = parsed.netloc.lower()

        if "arxiv.org/abs/" in low and (aid := parsed.path.split("/abs/", 1)[1].strip("/")):
            pdfs.append(f"https://arxiv.org/pdf/{aid}.pdf")
        if "/article/view/" in low:
            pdfs.append(url.replace("/article/view/", "/article/download/"))
        if "mdpi.com" in host and not low.endswith("/pdf"):
            pdfs.append(url.rstrip("/") + "/pdf")
        if "scielo.br" in host and "format=pdf" not in low and "/a/" in low:
            pdfs.append(f"{url}{'&' if '?' in url else '?'}format=pdf")
        if "ssrn.com" in host and (m := re.search(r"abstract_?id=(\d+)", low)):
            sid = m.group(1)
            pdfs.append(f"https://papers.ssrn.com/sol3/Delivery.cfm/SSRN_ID{sid}_code.pdf?abstractid={sid}&mirid=1")
        if m := re.search(r"(PMC\d+)", url, flags=re.IGNORECASE):
            pmcid = m.group(1).upper()
            pdfs.append(f"https://europepmc.org/articles/{pmcid}?pdf=render")
            pdfs.append(f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/")

    return list(dict.fromkeys(pdfs)), list(dict.fromkeys(landings))
