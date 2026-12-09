"""RePEc / EconPapers source plugin for Economics working papers, FEA TDs, ANPEC, IPEA, and JEL codes."""

from __future__ import annotations

import re
from urllib.parse import unquote, urljoin

from academic_core.http import ApiRateLimitError
from academic_core.text import (
    clean_abstract,
    clean_text,
    extract_jel_codes,
    merge_semicolon_values,
    normalize_title,
    title_similarity,
)
from lxml import etree
from lxml import html as lxml_html

from ..models import SourceResult
from .base import BaseSource, SourceContext
from .registry import register_source

_REPEC_ELIGIBLE_CATEGORIES = frozenset({"working-paper", "repository-paper", "conference-paper", "white-paper", "other"})
_JEL_LINE_RE = re.compile(r"JEL[-\s]*(?:codes?|classification)?\s*[:\-–]\s*([^\n<]+)", flags=re.IGNORECASE)
_KW_LINE_RE = re.compile(r"(?:Keywords|Palavras-chave)\s*[:\-–]\s*([^\n<]+)", flags=re.IGNORECASE)
_ABS_LINE_RE = re.compile(r"Abstract\s*[:\-–]\s*([^\n]+)", flags=re.IGNORECASE)


def _unwrap_econpapers_redirect(url: str) -> str:
    if "redir.pf?u=" in url.lower():
        raw_target = url.split("u=", 1)[1].split("&", 1)[0]
        decoded = unquote(raw_target).strip()
        if decoded.startswith(("http://", "https://")):
            return decoded
    return url


@register_source
class RepecSource(BaseSource):
    name = "repec"
    description = "RePEc / EconPapers (working papers, ANPEC/FEA TDs -> JEL codes, abstract, keywords & PDF)"
    tier = "repository"
    phase = "extended"
    priority = 32

    def can_handle(self, ctx: SourceContext) -> bool:
        if len(normalize_title(ctx.target.title)) < 15:
            return False
        cat = (ctx.target.publication_category or "").strip().lower()
        venue = (ctx.target.venue or "").lower()
        return (not cat) or (cat in _REPEC_ELIGIBLE_CATEGORIES) or ("repec" in venue) or ("anpec" in venue)

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        title = clean_text(ctx.target.title)[:160]
        if not title:
            return res

        search_url = "https://econpapers.repec.org/scripts/search.pf"
        resp = ctx.session.get(
            search_url,
            params={"ft": title, "ort": "1"},
            timeout=min(ctx.http_cfg.timeout_seconds, 12),
        )
        if resp.status_code == 429:
            raise ApiRateLimitError(self.name, search_url)
        if resp.status_code != 200 or not resp.content:
            return res

        try:
            tree = lxml_html.fromstring(resp.content.decode("utf-8", errors="replace"))
        except (etree.ParserError, ValueError):
            return res

        matched_url: str | None = None
        for anchor in tree.xpath("//a[@href]"):
            href = clean_text(anchor.get("href"))
            cand_title = clean_text(anchor.text_content())
            if not href or not ("/paper/" in href or "/article/" in href):
                continue
            if title_similarity(ctx.target.title, cand_title) >= 0.90:
                matched_url = urljoin("https://econpapers.repec.org/", href)
                break

        if not matched_url:
            return res

        res.landing_urls.append(matched_url)
        detail_resp = ctx.session.get(matched_url, timeout=min(ctx.http_cfg.timeout_seconds, 12))
        if detail_resp.status_code == 429:
            raise ApiRateLimitError(self.name, matched_url)
        if detail_resp.status_code != 200 or not detail_resp.content:
            return res

        detail_html = detail_resp.content.decode("utf-8", errors="replace")
        try:
            dtree = lxml_html.fromstring(detail_html)
        except (etree.ParserError, ValueError):
            return res

        for pdf_cand in dtree.xpath("//meta[translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='citation_pdf_url']/@content"):
            if cleaned := clean_text(pdf_cand):
                res.pdf_urls.append(_unwrap_econpapers_redirect(urljoin(matched_url, cleaned)))

        for anchor in dtree.xpath("//a[@href]"):
            href = clean_text(anchor.get("href"))
            if not href:
                continue
            full_href = _unwrap_econpapers_redirect(urljoin(matched_url, href))
            if full_href.lower().endswith(".pdf") or "redir.pf" in href.lower():
                res.pdf_urls.append(full_href)

        body_text = "\n".join(line.strip() for line in dtree.text_content().splitlines() if line.strip())
        if m_abs := _ABS_LINE_RE.search(body_text):
            res.meta.abstract = clean_abstract(m_abs.group(1))
        if m_kw := _KW_LINE_RE.search(body_text):
            res.meta.keywords = merge_semicolon_values(res.meta.keywords, re.split(r"[;,]", m_kw.group(1)))
        if jel := extract_jel_codes(body_text):
            res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)
        elif m_jel := _JEL_LINE_RE.search(body_text):
            jel_tokens = re.findall(r"\b[A-Z]\d{2}\b", m_jel.group(1).upper())
            res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel_tokens)

        res.pdf_urls = list(dict.fromkeys(res.pdf_urls))
        return res
