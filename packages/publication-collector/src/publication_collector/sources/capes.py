"""CAPES Open Data Thesis & Dissertation Catalog source plugin (1987+)."""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from academic_core.capes_catalog import (
    detect_file_encoding,
    discover_capes_catalog_urls,
    download_capes_year_csv_streaming,
    ensure_usp_filtered_cache,
    extract_capes_resource_year,
    load_usp_capes_records,
    sanitize_local_capes_csv_files,
)
from academic_core.text import (
    clean_abstract,
    extract_jel_codes,
    merge_semicolon_values,
    normalize_ascii,
)

from ..models import SourceResult
from .base import BaseSource, SourceContext
from .registry import register_source

logger = logging.getLogger(__name__)

_MIN_CAPES_YEAR = 1987
_EMPTY_VALUES = frozenset({"null", "none", "nan", "não informado", "nao informado"})
_STOPWORDS = frozenset({
    "para", "como", "sobre", "entre", "pelo", "pela", "pelos", "pelas",
    "uma", "umas", "uns", "dos", "das", "nos", "nas", "com", "sem",
    "que", "por", "nao", "mais", "menos", "estudo", "analise", "brasil",
    "brasileiro", "brasileira", "caso", "partir", "atraves", "from", "with",
    "that", "this", "study", "analysis", "brazil", "brazilian",
})
_LANG_MAP = (
    (("pt", "por"), ("portug",), "pt"),
    (("en", "eng"), ("ingl", "engl"), "en"),
    (("es", "esp", "spa"), ("espanh", "span"), "es"),
    (("fr", "fra"), ("franc", "fren"), "fr"),
    (("de", "ger"), ("alem", "germ"), "de"),
    (("it", "ita"), ("ital",), "it"),
)


def _extract_tokens(norm_text: str) -> list[str]:
    return [tok for tok in norm_text.split() if len(tok) >= 4 and tok not in _STOPWORDS]


def _extract_surnames(authors: str | None) -> set[str]:
    if not authors:
        return set()
    surnames: set[str] = set()
    for part in re.split(r"[;|]", authors):
        tokens = [t for t in normalize_ascii(part).split() if len(t) >= 3]
        if tokens:
            surnames.update((tokens[0], tokens[-1]))
    return surnames


def _map_language(raw: str | None) -> str | None:
    low = normalize_ascii(raw)
    if not low:
        return None
    for exact, substrs, code in _LANG_MAP:
        if low in exact or any(s in low for s in substrs):
            return code
    return None


def _extract_year_from_resource(name: str, url: str) -> int | None:
    return extract_capes_resource_year(name, url)


def _first_non_empty(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = row.get(key)
        if val is not None:
            cleaned = str(val).strip()
            if cleaned and cleaned.lower() not in _EMPTY_VALUES:
                return cleaned
    return ""


@dataclass(slots=True)
class _CapesEntry:
    norm_title: str
    title: str
    author: str
    norm_author: str
    abstract: str
    language: str
    fulltext_url: str
    ies: str
    program: str
    level: str
    defense_date: str
    pages: str
    keywords: str
    area: str


@dataclass(slots=True)
class _YearIndex:
    entries: list[_CapesEntry] = field(default_factory=list)
    exact: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    token_index: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))

    def add(self, entry: _CapesEntry) -> None:
        idx = len(self.entries)
        self.entries.append(entry)
        self.exact[entry.norm_title].append(idx)
        for tok in set(_extract_tokens(entry.norm_title)):
            self.token_index[tok].append(idx)

    def search(
        self,
        title: str,
        *,
        authors: str | None = None,
        ies_filter: str = "",
        min_similarity: float = 0.88,
    ) -> _CapesEntry | None:
        norm_q = normalize_ascii(title)
        if len(norm_q) < 12:
            return None

        author_surnames = _extract_surnames(authors)
        norm_ies = normalize_ascii(ies_filter)

        def _author_matches(entry: _CapesEntry) -> bool:
            return bool(author_surnames and entry.norm_author and (author_surnames & set(entry.norm_author.split())))

        def _ies_matches(entry: _CapesEntry) -> bool:
            return not norm_ies or norm_ies in normalize_ascii(entry.ies)

        if exact_idxs := self.exact.get(norm_q):
            candidates = [self.entries[i] for i in exact_idxs if _ies_matches(self.entries[i])]
            if candidates:
                candidates.sort(
                    key=lambda e: (_author_matches(e), bool(e.abstract), bool(e.fulltext_url), len(e.abstract)),
                    reverse=True,
                )
                return candidates[0]

        q_tokens = set(_extract_tokens(norm_q))
        if not q_tokens:
            return None

        counts: Counter[int] = Counter()
        for tok in q_tokens:
            for idx in self.token_index.get(tok, ()):
                counts[idx] += 1

        min_overlap = 2 if len(q_tokens) >= 2 else 1
        best_entry: _CapesEntry | None = None
        best_score = 0.0
        for idx, cnt in counts.most_common(60):
            if cnt < min_overlap:
                break
            entry = self.entries[idx]
            if not _ies_matches(entry):
                continue
            ratio = SequenceMatcher(None, norm_q, entry.norm_title).ratio()
            has_author = _author_matches(entry)
            if ratio >= (0.80 if has_author else min_similarity):
                score = ratio + (0.08 if has_author else 0.0) + (0.02 if entry.abstract else 0.0)
                if score > best_score:
                    best_score, best_entry = score, entry
        return best_entry


