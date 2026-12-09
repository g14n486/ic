"""USP BDPI institutional repository source (DOI/title -> DSpace bitstream PDFs)."""

from __future__ import annotations

from urllib.parse import urljoin

from academic_core.text import normalize_title, title_similarity
from lxml import etree
from lxml import html as lxml_html

from ..models import SourceResult
from .base import BaseSource, SourceContext
from .registry import register_source


@register_source
class UspBdpiSource(BaseSource):
    name = "usp_bdpi"
    description = "Repositório da Produção USP / BDPI (DOI/title -> DSpace bitstream PDFs)"
    tier = "repository"
    phase = "extended"
    priority = 25

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        norm_title = normalize_title(ctx.target.title)
        query = c_doi or (norm_title[:120] if len(norm_title) >= 20 else None)
        if not query:
            return res

        r = ctx.session.get(
            "https://repositorio.usp.br/result.php",
            params={"search[]": query},
            timeout=(min(ctx.http_cfg.connect_timeout_seconds, 5.0), min(ctx.http_cfg.read_timeout_seconds, 12.0)),
        )
        if r.status_code != 200 or not r.content:
            return res

        try:
            tree = lxml_html.fromstring(r.content.decode("utf-8", errors="replace"))
        except (etree.ParserError, ValueError):
            return res

        pdfs: list[str] = []
        landings: list[str] = []
        for anchor in tree.xpath("//a[@href]"):
            href = (anchor.get("href") or "").strip()
            if not href:
                continue
            full = urljoin("https://repositorio.usp.br/", href)
            low = full.lower()
            parent = anchor.getparent()
            context_txt = " ".join((parent.text_content() if parent is not None else anchor.text_content()).split())
            link_txt = " ".join(anchor.text_content().split())
            title_ok = c_doi is not None or (
                title_similarity(ctx.target.title, link_txt) >= 0.90
                or title_similarity(ctx.target.title, context_txt) >= 0.90
            )
            if not title_ok:
                continue
            if "directbitstream" in low or "/bitstream/" in low or low.endswith(".pdf"):
                pdfs.append(full)
            elif "/item/" in low and len(landings) < 3:
                landings.append(full)

        res.pdf_urls = list(dict.fromkeys(pdfs))
        res.landing_urls = list(dict.fromkeys(landings))
        return res
