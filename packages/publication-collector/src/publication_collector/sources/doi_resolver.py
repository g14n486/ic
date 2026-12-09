"""Bibliographic DOI resolver via Crossref title/author/year lookup for works missing a DOI."""

from __future__ import annotations

import re
from typing import Any

from academic_core.http import ApiRateLimitError
from academic_core.text import (
    clean_doi,
    clean_text,
    normalize_name,
    normalize_title,
    title_similarity,
)

from ..models import PublicationTarget, SourceResult
from .apis import extract_crossref_message
from .base import BaseSource, SourceContext, safe_json
from .registry import register_source


def _extract_item_year(item: dict[str, Any]) -> int | None:
    for key in ("issued", "published-print", "published-online", "created"):
        node = item.get(key)
        if not isinstance(node, dict):
            continue
        parts = node.get("date-parts")
        if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
            yr = parts[0][0]
            if isinstance(yr, int):
                return yr
    return None


def _item_matches_target(target: PublicationTarget, item: dict[str, Any]) -> bool:
    titles = item.get("title") or []
    cand_title = clean_text(titles[0]) if isinstance(titles, list) and titles else clean_text(str(titles or ""))
    if title_similarity(target.title, cand_title) < 0.92:
        return False

    target_year = target.year_int
    cand_year = _extract_item_year(item)
    if target_year is not None and cand_year is not None and abs(target_year - cand_year) > 1:
        return False

    cand_authors = item.get("author") or []
    if target.authors and isinstance(cand_authors, list) and cand_authors:
        target_surnames = {
            parts[-1]
            for raw in re.split(r"[;|]", target.authors)
            if (parts := normalize_name(raw).split())
        }
        cand_surnames = {
            parts[-1]
            for auth in cand_authors
            if isinstance(auth, dict)
            and (parts := normalize_name(str(auth.get("family") or auth.get("name") or "")).split())
        }
        if target_surnames and cand_surnames and not (target_surnames & cand_surnames):
            return False
    return True


@register_source
class CrossrefTitleDoiSource(BaseSource):
    name = "crossref_title"
    description = "Crossref bibliographic search (missing DOI -> verified DOI, publisher, abstract & links)"
    tier = "free_api"
    phase = "extended"
    priority = 18

    def can_handle(self, ctx: SourceContext) -> bool:
        return not ctx.cleaned_doi and len(normalize_title(ctx.target.title)) >= 20

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        if ctx.cleaned_doi:
            return res

        query_parts = [clean_text(ctx.target.title)[:180]]
        if ctx.target.authors:
            first_author = re.split(r"[;|]", ctx.target.authors)[0].strip()
            if first_author:
                query_parts.append(first_author)

        url = "https://api.crossref.org/works"
        resp = ctx.session.get(
            url,
            params={
                "query.bibliographic": " ".join(query_parts),
                "rows": "5",
                "mailto": ctx.http_cfg.mailto,
            },
            timeout=min(ctx.http_cfg.timeout_seconds, 12),
        )
        if resp.status_code == 429:
            raise ApiRateLimitError(self.name, url)
        if resp.status_code != 200:
            return res

        items = (safe_json(resp).get("message") or {}).get("items") or ()
        for item in items:
            if not isinstance(item, dict) or not clean_doi(item.get("DOI")):
                continue
            if not _item_matches_target(ctx.target, item):
                continue
            res.pdf_urls, res.xml_urls, res.landing_urls = extract_crossref_message(item, res.meta)
            break
        return res