def _entry_author_matches(entry: _CapesEntry, author_surnames: set[str]) -> bool:
    return bool(author_surnames and entry.norm_author and (author_surnames & set(entry.norm_author.split())))


def _entry_ies_matches(entry: _CapesEntry, norm_ies: str) -> bool:
    return not norm_ies or norm_ies in normalize_ascii(entry.ies)


def _score_capes_candidate(
    entry: _CapesEntry,
    norm_q: str,
    author_surnames: set[str],
    min_similarity: float,
) -> tuple[float, _CapesEntry] | None:
    if norm_q == entry.norm_title:
        has_author = _entry_author_matches(entry, author_surnames)
        bonus = 1.0 + (0.08 if has_author else 0.0) + (0.02 if entry.abstract else 0.0)
        return bonus, entry
    ratio = SequenceMatcher(None, norm_q, entry.norm_title).ratio()
    has_author = _entry_author_matches(entry, author_surnames)
    if ratio >= (0.80 if has_author else min_similarity):
        return ratio + (0.08 if has_author else 0.0) + (0.02 if entry.abstract else 0.0), entry
    return None


def _build_usp_year_index(cache_dir: Path, year: int) -> _YearIndex | None:
    """Build per-year title index solely from compact USP JSONL cache."""
    csv_path = cache_dir / f"capes_{year}.csv"
    jsonl_path = cache_dir / "usp_filtered" / f"capes_usp_{year}.jsonl"
    if csv_path.exists() and csv_path.stat().st_size > 0 and (
        not jsonl_path.exists() or csv_path.stat().st_mtime > jsonl_path.stat().st_mtime
    ):
        ensure_usp_filtered_cache(csv_path, year)
    records = load_usp_capes_records(cache_dir, year)
    if not records and not jsonl_path.exists():
        return None
    index = _YearIndex()
    for rec in records:
        norm_title = normalize_ascii(rec.title)
        if len(norm_title) < 12:
            continue
        author = rec.student_name
        index.add(
            _CapesEntry(
                norm_title=norm_title,
                title=rec.title,
                author=author,
                norm_author=normalize_ascii(author),
                abstract=rec.abstract,
                language=rec.language,
                fulltext_url=rec.fulltext_url,
                ies=rec.ies_acronym or rec.ies,
                program=rec.program,
                level=rec.degree_raw,
                defense_date=rec.defense_date,
                pages=str(rec.page_count) if rec.page_count is not None else "",
                keywords=rec.keywords,
                area=rec.knowledge_area,
            )
        )
    return index


