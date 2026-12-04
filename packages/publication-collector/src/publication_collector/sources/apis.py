"""Open scholarly REST API source plugins (OpenAlex, Unpaywall, Crossref, Semantic Scholar, OpenAIRE, CORE)."""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

from academic_core.http import ApiRateLimitError
from academic_core.text import (
    clean_abstract,
    normalize_name,
    normalize_title,
    reconstruct_abstract,
    title_similarity,
)

from ..models import SourceResult
from .base import BaseSource, SourceContext, safe_json
from .registry import register_source

logger = logging.getLogger(__name__)


def _dedup(urls: list[str]) -> list[str]:
    return list(dict.fromkeys(u for u in urls if u))


def _is_pdf_like(url: str) -> bool:
    low = url.lower()
    return low.endswith(".pdf") or "/pdf" in low or "bitstream" in low


@register_source
class OpenAlexSource(BaseSource):
    name = "openalex"
    description = "OpenAlex Works API (DOI/ID -> OA PDFs, abstract, OA status, biblio)"
    tier = "free_api"
    phase = "primary"
    priority = 10

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        t = ctx.target
        if t.external_id and "openalex.org/" in t.external_id:
            api_url = f"https://api.openalex.org/works/{t.external_id.rstrip('/').split('/')[-1]}"
        elif ctx.cleaned_doi:
            api_url = f"https://api.openalex.org/works/https://doi.org/{quote(ctx.cleaned_doi, safe='/:')}"
        else:
            return res

        r = ctx.session.get(api_url, params={"mailto": ctx.http_cfg.mailto}, timeout=min(ctx.http_cfg.timeout_seconds, 18))
        if r.status_code == 429:
            raise ApiRateLimitError(self.name, api_url)
        if r.status_code != 200:
            return res

        data = safe_json(r)
        res.meta.openalex_id = data.get("id")
        res.meta.abstract = reconstruct_abstract(data.get("abstract_inverted_index"))
        res.meta.language = data.get("language")
        oa = data.get("open_access") or {}
        res.meta.is_oa = oa.get("is_oa")
        res.meta.oa_status = oa.get("oa_status")
        res.meta.oa_url = oa.get("oa_url")
        res.meta.biblio = data.get("biblio") or {}

        ids = data.get("ids") or {}
        if ids.get("pmcid") and (m := re.search(r"(PMC\d+)", str(ids["pmcid"]), flags=re.IGNORECASE)):
            res.meta.pmcid = m.group(1).upper()

        pdfs: list[str] = []
        landings: list[str] = []
        locs = [loc for loc in (data.get("best_oa_location"), data.get("primary_location"), *(data.get("locations") or ())) if isinstance(loc, dict)]
        for loc in locs:
            if loc.get("pdf_url"):
                pdfs.append(loc["pdf_url"])
            if l_url := loc.get("landing_page_url"):
                landings.append(l_url)
                if not res.meta.arxiv_id and (m := re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", l_url, flags=re.I)):
                    res.meta.arxiv_id = m.group(1)

        if oa_url := res.meta.oa_url:
            (pdfs if oa_url.lower().endswith(".pdf") else landings).append(oa_url)
        if res.meta.arxiv_id:
            pdfs.append(f"https://arxiv.org/pdf/{res.meta.arxiv_id}.pdf")

        res.pdf_urls, res.landing_urls = _dedup(pdfs), _dedup(landings)
        return res


@register_source
class UnpaywallSource(BaseSource):
    name = "unpaywall"
    description = "Unpaywall Open API (DOI -> legal OA PDF URLs)"
    tier = "free_api"
    phase = "primary"
    priority = 15
    requires_doi = True

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        if not c_doi:
            return res
        unpaywall_url = f"https://api.unpaywall.org/v2/{quote(c_doi, safe='/')}"
        r = ctx.session.get(
            unpaywall_url,
            params={"email": ctx.http_cfg.mailto},
            timeout=12,
        )
        if r.status_code == 429:
            raise ApiRateLimitError(self.name, unpaywall_url)
        if r.status_code != 200:
            return res

        data = safe_json(r)
        res.meta.is_oa = data.get("is_oa")
        res.meta.oa_status = data.get("oa_status")
        locs = [loc for loc in (data.get("best_oa_location"), *(data.get("oa_locations") or ())) if isinstance(loc, dict)]
        res.pdf_urls = _dedup([loc["url_for_pdf"] for loc in locs if loc.get("url_for_pdf")])
        res.landing_urls = _dedup([loc["url_for_landing_page"] for loc in locs if loc.get("url_for_landing_page")])
        return res


@register_source
class CrossrefSource(BaseSource):
    name = "crossref"
    description = "Crossref REST API (DOI -> TDM PDF/XML links & JATS abstract)"
    tier = "free_api"
    phase = "extended"
    priority = 20
    requires_doi = True

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        if not c_doi:
            return res
        crossref_url = f"https://api.crossref.org/works/{quote(c_doi, safe='')}"
        r = ctx.session.get(
            crossref_url,
            params={"mailto": ctx.http_cfg.mailto},
            timeout=12,
        )
        if r.status_code == 429:
            raise ApiRateLimitError(self.name, crossref_url)
        if r.status_code != 200:
            return res

        msg = safe_json(r).get("message") or {}
        pdfs, xmls, landings = [], [], []
        for link in msg.get("link") or ():
            if not isinstance(link, dict):
                continue
            url = (link.get("URL") or "").strip()
            ct = (link.get("content-type") or "").lower()
            if not url.startswith("http"):
                continue
            if "pdf" in ct or url.lower().endswith(".pdf"):
                pdfs.append(url)
            elif "xml" in ct or "plain" in ct:
                xmls.append(url)
            elif "html" in ct or ct == "unspecified":
                landings.append(url)

        res.pdf_urls, res.xml_urls, res.landing_urls = _dedup(pdfs), _dedup(xmls), _dedup(landings)
        res.meta.abstract = clean_abstract(msg.get("abstract"))
        return res


def _s2_title_candidate_matches(target: Any, paper: dict[str, Any]) -> bool:
    """Guard title-only Semantic Scholar matches with strict similarity, year, and author surname checks."""
    if title_similarity(target.title, paper.get("title")) < 0.92:
        return False
    target_year = target.year_int
    cand_year = paper.get("year")
    if target_year is not None and isinstance(cand_year, int) and abs(target_year - cand_year) > 1:
        return False
    if target.authors and (cand_authors := paper.get("authors") or []):
        target_surnames = {
            parts[-1]
            for raw in target.authors.split(";")
            if (parts := normalize_name(raw).split())
        }
        cand_surnames = {
            parts[-1]
            for a in cand_authors
            if isinstance(a, dict) and (parts := normalize_name(str(a.get("name") or "")).split())
        }
        if target_surnames and cand_surnames and not (target_surnames & cand_surnames):
            return False
    return True


@register_source
class SemanticScholarSource(BaseSource):
    name = "semantic_scholar"
    description = "Semantic Scholar Graph API (DOI/title -> openAccessPdf, ArXiv, abstract & TLDR)"
    tier = "free_api"
    phase = "extended"
    priority = 35

    def __init__(self) -> None:
        self._rate_limited_until = 0.0

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        if time.time() < self._rate_limited_until:
            return res

        fields = "title,year,authors,abstract,tldr,openAccessPdf,externalIds,url"
        headers = {"x-api-key": str(ctx.source_cfg["api_key"])} if ctx.source_cfg.get("api_key") else {}
        pdfs, landings = [], []

        def _extract(paper: dict[str, Any]) -> None:
            oa_pdf = paper.get("openAccessPdf")
            if isinstance(oa_pdf, dict) and oa_pdf.get("url"):
                pdfs.append(oa_pdf["url"])
            ext = paper.get("externalIds") or {}
            if ext.get("ArXiv"):
                aid = str(ext["ArXiv"]).strip()
                pdfs.append(f"https://arxiv.org/pdf/{aid}.pdf")
                landings.append(f"https://arxiv.org/abs/{aid}")
            cand_abs = clean_abstract(paper.get("abstract"))
            if not cand_abs and isinstance(paper.get("tldr"), dict):
                cand_abs = clean_abstract(paper["tldr"].get("text"))
            if cand_abs and not res.meta.abstract:
                res.meta.abstract = cand_abs

        if c_doi := ctx.cleaned_doi:
            s2_doi_url = f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(c_doi, safe='')}"
            r = ctx.session.get(
                s2_doi_url,
                params={"fields": fields},
                headers=headers,
                timeout=12,
            )
            if r.status_code == 429:
                self._rate_limited_until = time.time() + 60.0
                raise ApiRateLimitError(self.name, s2_doi_url)
            if r.status_code == 200:
                _extract(safe_json(r))

        if not pdfs and len(normalize_title(ctx.target.title)) >= 20 and time.time() >= self._rate_limited_until:
            s2_search_url = "https://api.semanticscholar.org/graph/v1/paper/search"
            r = ctx.session.get(
                s2_search_url,
                params={"query": ctx.target.title[:180], "limit": 3, "fields": fields},
                headers=headers,
                timeout=12,
            )
            if r.status_code == 429:
                self._rate_limited_until = time.time() + 60.0
                raise ApiRateLimitError(self.name, s2_search_url)
            if r.status_code == 200:
                for item in safe_json(r).get("data") or ():
                    if _s2_title_candidate_matches(ctx.target, item):
                        _extract(item)
                        break

        res.pdf_urls, res.landing_urls = _dedup(pdfs), _dedup(landings)
        return res


