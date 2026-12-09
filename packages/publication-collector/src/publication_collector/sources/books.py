"""Calibre-inspired legal book metadata and open-access full-text sources (DOAB, Google Books, Open Library)."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote, urljoin

from academic_core.http import ApiRateLimitError
from academic_core.text import (
    clean_abstract,
    clean_text,
    extract_jel_codes,
    merge_semicolon_values,
    normalize_name,
    title_similarity,
)

from ..models import PublicationTarget, SourceResult
from .base import BaseSource, SourceContext, safe_json
from .registry import register_source

logger = logging.getLogger(__name__)

_BOOK_CATEGORIES = frozenset({"book", "book-chapter"})


def _is_book_target(target: PublicationTarget) -> bool:
    cat = (target.publication_category or "").strip().lower()
    if cat in _BOOK_CATEGORIES:
        return True
    wt = (target.work_type or "").strip().lower()
    return "book" in wt or "monograph" in wt


def _extract_surnames(authors: Sequence[str]) -> set[str]:
    surnames: set[str] = set()
    for raw in authors:
        parts = normalize_name(raw).split()
        if parts:
            surnames.add(parts[-1])
    return surnames


def _book_candidate_matches(
    target: PublicationTarget,
    candidate_title: str | None,
    candidate_authors: Sequence[str],
) -> bool:
    """Require strong title similarity and overlapping author surname when both sides list authors."""
    if title_similarity(target.title, candidate_title) < 0.85:
        return False
    target_authors = [a.strip() for a in re.split(r"[;|]", target.authors or "") if a.strip()]
    target_surnames = _extract_surnames(target_authors)
    cand_surnames = _extract_surnames([a for a in candidate_authors if a])
    return not (target_surnames and cand_surnames and not (target_surnames & cand_surnames))


def _pick_isbn(identifiers: Any) -> str | None:
    if not isinstance(identifiers, list):
        return None
    isbn13 = ""
    isbn10 = ""
    for item in identifiers:
        if not isinstance(item, dict):
            continue
        id_type = str(item.get("type") or "").upper()
        val = clean_text(item.get("identifier"))
        if not val:
            continue
        if id_type == "ISBN_13" and not isbn13:
            isbn13 = val
        elif id_type == "ISBN_10" and not isbn10:
            isbn10 = val
    return isbn13 or isbn10 or None


def _build_book_query(target: PublicationTarget) -> str:
    title = clean_text(target.title)[:160]
    first_author = ""
    if target.authors:
        first_chunk = re.split(r"[;|]", target.authors)[0].strip()
        parts = first_chunk.split()
        if parts:
            first_author = parts[-1]
    return f"{title} {first_author}".strip() if first_author else title


@register_source
class DoabSource(BaseSource):
    name = "doab"
    description = "Directory of Open Access Books (DOI/title -> OA book PDFs, abstract, ISBN & keywords)"
    tier = "repository"
    phase = "extended"
    priority = 48

    def can_handle(self, ctx: SourceContext) -> bool:
        return _is_book_target(ctx.target) and bool(ctx.cleaned_doi or clean_text(ctx.target.title))

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        query = f'dc.identifier.doi:"{ctx.cleaned_doi}"' if ctx.cleaned_doi else clean_text(ctx.target.title)[:160]
        if not query:
            return res

        url = "https://directory.doabooks.org/rest/search"
        resp = ctx.session.get(
            url,
            params={"query": query, "expand": "metadata,bitstreams"},
            headers={"Accept": "application/json"},
            timeout=min(ctx.http_cfg.timeout_seconds, 15),
        )
        if resp.status_code == 429:
            raise ApiRateLimitError(self.name, url)
        if resp.status_code != 200:
            return res

        try:
            items = resp.json()
        except ValueError:
            return res
        if isinstance(items, dict):
            items = items.get("results") or items.get("items") or []
        if not isinstance(items, list):
            return res

        for item in items:
            if not isinstance(item, dict):
                continue
            meta_map: dict[str, list[str]] = {}
            for entry in item.get("metadata") or ():
                if (
                    isinstance(entry, dict)
                    and (k := clean_text(entry.get("key")))
                    and (val := clean_text(entry.get("value")))
                ):
                    meta_map.setdefault(k.lower(), []).append(val)

            cand_title = (meta_map.get("dc.title") or [item.get("name") or ""])[0]
            cand_authors = meta_map.get("dc.contributor.author") or []
            if not ctx.cleaned_doi and not _book_candidate_matches(ctx.target, cand_title, cand_authors):
                continue

            if abstracts := meta_map.get("dc.description.abstract"):
                res.meta.abstract = clean_abstract(max(abstracts, key=len))
            if subjects := meta_map.get("dc.subject"):
                res.meta.keywords = merge_semicolon_values(res.meta.keywords, subjects)
            if isbns := meta_map.get("dc.identifier.isbn"):
                res.meta.isbn = isbns[0]
            if publishers := meta_map.get("dc.publisher"):
                res.meta.publisher = publishers[0]
            if langs := meta_map.get("dc.language"):
                res.meta.language = langs[0][:5].lower()
            if licenses := meta_map.get("dc.rights"):
                res.meta.license = licenses[0]
            if jel := extract_jel_codes(res.meta.abstract):
                res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)

            for bs in item.get("bitstreams") or ():
                if not isinstance(bs, dict):
                    continue
                link = clean_text(bs.get("retrieveLink") or bs.get("url"))
                if not link:
                    continue
                full_link = urljoin("https://directory.doabooks.org/", link)
                mime = str(bs.get("mimeType") or "").lower()
                if "pdf" in mime or full_link.lower().endswith(".pdf"):
                    res.pdf_urls.append(full_link)
                else:
                    res.landing_urls.append(full_link)
            if handle := clean_text(item.get("handle")):
                res.landing_urls.append(f"https://directory.doabooks.org/handle/{handle}")
            break

        res.pdf_urls = list(dict.fromkeys(res.pdf_urls))
        res.landing_urls = list(dict.fromkeys(res.landing_urls))
        return res


@register_source
class GoogleBooksSource(BaseSource):
    name = "google_books"
    description = "Google Books Volumes API (title/author -> book blurb, ISBN, publisher & categories)"
    tier = "free_api"
    phase = "extended"
    priority = 50

    def can_handle(self, ctx: SourceContext) -> bool:
        return _is_book_target(ctx.target) and len(clean_text(ctx.target.title)) >= 8

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        query = _build_book_query(ctx.target)
        if not query:
            return res

        params: dict[str, str] = {"q": query, "maxResults": "5"}
        if api_key := clean_text(ctx.source_cfg.get("api_key")):
            params["key"] = api_key

        url = "https://www.googleapis.com/books/v1/volumes"
        resp = ctx.session.get(url, params=params, timeout=min(ctx.http_cfg.timeout_seconds, 12))
        if resp.status_code == 429:
            raise ApiRateLimitError(self.name, url)
        if resp.status_code != 200:
            return res

        for item in safe_json(resp).get("items") or ():
            if not isinstance(item, dict):
                continue
            vol = item.get("volumeInfo")
            if not isinstance(vol, dict):
                continue
            if not _book_candidate_matches(ctx.target, vol.get("title"), vol.get("authors") or ()):
                continue

            res.meta.abstract = clean_abstract(vol.get("description"))
            if cats := vol.get("categories"):
                res.meta.keywords = merge_semicolon_values(res.meta.keywords, cats)
            res.meta.isbn = _pick_isbn(vol.get("industryIdentifiers"))
            res.meta.publisher = clean_text(vol.get("publisher")) or None
            if lang := clean_text(vol.get("language")):
                res.meta.language = lang[:5].lower()
            if isinstance(pages := vol.get("pageCount"), int) and pages > 0:
                res.meta.biblio["page_count"] = pages
            if info_link := clean_text(vol.get("infoLink")):
                res.landing_urls.append(info_link)
            if jel := extract_jel_codes(res.meta.abstract):
                res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)
            break

        return res


@register_source
class OpenLibrarySource(BaseSource):
    name = "open_library"
    description = "Open Library API (title/author -> book description, subjects, ISBN & table of contents)"
    tier = "free_api"
    phase = "extended"
    priority = 55

    def can_handle(self, ctx: SourceContext) -> bool:
        return _is_book_target(ctx.target) and len(clean_text(ctx.target.title)) >= 8

    @staticmethod
    def _extract_description(raw_desc: Any) -> str | None:
        if isinstance(raw_desc, dict):
            return clean_abstract(raw_desc.get("value"))
        if isinstance(raw_desc, str):
            return clean_abstract(raw_desc)
        return None

    @staticmethod
    def _extract_toc(raw_toc: Any) -> str | None:
        if not isinstance(raw_toc, list):
            return None
        titles = [
            clean_text(entry.get("title") if isinstance(entry, dict) else str(entry))
            for entry in raw_toc
        ]
        return merge_semicolon_values(None, [t for t in titles if t])

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        title = clean_text(ctx.target.title)[:160]
        if not title:
            return res

        params: dict[str, str] = {"title": title, "limit": "5"}
        if ctx.target.authors:
            first_author = re.split(r"[;|]", ctx.target.authors)[0].strip()
            if first_author:
                params["author"] = first_author

        search_url = "https://openlibrary.org/search.json"
        resp = ctx.session.get(search_url, params=params, timeout=min(ctx.http_cfg.timeout_seconds, 12))
        if resp.status_code == 429:
            raise ApiRateLimitError(self.name, search_url)
        if resp.status_code != 200:
            return res

        for doc in safe_json(resp).get("docs") or ():
            if not isinstance(doc, dict):
                continue
            if not _book_candidate_matches(ctx.target, doc.get("title"), doc.get("author_name") or ()):
                continue

            if isbns := doc.get("isbn"):
                res.meta.isbn = clean_text(str(isbns[0])) or None
            if publishers := doc.get("publisher"):
                res.meta.publisher = clean_text(str(publishers[0])) or None
            if subjects := doc.get("subject"):
                res.meta.keywords = merge_semicolon_values(res.meta.keywords, [str(s) for s in subjects[:15]])

            if work_key := clean_text(doc.get("key")):
                work_path = work_key if work_key.startswith("/") else f"/works/{work_key}"
                res.landing_urls.append(f"https://openlibrary.org{work_path}")
                work_url = f"https://openlibrary.org{quote(work_path, safe='/')}.json"
                work_resp = ctx.session.get(work_url, timeout=min(ctx.http_cfg.timeout_seconds, 10))
                if work_resp.status_code == 429:
                    raise ApiRateLimitError(self.name, work_url)
                if work_resp.status_code == 200:
                    work_data = safe_json(work_resp)
                    res.meta.abstract = self._extract_description(work_data.get("description"))
                    if toc := self._extract_toc(work_data.get("table_of_contents")):
                        res.meta.biblio["table_of_contents"] = toc
                    if work_subjects := work_data.get("subjects"):
                        res.meta.keywords = merge_semicolon_values(res.meta.keywords, [str(s) for s in work_subjects[:15]])
            if jel := extract_jel_codes(res.meta.abstract):
                res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)
            break

        return res