def _stream_search_csv(
    csv_path: Path,
    title: str,
    *,
    authors: str | None = None,
    ies_filter: str = "",
    min_similarity: float = 0.88,
) -> _CapesEntry | None:
    """Scan a full CAPES CSV row-by-row in O(1) memory with token-overlap filtering."""
    norm_q = normalize_ascii(title)
    if len(norm_q) < 12 or not csv_path.exists():
        return None
    q_tokens = set(_extract_tokens(norm_q))
    if not q_tokens:
        return None
    min_overlap = 2 if len(q_tokens) >= 2 else 1
    author_surnames = _extract_surnames(authors)
    norm_ies = normalize_ascii(ies_filter)
    encoding = detect_file_encoding(csv_path)

    best_score = 0.0
    best_entry: _CapesEntry | None = None
    try:
        with csv_path.open("r", encoding=encoding, errors="replace", newline="") as fh:
            first_line = fh.readline()
            if not first_line:
                return None
            delim = ";" if first_line.count(";") >= first_line.count(",") else ","
            fh.seek(0)
            for row in csv.DictReader(fh, delimiter=delim):
                if not row:
                    continue
                row_title = _first_non_empty(row, "TituloTese", "NM_PRODUCAO", "TITULO_TESE")
                norm_title = normalize_ascii(row_title)
                if len(norm_title) < 12:
                    continue
                if norm_title != norm_q and len(q_tokens & set(_extract_tokens(norm_title))) < min_overlap:
                    continue
                ies_val = _first_non_empty(row, "SiglaIes", "SG_ENTIDADE_ENSINO", "NomeIes", "NM_ENTIDADE_ENSINO")
                if norm_ies and norm_ies not in normalize_ascii(ies_val):
                    continue
                author = _first_non_empty(row, "Autor", "NM_DISCENTE", "AUTOR")
                entry = _CapesEntry(
                    norm_title=norm_title,
                    title=row_title,
                    author=author,
                    norm_author=normalize_ascii(author),
                    abstract=_first_non_empty(row, "ResumoTese", "DS_RESUMO", "RESUMO_TESE"),
                    language=_first_non_empty(row, "Idioma", "NM_IDIOMA", "IDIOMA"),
                    fulltext_url=_first_non_empty(row, "URLTextoCompleto", "DS_URL_TEXTO_COMPLETO", "URL_TEXTO_COMPLETO"),
                    ies=ies_val,
                    program=_first_non_empty(row, "NomePrograma", "NM_PROGRAMA"),
                    level=_first_non_empty(row, "Nivel", "NM_GRAU_ACADEMICO", "NM_SUBTIPO_PRODUCAO"),
                    defense_date=_first_non_empty(row, "DataDefesa", "DT_TITULACAO"),
                    pages=_first_non_empty(row, "NumeroPaginas", "NR_PAGINAS"),
                    keywords=_first_non_empty(row, "PalavrasChave", "DS_PALAVRA_CHAVE"),
                    area=_first_non_empty(row, "AreaConhecimento", "NM_AREA_CONHECIMENTO", "AreaAvaliacao"),
                )
                if scored := _score_capes_candidate(entry, norm_q, author_surnames, min_similarity):
                    score, cand = scored
                    if score > best_score:
                        best_score, best_entry = score, cand
    except OSError as exc:
        logger.debug("CAPES: error streaming '%s': %s", csv_path, exc)
    return best_entry


def _build_year_index(csv_path: Path) -> _YearIndex:
    encoding = detect_file_encoding(csv_path)
    index = _YearIndex()
    try:
        with csv_path.open("r", encoding=encoding, errors="replace", newline="") as fh:
            first_line = fh.readline()
            if not first_line:
                return index
            delim = ";" if first_line.count(";") >= first_line.count(",") else ","
            fh.seek(0)
            for row in csv.DictReader(fh, delimiter=delim):
                if not row:
                    continue
                title = _first_non_empty(row, "TituloTese", "NM_PRODUCAO", "TITULO_TESE")
                norm_title = normalize_ascii(title)
                if len(norm_title) < 12:
                    continue
                author = _first_non_empty(row, "Autor", "NM_DISCENTE", "AUTOR")
                index.add(
                    _CapesEntry(
                        norm_title=norm_title,
                        title=title,
                        author=author,
                        norm_author=normalize_ascii(author),
                        abstract=_first_non_empty(row, "ResumoTese", "DS_RESUMO", "RESUMO_TESE"),
                        language=_first_non_empty(row, "Idioma", "NM_IDIOMA", "IDIOMA"),
                        fulltext_url=_first_non_empty(row, "URLTextoCompleto", "DS_URL_TEXTO_COMPLETO", "URL_TEXTO_COMPLETO"),
                        ies=_first_non_empty(row, "SiglaIes", "SG_ENTIDADE_ENSINO", "NomeIes", "NM_ENTIDADE_ENSINO"),
                        program=_first_non_empty(row, "NomePrograma", "NM_PROGRAMA"),
                        level=_first_non_empty(row, "Nivel", "NM_GRAU_ACADEMICO", "NM_SUBTIPO_PRODUCAO"),
                        defense_date=_first_non_empty(row, "DataDefesa", "DT_TITULACAO"),
                        pages=_first_non_empty(row, "NumeroPaginas", "NR_PAGINAS"),
                        keywords=_first_non_empty(row, "PalavrasChave", "DS_PALAVRA_CHAVE"),
                        area=_first_non_empty(row, "AreaConhecimento", "NM_AREA_CONHECIMENTO", "AreaAvaliacao"),
                    )
                )
        return index
    except OSError as exc:
        logger.debug("CAPES: error indexing '%s': %s", csv_path, exc)
        return _YearIndex()


