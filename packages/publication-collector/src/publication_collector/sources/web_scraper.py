"""Fallback web-scraping source plugin (publisher heuristics, landing pages, DOI negotiation, Playwright)."""

from __future__ import annotations

from ..models import SourceResult
from .base import BaseSource, SourceContext, derive_publisher_candidates
from .registry import register_source


@register_source
class WebScraperSource(BaseSource):
    """Signals and feeds Stage 2 fallback scraping when open APIs do not deliver full text."""

    name = "web_scraper"
    description = "Fallback scraper (publisher heuristics, landing pages, curl_cffi, DOI negotiation, Playwright)"
    tier = "scraper"
    phase = "fallback"
    priority = 90

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        extra_landings = [
            u for u in (ctx.source_cfg.get("_landing_urls") or ()) if isinstance(u, str) and u.startswith("http")
        ]
        heur_pdfs, heur_landings = derive_publisher_candidates(ctx.cleaned_doi, extra_landings)
        res.pdf_urls = list(dict.fromkeys(heur_pdfs))
        res.landing_urls = list(dict.fromkeys(extra_landings + heur_landings))
        return res
