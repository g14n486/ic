"""SQLite repository for selecting target publications and persisting download outcomes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from academic_core.config import FacultyOverrides
from academic_core.db import ensure_schema, open_sqlite, utc_now_iso
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import (
    clean_doi,
    clean_text,
    merge_nested_dicts,
    names_match_compatible,
    normalize_name,
    normalize_semicolon_names,
    parse_semicolon_or_json_list,
)

from .config import PublicationFilters
from .models import DownloadResult, PublicationTarget, classify_download_method


def _parse_kv_pairs(raw: str | None) -> dict[str, str]:
    pairs: dict[str, str] = {}
    if not raw:
        return pairs
    for chunk in raw.split(";"):
        if "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        key, val = clean_text(k), clean_text(v)
        if key and val:
            pairs[key] = val
    return pairs


def _merge_metadata_sources(
    existing_raw: str | None,
    incoming_dict: dict[str, Any],
    *,
    is_downloaded: bool,
) -> str | None:
    if not existing_raw and not incoming_dict:
        return None
    merged = _parse_kv_pairs(existing_raw)

    for key in ("abstract", "language", "is_oa", "oa_status", "title_extracted"):
        if not merged.get(key) and incoming_dict.get(key):
            merged[key] = str(incoming_dict[key])
    if incoming_dict.get("download") and (is_downloaded or not merged.get("download")):
        merged["download"] = str(incoming_dict["download"])

    for list_key in ("biblio", "sources_hit"):
        combined = [v.strip() for v in merged.get(list_key, "").split(",") if v.strip()]
        for val in incoming_dict.get(list_key) or ():
            if isinstance(val, str) and val and val not in combined:
                combined.append(val)
        if combined:
            merged[list_key] = ",".join(combined)

    return "; ".join(f"{k}={merged[k]}" for k in sorted(merged) if merged[k]) or None


def _cache_publication_metadata_json(
    cache_dir: Path | None,
    publication_id: int,
    biblio: dict[str, Any],
    provenance: dict[str, Any],
) -> None:
    if cache_dir is None or (not biblio and not provenance):
        return
    meta_dir = cache_dir / "metadata"
    meta_dir.mkdir(parents=True, exist_ok=True)
    meta_path = meta_dir / f"{publication_id}.json"
    existing: dict[str, Any] = {}
    if meta_path.exists():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}

    merged_biblio = merge_nested_dicts(existing.get("biblio"), biblio)
    existing_prov = existing.get("provenance") if isinstance(existing.get("provenance"), dict) else {}
    merged_prov = merge_nested_dicts(existing_prov, provenance)
    payload = {"publication_id": publication_id, "biblio": merged_biblio, "provenance": merged_prov}
    meta_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


class PublicationRepository:
    """Reads queued publications and persists download outcomes non-destructively."""

    def __init__(
        self,
        db_path: Path,
        *,
        overrides: FacultyOverrides | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.db_path = db_path
        self.overrides = overrides or FacultyOverrides()
        self.cache_dir = cache_dir
        if not db_path.exists():
            raise FileNotFoundError(
                f"Unified SQLite database not found at '{db_path}'. Run 'collect-faculty' first."
            )
        ensure_schema(db_path)

    def _resolve_matching_faculty_ids(self, conn: Any, query_name: str) -> list[int]:
        raw_norm = normalize_name(query_name)
        canon_norm = self.overrides.canonicalize_name(query_name)
        if not raw_norm and not canon_norm:
            return []

        matched_ids: list[int] = []
        for row in conn.execute(
            "SELECT id, full_name, normalized_name, display_name_alternatives FROM faculty"
        ).fetchall():
            candidates = [row["normalized_name"] or "", row["full_name"] or ""]
            candidates.extend(parse_semicolon_or_json_list(row["display_name_alternatives"]))
            is_match = any(
                (raw_norm and raw_norm in normalize_name(c))
                or (canon_norm and canon_norm in normalize_name(c))
                or names_match_compatible(query_name, c)
                for c in candidates
                if c
            )
            if is_match:
                matched_ids.append(int(row["id"]))
        return matched_ids

    def select_targets(self, filters: PublicationFilters) -> list[PublicationTarget]:
        query = """
            SELECT
                p.id AS publication_id, p.openalex_work_id AS external_id, p.doi, p.title,
                p.publication_date, p.work_type, p.publication_category, p.venue, p.language,
                p.authors, p.fea_authors, p.source_url AS publication_url, p.download_status,
                f.full_name AS faculty_name
            FROM publications p
            LEFT JOIN faculty f ON f.id = p.faculty_id
            WHERE 1=1
        """
        params: list[Any] = []
        if filters.departamento_contains:
            query += " AND LOWER(COALESCE(f.departamento, '')) LIKE ?"
            params.append(f"%{filters.departamento_contains.lower()}%")
        with open_sqlite(self.db_path) as conn:
            if filters.faculty_name_contains:
                pat_raw = f"%{filters.faculty_name_contains.lower()}%"
                pat_norm = f"%{self.overrides.canonicalize_name(filters.faculty_name_contains)}%"
                matched_ids = self._resolve_matching_faculty_ids(conn, filters.faculty_name_contains)
                clauses = [
                    "LOWER(COALESCE(f.full_name, '')) LIKE ?",
                    "LOWER(COALESCE(p.fea_authors, '')) LIKE ?",
                    "LOWER(COALESCE(p.fea_authors_normalized, '')) LIKE ?",
                    "LOWER(COALESCE(p.authors, '')) LIKE ?",
                ]
                params.extend([pat_raw, pat_raw, pat_norm, pat_raw])
                if matched_ids:
                    id_placeholders = ",".join("?" for _ in matched_ids)
                    clauses.append(f"p.faculty_id IN ({id_placeholders})")
                    params.extend(matched_ids)
                query += " AND (" + " OR ".join(clauses) + ")"
            if filters.min_year > 0:
                query += " AND CAST(SUBSTR(COALESCE(p.publication_date, ''), 1, 4) AS INTEGER) >= ?"
                params.append(filters.min_year)
            if filters.max_year < 9999:
                query += " AND CAST(SUBSTR(COALESCE(p.publication_date, '9999'), 1, 4) AS INTEGER) <= ?"
                params.append(filters.max_year)
            if filters.only_with_doi:
                query += " AND p.doi IS NOT NULL AND TRIM(p.doi) != '' AND INSTR(p.doi, '/') > 0"
            if filters.doi_filter:
                cleaned = clean_doi(filters.doi_filter) or filters.doi_filter.strip()
                query += " AND LOWER(COALESCE(p.doi, '')) LIKE ?"
                params.append(f"%{cleaned.lower()}%")
            if filters.publication_categories:
                placeholders = ",".join("?" for _ in filters.publication_categories)
                query += f" AND LOWER(COALESCE(p.publication_category, '')) IN ({placeholders})"
                params.extend(c.lower() for c in filters.publication_categories)
            if filters.corpus_roles:
                role_clauses: list[str] = []
                for raw_role in filters.corpus_roles:
                    role = raw_role.strip().lower()
                    if role == "faculty":
                        role_clauses.append("COALESCE(p.is_faculty_work, 0) = 1")
                    elif role in ("fea_student_thesis", "student_thesis"):
                        role_clauses.append(
                            "EXISTS (SELECT 1 FROM mentorship_links ml WHERE ml.publication_id = p.id AND ml.relation_type = 'student_thesis')"
                        )
                    elif role in ("fea_student_paper", "student_paper"):
                        role_clauses.append(
                            "EXISTS (SELECT 1 FROM mentorship_links ml WHERE ml.publication_id = p.id AND ml.relation_type = 'student_paper')"
                        )
                if role_clauses:
                    query += " AND (" + " OR ".join(role_clauses) + ")"

            ml_clauses: list[str] = []
            ml_params: list[Any] = []
            if filters.degree_levels:
                placeholders = ",".join("?" for _ in filters.degree_levels)
                ml_clauses.append(f"LOWER(COALESCE(ml.degree_level, '')) IN ({placeholders})")
                ml_params.extend(d.lower() for d in filters.degree_levels)
            if filters.student_department_contains:
                ml_clauses.append("LOWER(COALESCE(ml.student_department, '')) LIKE ?")
                ml_params.append(f"%{filters.student_department_contains.lower()}%")
            if filters.mentor_name_contains:
                ml_clauses.append("LOWER(COALESCE(ml.mentor_name, '')) LIKE ?")
                ml_params.append(f"%{filters.mentor_name_contains.lower()}%")
            if ml_clauses:
                query += " AND EXISTS (SELECT 1 FROM mentorship_links ml WHERE ml.publication_id = p.id AND " + " AND ".join(ml_clauses) + ")"
                params.extend(ml_params)

            if filters.min_consistency_score is not None:
                query += " AND COALESCE(p.consistency_score, 0.0) >= ?"
                params.append(float(filters.min_consistency_score))
            if filters.only_metadata_only:
                query += " AND p.download_status = 'metadata_only'"
            if filters.only_missing:
                query += " AND p.download_status != 'downloaded'"

            query += " ORDER BY COALESCE(p.publication_date, '') DESC, p.id ASC"
            if filters.max_publications > 0:
                query += " LIMIT ?"
                params.append(filters.max_publications)

            rows = conn.execute(query, params).fetchall()

        return [
            PublicationTarget(
                publication_id=int(r["publication_id"]),
                title=r["title"] or "",
                doi=r["doi"],
                external_id=r["external_id"],
                publication_date=r["publication_date"],
                work_type=r["work_type"],
                publication_category=r["publication_category"],
                venue=r["venue"],
                language=r["language"],
                authors=r["authors"] or r["fea_authors"] or r["faculty_name"],
                publication_url=r["publication_url"],
            )
            for r in rows
        ]

    def save_outcome(
        self,
        target: PublicationTarget,
        result: DownloadResult,
        *,
        raw_path: Path | None,
        mark_final: bool = True,
    ) -> None:
        now = utc_now_iso()
        is_downloaded = result.success
        final_without_rate_limit = mark_final and not result.rate_limited
        meta = result.meta
        provenance = meta.to_provenance_dict(download_source=result.download_source if is_downloaded else None)
        status_val = "downloaded" if is_downloaded else ("metadata_only" if final_without_rate_limit else "pending")
        fmt_val = result.detected_format if is_downloaded else ("metadata_only" if final_without_rate_limit else None)
        method_val = (
            result.download_method or classify_download_method(result.attempts, is_downloaded)
            if (is_downloaded or final_without_rate_limit)
            else None
        )

        with open_sqlite(self.db_path) as conn:
            cur = conn.execute(
                """
                SELECT p.faculty_id, p.doi, p.fea_authors, p.fea_authors_normalized,
                       p.title_extracted, p.language, p.is_oa, p.oa_status, p.abstract,
                       p.volume, p.issue, p.first_page, p.last_page,
                       p.source_url, p.publication_date,
                       p.final_url, p.raw_file_path, p.sha256, p.file_size_bytes,
                       p.abstract_source, p.download_source, p.metadata_sources,
                       f.full_name AS faculty_full_name, f.normalized_name AS faculty_normalized_name,
                       f.consistency_score AS faculty_consistency_score
                FROM publications p
                LEFT JOIN faculty f ON f.id = p.faculty_id
                WHERE p.id = ?
                """,
                (target.publication_id,),
            ).fetchone()

            existing_fea = (cur["fea_authors"] or "").strip() if cur else ""
            final_fea = existing_fea or ((cur["faculty_full_name"] or "").strip() if cur else "") or None
            existing_fea_norm = (cur["fea_authors_normalized"] or "").strip() if cur else ""
            final_fea_norm = (
                existing_fea_norm
                or normalize_semicolon_names(final_fea)
                or ((cur["faculty_normalized_name"] or "").strip() if cur else "")
                or None
            )

            existing_abs = (cur["abstract"] or "").strip() if cur else ""
            incoming_abs = (meta.abstract or "").strip()
            final_abs = existing_abs or incoming_abs or None
            final_abs_src = (
                ((cur["abstract_source"] or "").strip() or meta.abstract_source)
                if existing_abs
                else (meta.abstract_source if incoming_abs else ((cur["abstract_source"] or "").strip() or None if cur else None))
            )

            _cache_publication_metadata_json(self.cache_dir, target.publication_id, meta.biblio, provenance)
            vol = ((cur["volume"] or "").strip() if cur else "") or clean_text(meta.biblio.get("volume")) or None
            iss = ((cur["issue"] or "").strip() if cur else "") or clean_text(meta.biblio.get("issue")) or None
            fp = ((cur["first_page"] or "").strip() if cur else "") or clean_text(meta.biblio.get("first_page")) or None
            lp = ((cur["last_page"] or "").strip() if cur else "") or clean_text(meta.biblio.get("last_page")) or None
            final_url = (
                result.final_url
                if is_downloaded and result.final_url
                else ((cur["final_url"] or "").strip() if cur else "") or result.final_url
            )
            dl_source = (
                result.download_source
                if is_downloaded and result.download_source
                else ((cur["download_source"] or "").strip() or None if cur else None) or (result.download_source if is_downloaded else None)
            )

            flags: list[str] = []
            doi_val = (target.doi or (cur["doi"] if cur else None) or "").strip()
            has_doi = bool(doi_val and "/" in doi_val)
            if not has_doi:
                flags.append("no_doi")
            used_scraper = (method_val or "").lower() in ("web_scraper", "web_scraper_curl_cffi", "playwright") or (dl_source or "").lower() in ("web_scraper", "playwright")
            if used_scraper:
                flags.append("fallback_scraper")
            title_match_only = bool(dl_source in ("usp_bdpi", "capes", "semantic_scholar") and not has_doi)
            if title_match_only:
                flags.append("title_match_only")
            fac_score = float(cur["faculty_consistency_score"]) if (cur and cur["faculty_consistency_score"] is not None) else None
            if fac_score is not None and fac_score < 0.0:
                flags.append("possible_false_positive_author")

            src_url = ((cur["source_url"] if cur else None) or target.publication_url or "").lower()
            pub_consistency_score = compute_publication_consistency_score(
                has_doi=has_doi,
                has_institutional_handle=("usp.br" in src_url),
                faculty_consistency_score=fac_score,
                authoritative_source=not used_scraper,
                used_fallback_scraper=used_scraper,
                title_match_only=title_match_only,
                missing_date=not bool((target.publication_date or (cur["publication_date"] if cur else None) or "").strip()),
            )

            conn.execute(
                """
                UPDATE publications SET
                    fea_authors = :fea_authors,
                    fea_authors_normalized = :fea_authors_normalized,
                    language = :language,
                    is_oa = :is_oa,
                    oa_status = :oa_status,
                    abstract = :abstract,
                    abstract_source = :abstract_source,
                    volume = :volume,
                    issue = :issue,
                    first_page = :first_page,
                    last_page = :last_page,
                    metadata_sources = :metadata_sources,
                    final_url = :final_url,
                    download_status = :download_status,
                    download_method = :download_method,
                    download_source = :download_source,
                    detected_format = :detected_format,
                    http_status = :http_status,
                    content_type = :content_type,
                    error_message = :error_message,
                    raw_file_path = :raw_file_path,
                    sha256 = :sha256,
                    file_size_bytes = :file_size_bytes,
                    consistency_score = :consistency_score,
                    quality_flags = :quality_flags,
                    updated_at = :updated_at
                WHERE id = :publication_id
                """,
                {
                    "publication_id": target.publication_id,
                    "fea_authors": final_fea,
                    "fea_authors_normalized": final_fea_norm,
                    "language": ((cur["language"] or "").strip() if cur else "") or (meta.language or "").strip() or target.language or "pt",
                    "is_oa": cur["is_oa"] if (cur and cur["is_oa"] is not None) else (int(meta.is_oa) if meta.is_oa is not None else None),
                    "oa_status": ((cur["oa_status"] or "").strip() if cur else "") or meta.oa_status,
                    "abstract": final_abs,
                    "abstract_source": final_abs_src,
                    "volume": vol,
                    "issue": iss,
                    "first_page": fp,
                    "last_page": lp,
                    "metadata_sources": _merge_metadata_sources(
                        cur["metadata_sources"] if cur else None, provenance, is_downloaded=is_downloaded
                    ),
                    "final_url": final_url,
                    "download_status": status_val,
                    "download_method": method_val,
                    "download_source": dl_source,
                    "detected_format": fmt_val,
                    "http_status": None if result.rate_limited else result.status_code,
                    "content_type": result.content_type,
                    "error_message": (result.error if (final_without_rate_limit or is_downloaded) else None),
                    "raw_file_path": str(raw_path) if raw_path else (cur["raw_file_path"] if (cur and not is_downloaded) else None),
                    "sha256": result.sha256 or (cur["sha256"] if (cur and not is_downloaded) else None),
                    "file_size_bytes": len(result.raw_bytes) if result.raw_bytes else (cur["file_size_bytes"] if (cur and not is_downloaded) else 0),
                    "consistency_score": pub_consistency_score,
                    "quality_flags": "; ".join(flags) if flags else None,
                    "updated_at": now,
                },
            )

    def summary_stats(self) -> dict[str, Any]:
        queries = {
            "by_status": ("SELECT download_status, COUNT(*) FROM publications GROUP BY download_status", "pending"),
            "by_method": ("SELECT download_method, COUNT(*) FROM publications GROUP BY download_method", "pending"),
            "by_download_source": ("SELECT download_source, COUNT(*) FROM publications GROUP BY download_source", "none"),
            "by_abstract_source": ("SELECT abstract_source, COUNT(*) FROM publications GROUP BY abstract_source", "none"),
            "by_format": ("SELECT detected_format, COUNT(*) FROM publications GROUP BY detected_format", "pending"),
        }
        with open_sqlite(self.db_path) as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM publications").fetchone()[0])
            stats: dict[str, Any] = {"total_publications": total}
            for key, (sql, default_label) in queries.items():
                stats[key] = {row[0] or default_label: int(row[1]) for row in conn.execute(sql).fetchall()}
        return stats