class CapesCatalogCache:
    """Thread-safe on-demand cache for CAPES CKAN catalog URLs and per-year title indices."""

    def __init__(self) -> None:
        self._catalog_lock = threading.Lock()
        self._catalog_urls: dict[int, str] = {}
        self._catalog_fetched_remote = False
        self._year_locks_guard = threading.Lock()
        self._year_locks: dict[int, threading.Lock] = {}
        self._year_indices: dict[int, _YearIndex | None] = {}
        self._usp_year_indices: dict[int, _YearIndex | None] = {}
        self._sanitized_dirs: set[Path] = set()

    @staticmethod
    def _resolve_cache_dir(ctx: SourceContext) -> Path:
        base = Path(ctx.cache_dir) if ctx.cache_dir else Path("cache/publications")
        custom = ctx.source_cfg.get("cache_dir")
        target = (Path(str(custom)) if Path(str(custom)).is_absolute() else base / str(custom)) if custom else base / "capes"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _get_year_lock(self, year: int) -> threading.Lock:
        with self._year_locks_guard:
            return self._year_locks.setdefault(year, threading.Lock())

    def _catalog_url_for_year(self, ctx: SourceContext, cache_dir: Path, year: int) -> str | None:
        index_file = cache_dir / "catalog_index.json"
        with self._catalog_lock:
            if cache_dir not in self._sanitized_dirs:
                sanitize_local_capes_csv_files(cache_dir)
                self._sanitized_dirs.add(cache_dir)

            if not self._catalog_urls and index_file.exists():
                try:
                    raw = json.loads(index_file.read_text(encoding="utf-8"))
                    for k, v in (raw or {}).items():
                        if str(k).isdigit() and isinstance(v, str) and v.startswith("http"):
                            self._catalog_urls[int(k)] = v
                except (OSError, json.JSONDecodeError) as exc:
                    logger.debug("CAPES: failed reading local catalog index: %s", exc)

            if year in self._catalog_urls or self._catalog_fetched_remote:
                return self._catalog_urls.get(year)

            self._catalog_fetched_remote = True
            try:
                discovered = discover_capes_catalog_urls(
                    ctx.session,
                    timeout=float(max(15, int(ctx.source_cfg.get("catalog_timeout_seconds", 30)))),
                )
            except Exception as exc:
                logger.debug("CAPES: CKAN catalog discovery failed: %s", exc)
                discovered = {}
            if discovered:
                self._catalog_urls.update(discovered)
                try:
                    tmp = index_file.with_suffix(".json.tmp")
                    tmp.write_text(
                        json.dumps({str(k): v for k, v in sorted(self._catalog_urls.items())}, indent=2),
                        encoding="utf-8",
                    )
                    os.replace(tmp, index_file)
                except OSError:
                    pass
            return self._catalog_urls.get(year)

    def _download_year_csv(self, ctx: SourceContext, cache_dir: Path, year: int) -> Path | None:
        if cache_dir not in self._sanitized_dirs:
            with self._catalog_lock:
                if cache_dir not in self._sanitized_dirs:
                    sanitize_local_capes_csv_files(cache_dir)
                    self._sanitized_dirs.add(cache_dir)

        csv_path = cache_dir / f"capes_{year}.csv"
        if csv_path.exists() and csv_path.stat().st_size > 1024:
            return csv_path

        url = self._catalog_url_for_year(ctx, cache_dir, year)
        if not url:
            return csv_path if (csv_path.exists() and csv_path.stat().st_size > 0) else None

        return download_capes_year_csv_streaming(
            ctx.session,
            url,
            csv_path,
            connect_timeout=float(ctx.http_cfg.connect_timeout_seconds),
            read_timeout=float(max(30, int(ctx.source_cfg.get("download_timeout_seconds", 90)))),
        )

    def get_usp_year_index(self, ctx: SourceContext, year: int) -> _YearIndex | None:
        if year in self._usp_year_indices:
            return self._usp_year_indices[year]
        with self._get_year_lock(year):
            if year in self._usp_year_indices:
                return self._usp_year_indices[year]
            cache_dir = self._resolve_cache_dir(ctx)
            jsonl_path = cache_dir / "usp_filtered" / f"capes_usp_{year}.jsonl"
            csv_path = cache_dir / f"capes_{year}.csv"
            if not jsonl_path.exists() and not (csv_path.exists() and csv_path.stat().st_size > 0):
                self._download_year_csv(ctx, cache_dir, year)
            idx = _build_usp_year_index(cache_dir, year)
            self._usp_year_indices[year] = idx
            return idx

    def get_year_index(self, ctx: SourceContext, year: int) -> _YearIndex | None:
        if year in self._year_indices:
            return self._year_indices[year]
        with self._get_year_lock(year):
            if year in self._year_indices:
                return self._year_indices[year]
            csv_path = self._download_year_csv(ctx, self._resolve_cache_dir(ctx), year)
            idx = _build_year_index(csv_path) if csv_path else None
            self._year_indices[year] = idx
            return idx