@register_source
class OpenAireSource(BaseSource):
    name = "openaire"
    description = "OpenAIRE Graph API (DOI -> green-OA institutional repository PDFs & abstract)"
    tier = "free_api"
    phase = "extended"
    priority = 40
    requires_doi = True

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        if not c_doi:
            return res
        openaire_url = "https://api.openaire.eu/search/publications"
        r = ctx.session.get(openaire_url, params={"doi": c_doi, "format": "json"}, timeout=12)
        if r.status_code == 429:
            raise ApiRateLimitError(self.name, openaire_url)
        if r.status_code != 200:
            return res

        urls: list[str] = []
        descriptions: list[str] = []
        stack: list[Any] = [safe_json(r)]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if "webresource" in node:
                    wr = node["webresource"]
                    for it in (wr if isinstance(wr, list) else [wr]):
                        if isinstance(it, dict):
                            u = it.get("url")
                            u = u.get("$") if isinstance(u, dict) else u
                            if isinstance(u, str) and u.startswith("http"):
                                urls.append(u.strip())
                if "description" in node:
                    desc = node["description"]
                    for it in (desc if isinstance(desc, list) else [desc]):
                        val = it.get("$") if isinstance(it, dict) else it
                        if isinstance(val, str) and len(val.strip()) >= 30:
                            descriptions.append(val.strip())
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                stack.extend(v for v in node if isinstance(v, (dict, list)))

        res.pdf_urls = _dedup([u for u in urls if _is_pdf_like(u)])
        pdf_set = set(res.pdf_urls)
        res.landing_urls = _dedup([u for u in urls if u not in pdf_set and "doi.org/" not in u.lower()])
        if descriptions:
            res.meta.abstract = clean_abstract(max(descriptions, key=len))
        return res


