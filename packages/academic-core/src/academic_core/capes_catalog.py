"""Shared CAPES Open Data Thesis & Dissertation Catalog streaming downloader, sanitizer, and dual-schema parser."""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import requests

from .text import clean_abstract, clean_text, normalize_ascii

logger = logging.getLogger(__name__)

CAPES_CKAN_SEARCH_URL = "https://dadosabertos.capes.gov.br/api/3/action/package_search"
MIN_CAPES_YEAR = 1987
_USP_PREFILTER_BYTES = (b"usp", b"sao paulo", b"s\xe3o paulo", b"paulo")


@dataclass(slots=True)
class CapesThesisRecord:
    """Normalized thesis/dissertation record extracted from either 1987-2012 or 2013+ CAPES CSV schemas."""

    year: int | None
    ies: str
    ies_acronym: str
    program: str
    knowledge_area: str
    student_name: str
    title: str
    degree_raw: str
    defense_date: str
    abstract: str
    keywords: str
    fulltext_url: str
    language: str
    page_count: int | None
    advisors: list[str]
    co_advisors: list[str]


def is_capes_thesis_catalog_package(pkg: dict[str, Any]) -> bool:
    """Return True strictly for CAPES BTD (Catálogo de Teses e Dissertações) datasets."""
    name = str(pkg.get("name") or "").lower()
    title = str(pkg.get("title") or "").lower()
    combined = f"{name} {title}"
    if any(
        bad in combined
        for bad in ("fomento", "custeio", "bolsista", "colsucup", "projeto-membro", "divulg", "producao")
    ):
        return False
    return (
        "btd" in combined
        or "catalogo-de-teses" in combined
        or ("tese" in combined and "dissert" in combined)
    )


def extract_capes_resource_year(res_name: str, res_url: str, *, max_year: int | None = None) -> int | None:
    """Extract the catalog year from CAPES resource filename/title without matching UUID digits."""
    upper = max_year if max_year is not None else date.today().year + 1
    filename = res_url.rsplit("/", 1)[-1].split("?", 1)[0]
    for candidate in (filename, res_name):
        if not candidate:
            continue
        for pattern in (
            r"(?:dados_|btd[-_]|_)((?:19|20)\d{2})(?:\.csv)?$",
            r"btd[-_]((?:19|20)\d{2})(?:[-_.]|$)",
            r"^((?:19|20)\d{2})$",
        ):
            if m := re.search(pattern, candidate.strip(), flags=re.IGNORECASE):
                yr = int(m.group(1))
                if MIN_CAPES_YEAR <= yr <= upper:
                    return yr
    return None