_SHARED_CAPES_CACHE = CapesCatalogCache()


_CAPES_ELIGIBLE_CATEGORIES = frozenset({"thesis-dissertation", "repository-paper", "other"})


@register_source
class CapesCatalogSource(BaseSource):
    name = "capes"
    description = "CAPES Thesis & Dissertation Catalog (Open Data 1987+ -> abstract, metadata & URL)"
    tier = "repository"
    phase = "extended"
    priority = 30

    def __init__(self, cache: CapesCatalogCache | None = None) -> None:
        self.cache = cache or _SHARED_CAPES_CACHE

    def can_handle(self, ctx: SourceContext) -> bool:
        cat = (ctx.target.publication_category or "").strip().lower()
        if cat and cat not in _CAPES_ELIGIBLE_CATEGORIES:
            return False
        yr = ctx.target.year_int
        return bool(yr and yr >= _MIN_CAPES_YEAR and len(normalize_ascii(ctx.target.title)) >= 12)

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        year = ctx.target.year_int
        if not year:
            return res

        ies_filter = str(ctx.source_cfg.get("ies_filter", "") or "")
        usp_only = bool(ctx.source_cfg.get("usp_only", True))
        min_sim = float(ctx.source_cfg.get("min_title_similarity", 0.88))
        norm_ies = normalize_ascii(ies_filter)
        wants_usp = (not norm_ies) or ("usp" in norm_ies) or ("sao paulo" in norm_ies)

        match: _CapesEntry | None = None
        if wants_usp:
            usp_index = self.cache.get_usp_year_index(ctx, year)
            if usp_index is not None:
                match = usp_index.search(
                    ctx.target.title,
                    authors=ctx.target.authors,
                    ies_filter=ies_filter,
                    min_similarity=min_sim,
                )

        if match is None and (not usp_only or not wants_usp):
            csv_path = self.cache._download_year_csv(ctx, self.cache._resolve_cache_dir(ctx), year)
            if csv_path is not None:
                match = _stream_search_csv(
                    csv_path,
                    ctx.target.title,
                    authors=ctx.target.authors,
                    ies_filter=ies_filter,
                    min_similarity=min_sim,
                )

        if match is None:
            return res

        res.meta.abstract = clean_abstract(match.abstract)
        res.meta.language = _map_language(match.language)
        if match.keywords:
            res.meta.keywords = merge_semicolon_values(res.meta.keywords, re.split(r"[;,]", match.keywords))
        if jel := extract_jel_codes(res.meta.abstract):
            res.meta.jel_codes = merge_semicolon_values(res.meta.jel_codes, jel)
        if match.fulltext_url.startswith(("http://", "https://")):
            if match.fulltext_url.lower().split("?", 1)[0].endswith(".pdf"):
                res.pdf_urls.append(match.fulltext_url)
            else:
                res.landing_urls.append(match.fulltext_url)

        capes_meta = {
            k: v
            for k, v in {
                "ies": match.ies,
                "program": match.program,
                "level": match.level,
                "defense_date": match.defense_date,
                "pages": match.pages,
                "keywords": match.keywords,
                "area": match.area,
                "author": match.author,
            }.items()
            if v
        }
        if capes_meta:
            res.meta.biblio = {"capes": capes_meta}
        return res
