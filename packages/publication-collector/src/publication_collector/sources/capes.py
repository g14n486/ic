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

from academic_core.text import clean_abstract, normalize_ascii

from ..models import SourceResult
from .base import BaseSource, SourceContext, safe_json
from .registry import register_source

logger = logging.getLogger(__name__)

_CKAN_SEARCH_URL = "https://dadosabertos.capes.gov.br/api/3/action/package_search"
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
    for text in (url, name):
        if not text:
            continue
        if m := re.search(r"(?:dados_|_)((?:19|20)\d{2})(?:\.csv)?$", text, flags=re.IGNORECASE):
            return int(m.group(1))
        if m := re.search(r"btd-((?:19|20)\d{2})-", text, flags=re.IGNORECASE):
            return int(m.group(1))
    return None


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


def _build_year_index(csv_path: Path) -> _YearIndex:
    for encoding in ("utf-8-sig", "latin-1"):
        index = _YearIndex()
        try:
            with csv_path.open("r", encoding=encoding, newline="") as fh:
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
        except UnicodeDecodeError:
            continue
        except OSError as exc:
            logger.debug("CAPES: error indexing '%s': %s", csv_path, exc)
            return _YearIndex()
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
                timeout = max(15, int(ctx.source_cfg.get("catalog_timeout_seconds", 30)))
                resp = ctx.session.get(_CKAN_SEARCH_URL, params={"q": "catalogo teses dissertacoes", "rows": 25}, timeout=timeout)
                if resp.status_code == 200:
                    for pkg in (safe_json(resp).get("result") or {}).get("results") or ():
                        title = (pkg.get("title") or "").lower()
                        if "tese" not in title and "disserta" not in title:
                            continue
                        for res in pkg.get("resources") or ():
                            if (res.get("format") or "").strip().upper() != "CSV":
                                continue
                            r_url = (res.get("url") or "").strip()
                            yr = _extract_year_from_resource((res.get("name") or "").strip(), r_url)
                            if yr and r_url.startswith("http"):
                                self._catalog_urls[yr] = r_url
                    if self._catalog_urls:
                        tmp = index_file.with_suffix(".json.tmp")
                        tmp.write_text(json.dumps({str(k): v for k, v in sorted(self._catalog_urls.items())}, indent=2), encoding="utf-8")
                        os.replace(tmp, index_file)
            except Exception as exc:
                logger.debug("CAPES: CKAN API lookup failed: %s", exc)
            return self._catalog_urls.get(year)

    def _download_year_csv(self, ctx: SourceContext, cache_dir: Path, year: int) -> Path | None:
        csv_path = cache_dir / f"capes_{year}.csv"
        if csv_path.exists() and csv_path.stat().st_size > 1024:
            return csv_path

        url = self._catalog_url_for_year(ctx, cache_dir, year)
        if not url:
            return None

        tmp_path = cache_dir / f"capes_{year}.csv.tmp"
        timeout = max(30, int(ctx.source_cfg.get("download_timeout_seconds", 90)))
        try:
            logger.info("CAPES: downloading thesis catalog CSV for %d...", year)
            with ctx.session.get(url, stream=True, timeout=timeout) as resp:
                if resp.status_code != 200:
                    return None
                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=131_072):
                        if chunk:
                            fh.write(chunk)
            if tmp_path.stat().st_size <= 1024:
                tmp_path.unlink(missing_ok=True)
                return None
            os.replace(tmp_path, csv_path)
            return csv_path
        except Exception as exc:
            logger.debug("CAPES: failed downloading CSV %d: %s", year, exc)
            tmp_path.unlink(missing_ok=True)
            return None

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
        yr = ctx.target.year_int
        return bool(yr and yr >= _MIN_CAPES_YEAR and len(normalize_ascii(ctx.target.title)) >= 12)

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        year = ctx.target.year_int
        if not year:
            return res

        index = self.cache.get_year_index(ctx, year)
        if index is None:
            return res

        match = index.search(
            ctx.target.title,
            authors=ctx.target.authors,
            ies_filter=str(ctx.source_cfg.get("ies_filter", "") or ""),
            min_similarity=float(ctx.source_cfg.get("min_title_similarity", 0.88)),
        )
        if match is None:
            return res

        res.meta.abstract = clean_abstract(match.abstract)
        res.meta.language = _map_language(match.language)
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
