"""SciELO ArticleMeta source plugin for Brazilian & Latin American journals (bilingual abstracts, XML/PDF)."""

from __future__ import annotations

import re
from typing import Any

from academic_core.http import QuotaExhaustedError
from academic_core.text import (
    clean_abstract,
    clean_text,
    extract_jel_codes,
    merge_semicolon_values,
    normalize_issn,
)

from ..models import SourceResult
from .base import BaseSource, SourceContext, safe_json
from .registry import register_source

_SCIELO_PID_RE = re.compile(r"(S\d{4}-\d{3}[\dX]\d{13})", flags=re.IGNORECASE)


def _first_subfield(article: dict[str, Any], tag: str) -> str | None:
    entries = article.get(tag)
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if isinstance(entry, dict) and (val := clean_text(entry.get("_"))):
            return val
    return None


def _all_subfields(article: dict[str, Any], tag: str) -> list[str]:
    entries = article.get(tag)
    if not isinstance(entries, list):
        return []
    return [
        val
        for entry in entries
        if isinstance(entry, dict) and (val := clean_text(entry.get("_")))
    ]


def _extract_fulltext_urls(payload: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    pdfs: list[str] = []
    xmls: list[str] = []
    landings: list[str] = []
    ft = payload.get("fulltext_urls")
    if isinstance(ft, dict):
        pdf_node = ft.get("pdf")
        if isinstance(pdf_node, dict):
            pdfs.extend(clean_text(v) for v in pdf_node.values() if isinstance(v, str) and v.startswith("http"))
        elif isinstance(pdf_node, str) and pdf_node.startswith("http"):
            pdfs.append(pdf_node)

        xml_node = ft.get("xml")
        if isinstance(xml_node, dict):
            xmls.extend(clean_text(v) for v in xml_node.values() if isinstance(v, str) and v.startswith("http"))
        elif isinstance(xml_node, str) and xml_node.startswith("http"):
            xmls.append(xml_node)

        html_node = ft.get("html")
        if isinstance(html_node, dict):
            landings.extend(clean_text(v) for v in html_node.values() if isinstance(v, str) and v.startswith("http"))
        elif isinstance(html_node, str) and html_node.startswith("http"):
            landings.append(html_node)
    return list(dict.fromkeys(pdfs)), list(dict.fromkeys(xmls)), list(dict.fromkeys(landings))


@register_source
class ScieloSource(BaseSource):
    name = "scielo"
    description = "SciELO ArticleMeta API (10.1590/SciELO URLs -> JATS XML, PDF, bilingual abstracts & keywords)"
    tier = "repository"
    phase = "extended"
    priority = 22

    def can_handle(self, ctx: SourceContext) -> bool:
        doi = (ctx.cleaned_doi or "").lower()
        pub_url = (ctx.target.publication_url or "").lower()
        return doi.startswith("10.1590/") or "scielo." in pub_url

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        pub_url = ctx.target.publication_url or ""

        params: dict[str, str] = {"format": "json"}
        if m := _SCIELO_PID_RE.search(pub_url):
            params["code"] = m.group(1).upper()
        elif c_doi:
            params["code"] = c_doi
        else:
            return res

        api_url = "https://articlemeta.scielo.org/api/v1/article/"
        resp = ctx.session.get(api_url, params=params, timeout=min(ctx.http_cfg.timeout_seconds, 12))
        if resp.status_code == 429:
            raise QuotaExhaustedError(self.name, api_url, retry_after=resp.headers.get("Retry-After"))
        if resp.status_code != 200:
            return res

        payload = safe_json(resp)
        raw_article = payload.get("article")
        article: dict[str, Any] = raw_article if isinstance(raw_article, dict) else {}
        if not article and not payload.get("fulltext_urls"):
            return res

        abstracts = _all_subfields(article, "v83")
        if abstracts:
            res.meta.abstract = clean_abstract(max(abstracts, key=len))
        if kw_list := _all_subfields(article, "v85"):
            res.meta.keywords = merge_semicolon_values(res.meta.keywords, kw_list)
        if raw_issn := _first_subfield(article, "v35"):
            res.meta.issn = normalize_issn(raw_issn) or raw_issn
        if raw_pub := _first_subfield(article, "v480"):
            res.meta.publisher = raw_pub
        if jel := extract_jel_codes(" ".join(abstracts)):
            res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)

        pdfs, xmls, landings = _extract_fulltext_urls(payload)
        res.pdf_urls = pdfs
        res.xml_urls = xmls
        res.landing_urls = landings
        return res
