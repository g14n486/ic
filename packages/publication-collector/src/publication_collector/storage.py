"""DOI-based raw publication file naming and storage (`raw/<year>/<category>/<doi>.<ext>`)."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from academic_core.text import clean_doi

_CATEGORY_FOLDER_MAP: dict[str, str] = {
    "journal-article": "article",
    "article": "article",
    "review": "article",
    "white-paper": "white_paper",
    "working-paper": "working_paper",
    "preprint": "working_paper",
    "conference-paper": "conference_paper",
    "conference-abstract": "conference_paper",
    "news-and-bulletin": "news_and_bulletin",
    "repository-paper": "repository_paper",
    "book": "book",
    "book-chapter": "book_chapter",
    "thesis-dissertation": "thesis_dissertation",
    "dissertation": "thesis_dissertation",
    "editorial-and-review": "editorial_and_review",
    "editorial": "editorial_and_review",
    "book-review": "editorial_and_review",
    "dataset-and-software": "dataset_and_software",
    "dataset": "dataset_and_software",
    "software": "dataset_and_software",
}

_EXT_MAP: dict[str, str] = {
    "pdf": ".pdf",
    "html": ".html",
    "xml": ".xml",
    "txt": ".txt",
    "json": ".json",
    "binary": ".bin",
    "unknown": ".bin",
}


def normalize_category_folder(publication_category: str | None, work_type: str | None = None) -> str:
    for candidate in (publication_category, work_type):
        key = (candidate or "").strip().lower()
        if not key or key in ("other", "unknown", "none"):
            continue
        if key in _CATEGORY_FOLDER_MAP:
            return _CATEGORY_FOLDER_MAP[key]
        slug = re.sub(r"[^a-z0-9]+", "_", key).strip("_")
        if slug:
            return slug
    return "unknown"


def make_doi_filename_stem(
    doi: str | None,
    *,
    openalex_id: str | None = None,
    publication_id: int | None = None,
) -> str:
    if cleaned := clean_doi(doi):
        safe = re.sub(r"[^A-Za-z0-9.\-_]+", "_", cleaned).strip("_")
        if safe:
            return safe[:180]
    if openalex_id and (wid := openalex_id.rstrip("/").split("/")[-1]):
        return wid
    return f"pub_{publication_id:05d}" if publication_id is not None else "pub_unknown"


def save_raw_publication(
    *,
    publication_id: int,
    doi: str | None,
    openalex_id: str | None,
    year_folder: str,
    publication_category: str | None,
    work_type: str | None = None,
    detected_format: str,
    raw_bytes: bytes,
    staging_path: Path | None = None,
    raw_cache_dir: Path,
    save_raw: bool = True,
) -> Path | None:
    has_staging = staging_path is not None and staging_path.exists()
    if not save_raw or (not raw_bytes and not has_staging):
        if has_staging and staging_path is not None:
            staging_path.unlink(missing_ok=True)
        return None
    stem = make_doi_filename_stem(doi, openalex_id=openalex_id, publication_id=publication_id)
    ext = _EXT_MAP.get(detected_format, ".bin")
    folder = normalize_category_folder(publication_category, work_type)
    target_dir = raw_cache_dir / (year_folder or "unknown_year") / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{stem}{ext}"
    if has_staging and staging_path is not None:
        try:
            os.replace(staging_path, target)
        except OSError:
            shutil.move(str(staging_path), str(target))
        return target
    target.write_bytes(raw_bytes)
    return target