def discover_capes_catalog_urls(
    session: requests.Session,
    *,
    ckan_url: str = CAPES_CKAN_SEARCH_URL,
    timeout: tuple[float, float] | float = (5.0, 15.0),
    min_year: int = MIN_CAPES_YEAR,
) -> dict[int, str]:
    """Query CAPES CKAN API and return `{year: csv_url}` strictly for BTD thesis catalogs."""
    resp = session.get(
        ckan_url,
        params={"q": "catalogo-de-teses-e-dissertacoes", "rows": "25"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        resp.raise_for_status()
    payload = resp.json()
    urls: dict[int, str] = {}
    for pkg in (payload.get("result") or {}).get("results") or ():
        if not isinstance(pkg, dict) or not is_capes_thesis_catalog_package(pkg):
            continue
        for res in pkg.get("resources") or ():
            if not isinstance(res, dict):
                continue
            r_url = clean_text(res.get("url"))
            r_name = clean_text(res.get("name"))
            fmt = clean_text(res.get("format")).upper()
            if not r_url.startswith(("http://", "https://")):
                continue
            if fmt and fmt != "CSV" and not r_url.lower().split("?", 1)[0].endswith(".csv"):
                continue
            if not r_url.lower().split("?", 1)[0].endswith(".csv"):
                continue
            yr = extract_capes_resource_year(r_name, r_url)
            if yr and yr >= min_year:
                urls[yr] = r_url
    return dict(sorted(urls.items()))


def detect_file_encoding(path: Path) -> str:
    """Detect CSV encoding from the first 64 KB without scanning multi-MB files."""
    sample = path.read_bytes()[:65_536]
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            sample.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "latin-1"


def sniff_capes_csv_year(csv_path: Path) -> int | None:
    """Read the header + first data row of a CAPES CSV to determine its actual `AnoBase` / `AN_BASE`."""
    try:
        enc = detect_file_encoding(csv_path)
        with csv_path.open("r", encoding=enc, errors="replace", newline="") as fh:
            header = fh.readline()
            if not header:
                return None
            delim = ";" if header.count(";") >= header.count(",") else ","
            fh.seek(0)
            reader = csv.DictReader(fh, delimiter=delim)
            first = next(reader, None)
            if not first:
                return None
            norm_row = {str(k).strip().upper(): v for k, v in first.items() if k}
            raw_year = clean_text(norm_row.get("ANOBASE") or norm_row.get("AN_BASE"))
            if raw_year.isdigit():
                yr = int(raw_year)
                if MIN_CAPES_YEAR <= yr <= date.today().year + 1:
                    return yr
    except OSError:
        return None
    return None


def sanitize_local_capes_csv_files(capes_dir: Path) -> dict[str, str]:
    """Rename misnamed `capes_<year>.csv` files (e.g. UUID-matched `capes_2052.csv`) to their real `AnoBase`."""
    renamed: dict[str, str] = {}
    if not capes_dir.exists():
        return renamed
    for csv_path in sorted(capes_dir.glob("capes_*.csv")):
        m = re.search(r"capes_(\d{4})\.csv$", csv_path.name)
        if not m:
            continue
        file_year = int(m.group(1))
        actual_year = sniff_capes_csv_year(csv_path)
        if actual_year is not None and actual_year != file_year:
            target = capes_dir / f"capes_{actual_year}.csv"
            if not target.exists():
                os.replace(csv_path, target)
                renamed[csv_path.name] = target.name
    return renamed


def download_capes_year_csv_streaming(
    session: requests.Session,
    url: str,
    dest_path: Path,
    *,
    connect_timeout: float = 5.0,
    read_timeout: float = 20.0,
) -> Path | None:
    """Stream a CAPES CSV directly to disk with HTTP Range resume, bypassing `http_cache.sqlite`."""
    if dest_path.exists() and dest_path.stat().st_size > 1024:
        return dest_path

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(".csv.tmp")
    headers: dict[str, str] = {}
    existing_bytes = tmp_path.stat().st_size if tmp_path.exists() else 0
    if existing_bytes > 0:
        headers["Range"] = f"bytes={existing_bytes}-"

    with session.get(
        url,
        headers=headers,
        stream=True,
        timeout=(connect_timeout, read_timeout),
    ) as resp:
        if resp.status_code == 416 and existing_bytes > 1024:
            os.replace(tmp_path, dest_path)
            return dest_path
        if resp.status_code not in (200, 206):
            resp.raise_for_status()
        mode = "ab" if (resp.status_code == 206 and existing_bytes > 0) else "wb"
        with tmp_path.open(mode) as fh:
            for chunk in resp.iter_content(chunk_size=262_144):
                if chunk:
                    fh.write(chunk)

    if tmp_path.exists() and tmp_path.stat().st_size > 1024:
        os.replace(tmp_path, dest_path)
        return dest_path
    tmp_path.unlink(missing_ok=True)
    return None


def _parse_capes_dict_row(raw: dict[str, Any]) -> CapesThesisRecord | None:
    row = {str(k).strip().upper(): (v if v is not None else "") for k, v in raw.items() if k}
    ies = clean_text(row.get("NM_ENTIDADE_ENSINO") or row.get("NOMEIES") or row.get("SG_ENTIDADE_ENSINO") or row.get("SIGLAIES"))
    ies_sigla = clean_text(row.get("SG_ENTIDADE_ENSINO") or row.get("SIGLAIES"))
    program = clean_text(row.get("NM_PROGRAMA") or row.get("NOMEPROGRAMA") or row.get("NM_AREA_CONCENTRACAO"))
    area = clean_text(row.get("NM_AREA_CONHECIMENTO") or row.get("AREACONHECIMENTO") or row.get("AREAAVALIACAO"))
    title = clean_text(row.get("NM_PRODUCAO") or row.get("TITULOTESE") or row.get("TITULO_TESE"))
    student = clean_text(row.get("NM_DISCENTE") or row.get("AUTOR"))
    if not title or not student:
        return None

    advisors: list[str] = []
    for key in ("NM_ORIENTADOR", "ORIENTADOR_1", "ORIENTADOR_2", "ORIENTADOR_3", "ORIENTADOR_4"):
        val = clean_text(row.get(key))
        if val and val not in advisors:
            advisors.append(val)

    co_advisors: list[str] = []
    for key in ("NM_COORIENTADOR", "COORIENTADOR_1", "COORIENTADOR_2", "COORIENTADOR_3", "COORIENTADOR_4"):
        val = clean_text(row.get(key))
        if val and val not in co_advisors:
            co_advisors.append(val)

    yr_raw = clean_text(row.get("AN_BASE") or row.get("ANOBASE"))
    year = int(yr_raw) if yr_raw.isdigit() else None
    pages_raw = clean_text(row.get("NR_PAGINAS") or row.get("NUMEROPAGINAS"))
    pages = int(pages_raw) if pages_raw.isdigit() and int(pages_raw) > 0 else None

    return CapesThesisRecord(
        year=year,
        ies=ies,
        ies_acronym=ies_sigla,
        program=program,
        knowledge_area=area,
        student_name=student,
        title=title,
        degree_raw=clean_text(row.get("NM_GRAU_ACADEMICO") or row.get("NIVEL") or row.get("NM_SUBTIPO_PRODUCAO")),
        defense_date=clean_text(row.get("DT_TITULACAO") or row.get("DATADEFESA")),
        abstract=clean_abstract(row.get("DS_RESUMO") or row.get("RESUMOTESE")) or "",
        keywords=clean_text(row.get("DS_PALAVRA_CHAVE") or row.get("PALAVRASCHAVE")),
        fulltext_url=clean_text(row.get("DS_URL_TEXTO_COMPLETO") or row.get("URLTEXTOCOMPLETO")),
        language=clean_text(row.get("NM_IDIOMA") or row.get("IDIOMA")),
        page_count=pages,
        advisors=advisors,
        co_advisors=co_advisors,
    )


def _is_usp_record(rec: CapesThesisRecord) -> bool:
    combined = normalize_ascii(f"{rec.ies_acronym} {rec.ies}")
    return "usp" in combined.split() or "universidade de sao paulo" in combined


def iter_usp_capes_csv(csv_path: Path) -> Iterator[CapesThesisRecord]:
    """Stream-parse a national CAPES CSV, pre-filtering raw lines to USP before `DictReader`."""
    enc = detect_file_encoding(csv_path)
    with csv_path.open("rb") as bfh:
        header_bytes = bfh.readline()
        if not header_bytes:
            return
        header_text = header_bytes.decode(enc, errors="replace")
        delim = ";" if header_text.count(";") >= header_text.count(",") else ","
        buf = io.StringIO()
        buf.write(header_text)
        for raw_line in bfh:
            low = raw_line.lower()
            if b"usp" in low or b"sao paulo" in low or b"paulo" in low:
                buf.write(raw_line.decode(enc, errors="replace"))
        buf.seek(0)
        for raw_row in csv.DictReader(buf, delimiter=delim):
            if (rec := _parse_capes_dict_row(raw_row)) and _is_usp_record(rec):
                yield rec


def iter_capes_csv_text(csv_text: str) -> Iterator[CapesThesisRecord]:
    """Parse an in-memory CAPES CSV payload (supporting both 1987-2012 and 2013+ schemas)."""
    if not csv_text or not csv_text.strip():
        return
    sample = csv_text[:4096]
    delim = ";" if sample.count(";") >= sample.count(",") else ","
    for raw_row in csv.DictReader(io.StringIO(csv_text), delimiter=delim):
        if rec := _parse_capes_dict_row(raw_row):
            yield rec


def ensure_usp_filtered_cache(csv_path: Path, year: int) -> Path:
    """Build or reuse a compact JSONL file containing only USP rows from a national CAPES CSV."""
    cache_dir = csv_path.parent / "usp_filtered"
    cache_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = cache_dir / f"capes_usp_{year}.jsonl"
    if jsonl_path.exists() and jsonl_path.stat().st_mtime >= csv_path.stat().st_mtime:
        return jsonl_path

    tmp_path = jsonl_path.with_suffix(".jsonl.tmp")
    with tmp_path.open("w", encoding="utf-8") as out:
        for rec in iter_usp_capes_csv(csv_path):
            out.write(
                json.dumps(
                    {
                        "year": rec.year,
                        "ies": rec.ies,
                        "ies_acronym": rec.ies_acronym,
                        "program": rec.program,
                        "knowledge_area": rec.knowledge_area,
                        "student_name": rec.student_name,
                        "title": rec.title,
                        "degree_raw": rec.degree_raw,
                        "defense_date": rec.defense_date,
                        "abstract": rec.abstract,
                        "keywords": rec.keywords,
                        "fulltext_url": rec.fulltext_url,
                        "language": rec.language,
                        "page_count": rec.page_count,
                        "advisors": rec.advisors,
                        "co_advisors": rec.co_advisors,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    os.replace(tmp_path, jsonl_path)
    return jsonl_path


def load_usp_capes_records(capes_dir: Path, year: int) -> list[CapesThesisRecord]:
    """Load USP thesis records for `year` from compact JSONL cache (building it from CSV if needed)."""
    jsonl_path = capes_dir / "usp_filtered" / f"capes_usp_{year}.jsonl"
    csv_path = capes_dir / f"capes_{year}.csv"
    if csv_path.exists() and (
        (not jsonl_path.exists() and csv_path.stat().st_size > 1024)
        or (jsonl_path.exists() and csv_path.stat().st_mtime > jsonl_path.stat().st_mtime)
    ):
        jsonl_path = ensure_usp_filtered_cache(csv_path, year)

    if not jsonl_path.exists():
        return []

    records: list[CapesThesisRecord] = []
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            d = json.loads(line)
            records.append(
                CapesThesisRecord(
                    year=d.get("year"),
                    ies=d.get("ies") or "",
                    ies_acronym=d.get("ies_acronym") or "",
                    program=d.get("program") or "",
                    knowledge_area=d.get("knowledge_area") or "",
                    student_name=d.get("student_name") or "",
                    title=d.get("title") or "",
                    degree_raw=d.get("degree_raw") or "",
                    defense_date=d.get("defense_date") or "",
                    abstract=d.get("abstract") or "",
                    keywords=d.get("keywords") or "",
                    fulltext_url=d.get("fulltext_url") or "",
                    language=d.get("language") or "",
                    page_count=d.get("page_count"),
                    advisors=list(d.get("advisors") or ()),
                    co_advisors=list(d.get("co_advisors") or ()),
                )
            )
    return records
