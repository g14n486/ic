"""Open scholarly REST API source plugins (OpenAlex, Unpaywall, Crossref, Semantic Scholar, OpenAIRE, CORE)."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from academic_core.http import QuotaExhaustedError
from academic_core.text import (
    clean_abstract,
    clean_doi,
    clean_text,
    extract_jel_codes,
    extract_openalex_work_enrichment,
    merge_semicolon_values,
    normalize_issn,
    normalize_name,
    normalize_title,
    reconstruct_abstract,
    title_similarity,
)

from ..models import PublicationMetadata, SourceResult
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
        if t.prefetched_openalex_work is not None:
            data = t.prefetched_openalex_work
        else:
            if t.external_id and "openalex.org/" in t.external_id:
                api_url = f"https://api.openalex.org/works/{t.external_id.rstrip('/').split('/')[-1]}"
            elif ctx.cleaned_doi:
                api_url = f"https://api.openalex.org/works/https://doi.org/{quote(ctx.cleaned_doi, safe='/:')}"
            else:
                return res

            r = ctx.session.get(
                api_url,
                params={"mailto": ctx.http_cfg.mailto},
                timeout=(ctx.http_cfg.connect_timeout_seconds, min(ctx.http_cfg.read_timeout_seconds, 15.0)),
            )
            if r.status_code == 429:
                raise QuotaExhaustedError(self.name, api_url, retry_after=r.headers.get("Retry-After"))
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
        for key, val in extract_openalex_work_enrichment(data).items():
            if val is not None:
                setattr(res.meta, key, val)
        if jel := extract_jel_codes(res.meta.abstract):
            res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)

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
            raise QuotaExhaustedError(self.name, unpaywall_url, retry_after=r.headers.get("Retry-After"))
        if r.status_code != 200:
            return res

        data = safe_json(r)
        res.meta.is_oa = data.get("is_oa")
        res.meta.oa_status = data.get("oa_status")
        locs = [loc for loc in (data.get("best_oa_location"), *(data.get("oa_locations") or ())) if isinstance(loc, dict)]
        res.pdf_urls = _dedup([loc["url_for_pdf"] for loc in locs if loc.get("url_for_pdf")])
        res.landing_urls = _dedup([loc["url_for_landing_page"] for loc in locs if loc.get("url_for_landing_page")])
        return res


def extract_crossref_message(
    msg: dict[str, Any],
    meta: PublicationMetadata,
) -> tuple[list[str], list[str], list[str]]:
    """Populate `meta` from a Crossref `message` dict and return `(pdf_urls, xml_urls, landing_urls)`."""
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

    if c_doi := clean_doi(msg.get("DOI")):
        meta.doi = meta.doi or c_doi
    if abs_txt := clean_abstract(msg.get("abstract")):
        meta.abstract = meta.abstract or abs_txt
    if subjects := msg.get("subject"):
        meta.keywords = merge_semicolon_values(
            meta.keywords,
            subjects if isinstance(subjects, list) else [str(subjects)],
        )
    if pub := clean_text(msg.get("publisher")):
        meta.publisher = meta.publisher or pub
    if isinstance(isbns := msg.get("ISBN"), list) and isbns:
        meta.isbn = meta.isbn or (clean_text(str(isbns[0])) or None)
    if isinstance(issns := msg.get("ISSN"), list) and issns:
        meta.issn = meta.issn or normalize_issn(str(issns[0])) or (clean_text(str(issns[0])) or None)
    if isinstance(ref_cnt := msg.get("references-count"), int) and meta.reference_count is None:
        meta.reference_count = ref_cnt
    if isinstance(licenses := msg.get("license"), list) and licenses and isinstance(licenses[0], dict):
        meta.license = meta.license or (clean_text(licenses[0].get("URL")) or None)
    if isinstance(funders := msg.get("funder"), list):
        grant_parts: list[str] = []
        for f in funders:
            if not isinstance(f, dict):
                continue
            fname = clean_text(f.get("name"))
            awards = [clean_text(str(a)) for a in (f.get("award") or ()) if clean_text(str(a))]
            if fname and awards:
                grant_parts.append(f"{fname} ({', '.join(awards)})")
            elif fname:
                grant_parts.append(fname)
        meta.grants = merge_semicolon_values(meta.grants, grant_parts)
    if jel := extract_jel_codes(meta.abstract):
        meta.jel_codes = merge_semicolon_values(meta.jel_codes, jel)
    return _dedup(pdfs), _dedup(xmls), _dedup(landings)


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
            raise QuotaExhaustedError(self.name, crossref_url, retry_after=r.headers.get("Retry-After"))
        if r.status_code != 200:
            return res

        msg = safe_json(r).get("message") or {}
        res.pdf_urls, res.xml_urls, res.landing_urls = extract_crossref_message(msg, res.meta)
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

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)

        fields = "title,year,authors,abstract,tldr,openAccessPdf,externalIds,url,fieldsOfStudy,s2FieldsOfStudy,referenceCount"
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
            tldr_obj = paper.get("tldr")
            if isinstance(tldr_obj, dict) and (tldr_txt := clean_text(tldr_obj.get("text"))):
                res.meta.tldr = res.meta.tldr or tldr_txt
            cand_abs = clean_abstract(paper.get("abstract"))
            if not cand_abs and res.meta.tldr:
                cand_abs = clean_abstract(res.meta.tldr)
            if cand_abs and not res.meta.abstract:
                res.meta.abstract = cand_abs
            if isinstance(ref_cnt := paper.get("referenceCount"), int) and res.meta.reference_count is None:
                res.meta.reference_count = ref_cnt
            s2_topics: list[str] = [
                clean_text(str(f))
                for f in (paper.get("fieldsOfStudy") or ())
                if clean_text(str(f))
            ]
            for s2f in paper.get("s2FieldsOfStudy") or ():
                if isinstance(s2f, dict) and (cat := clean_text(s2f.get("category"))):
                    s2_topics.append(cat)
            if s2_topics:
                res.meta.keywords = merge_semicolon_values(res.meta.keywords, s2_topics)
            if jel := extract_jel_codes(res.meta.abstract):
                res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)

        if c_doi := ctx.cleaned_doi:
            s2_doi_url = f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(c_doi, safe='')}"
            r = ctx.session.get(
                s2_doi_url,
                params={"fields": fields},
                headers=headers,
                timeout=12,
            )
            if r.status_code == 429:
                raise QuotaExhaustedError(self.name, s2_doi_url, retry_after=r.headers.get("Retry-After"))
            if r.status_code == 200:
                _extract(safe_json(r))

        if not pdfs and len(normalize_title(ctx.target.title)) >= 20:
            s2_search_url = "https://api.semanticscholar.org/graph/v1/paper/search"
            r = ctx.session.get(
                s2_search_url,
                params={"query": ctx.target.title[:180], "limit": "3", "fields": fields},
                headers=headers,
                timeout=(ctx.http_cfg.connect_timeout_seconds, min(ctx.http_cfg.read_timeout_seconds, 12.0)),
            )
            if r.status_code == 429:
                raise QuotaExhaustedError(self.name, s2_search_url, retry_after=r.headers.get("Retry-After"))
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
            raise QuotaExhaustedError(self.name, openaire_url, retry_after=r.headers.get("Retry-After"))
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

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        c_doi = ctx.cleaned_doi
        if not c_doi:
            return res

        headers = {"Authorization": f"Bearer {ctx.source_cfg['api_key']}"} if ctx.source_cfg.get("api_key") else {}
        core_url = "https://api.core.ac.uk/v3/search/works"
        r = ctx.session.get(
            core_url,
            params={"q": f'doi:"{c_doi}"', "limit": "3"},
            headers=headers,
            timeout=(ctx.http_cfg.connect_timeout_seconds, min(ctx.http_cfg.read_timeout_seconds, 12.0)),
        )
        if r.status_code == 429:
            raise QuotaExhaustedError(self.name, core_url, retry_after=r.headers.get("Retry-After"))
        if r.status_code != 200:
            return res

        pdfs: list[str] = []
        landings: list[str] = []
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