@register_source
class CoreApiSource(BaseSource):
    name = "core"
    description = "CORE Open API v3 (DOI -> OA repository PDFs & abstract)"
    tier = "free_api"
    phase = "extended"
    priority = 45
    requires_doi = True

    def __init__(self) -> None:
        self._rate_limited_until = 0.0

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        if not c_doi or time.time() < self._rate_limited_until:
            return res

        headers = {"Authorization": f"Bearer {ctx.source_cfg['api_key']}"} if ctx.source_cfg.get("api_key") else {}
        core_url = "https://api.core.ac.uk/v3/search/works"
        r = ctx.session.get(core_url, params={"q": f'doi:"{c_doi}"', "limit": 3}, headers=headers, timeout=12)
        if r.status_code == 429:
            self._rate_limited_until = time.time() + 90.0
            raise ApiRateLimitError(self.name, core_url)
        if r.status_code != 200:
            return res

        pdfs, landings = [], []
        for item in safe_json(r).get("results") or ():
            if not isinstance(item, dict):
                continue
            dl_url = (item.get("downloadUrl") or "").strip()
            if dl_url.startswith("http"):
                pdfs.append(dl_url)
            for u in item.get("sourceFulltextUrls") or ():
                if isinstance(u, str) and u.startswith("http"):
                    (pdfs if _is_pdf_like(u) else landings).append(u.strip())
            if not res.meta.abstract:
                res.meta.abstract = clean_abstract(item.get("abstract"))

        res.pdf_urls, res.landing_urls = _dedup(pdfs), _dedup(landings)
        return res
