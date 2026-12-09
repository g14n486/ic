"""SQLite repository for selecting target works and persisting retrieval outcomes."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from academic_core.collection_tracking import CollectionRunTracker, TaskOutcome
from academic_core.config import FacultyOverrides
from academic_core.db import ensure_schema, open_sqlite, sqlite_unit_of_work, utc_now_iso
from academic_core.domain_mappings import (
    KNOWN_SOURCE_SYSTEMS,
    map_category_to_work_type,
    normalize_degree_level_code,
    normalize_not_collected_reason,
    normalize_source_system_code,
)
from academic_core.person_resolution import resolve_or_create_venue
from academic_core.provenance import (
    merge_consolidated_terms,
    normalize_openalex_work_ref,
    record_source_evidence,
)
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import (
    clean_doi,
    clean_text,
    extract_publication_year,
    merge_nested_dicts,
    normalize_ascii,
    normalize_external_id,
    normalize_name,
    to_precision_date,
)

from .config import PublicationFilters
from .models import DownloadResult, PublicationTarget, classify_download_method

_JEL_RE = re.compile(r"^[A-Z](?:[0-9]{1,2})?$")
_OA_STATUS_VALID = frozenset({"gold", "green", "hybrid", "bronze", "diamond", "closed", "unknown"})
_FILE_FORMAT_VALID = frozenset({"pdf", "xml", "html", "txt"})
_RETRIEVAL_METHOD_VALID = frozenset({
    "api",
    "api_curl_cffi",
    "web_scraper",
    "web_scraper_curl_cffi",
    "doi_negotiation",
    "playwright",
})


def _safe_source_code(raw: str | None, *, fallback: str = "crossref") -> str:
    candidate = normalize_source_system_code(raw, fallback=fallback)
    if candidate == "api" or candidate not in KNOWN_SOURCE_SYSTEMS:
        return fallback
    return candidate


def _safe_reason_code(raw: str | None) -> str:
    return normalize_not_collected_reason(raw, fallback="http_error")


def _safe_language_code(raw: str | None) -> str | None:
    cleaned = clean_text(raw).lower()
    if len(cleaned) in (2, 3) and cleaned.isalpha():
        return cleaned
    return None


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
    """Reads queued works and persists full-text files, metadata, provenance, and `collection_tasks`."""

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

    def _resolve_matching_person_ids(self, conn: sqlite3.Connection, query_name: str) -> list[int]:
        raw_norm = normalize_name(query_name)
        canon_norm = self.overrides.canonicalize_name(query_name)
        pats = {p for p in (raw_norm, canon_norm) if p}
        if not pats:
            return []
        ids: set[int] = set()
        raw_low = query_name.strip().lower()
        for pat in pats:
            for row in conn.execute(
                """
                SELECT DISTINCT person_id
                FROM person_aliases
                WHERE normalized_name LIKE ? OR LOWER(raw_name) LIKE ?
                """,
                (f"%{pat}%", f"%{raw_low}%"),
            ).fetchall():
                ids.add(int(row[0]))
        return sorted(ids)

    def _build_select_targets_query(
        self,
        conn: sqlite3.Connection,
        filters: PublicationFilters,
    ) -> tuple[str, list[Any]]:
        query = """
            WITH work_authors_agg AS (
                SELECT wc.work_id,
                       GROUP_CONCAT(wc.raw_person_name, '; ') AS authors
                FROM work_contributions wc
                WHERE wc.role = 'author'
                GROUP BY wc.work_id
            )
            SELECT
                w.work_id AS publication_id,
                w.title,
                w.publication_date,
                w.work_type,
                w.language,
                w.source_url AS publication_url,
                w.oa_status,
                v.name AS venue,
                w.doi,
                w.openalex_id AS openalex_work_id,
                w.pmcid,
                waa.authors
            FROM works w
            LEFT JOIN venues v ON v.venue_id = w.venue_id
            LEFT JOIN work_authors_agg waa ON waa.work_id = w.work_id
            WHERE 1 = 1
        """
        params: list[Any] = []

        if filters.departamento_contains:
            pat = f"%{filters.departamento_contains.strip().lower()}%"
            query += """
                AND w.work_id IN (
                    SELECT DISTINCT wc.work_id
                    FROM work_contributions wc
                    JOIN persons p ON p.person_id = wc.person_id
                    LEFT JOIN person_affiliations pa ON pa.person_id = p.person_id
                    WHERE LOWER(COALESCE(p.department, '')) LIKE ?
                       OR LOWER(COALESCE(p.department_code, '')) LIKE ?
                       OR LOWER(COALESCE(pa.organization_name, '')) LIKE ?
                       OR LOWER(COALESCE(pa.department_code, '')) LIKE ?
                )
            """
            params.extend([pat, pat, pat, pat])

        if filters.faculty_name_contains:
            pat_raw = f"%{filters.faculty_name_contains.strip().lower()}%"
            matched_ids = self._resolve_matching_person_ids(conn, filters.faculty_name_contains)
            clauses = [
                """
                w.work_id IN (
                    SELECT wc.work_id FROM work_contributions wc
                    WHERE LOWER(wc.raw_person_name) LIKE ?
                )
                """
            ]
            params.append(pat_raw)
            if matched_ids:
                ph = ",".join("?" for _ in matched_ids)
                clauses.append(
                    f"w.work_id IN (SELECT wc.work_id FROM work_contributions wc WHERE wc.person_id IN ({ph}))"
                )
                params.extend(matched_ids)
            query += " AND (" + " OR ".join(clauses) + ")"

        if filters.min_year > 0:
            query += " AND w.publication_year IS NOT NULL AND w.publication_year >= ?"
            params.append(filters.min_year)
        if filters.max_year < 9999:
            query += " AND w.publication_year IS NOT NULL AND w.publication_year <= ?"
            params.append(filters.max_year)
        if filters.only_with_doi:
            query += " AND w.doi IS NOT NULL AND TRIM(w.doi) != ''"
        if filters.doi_filter:
            cleaned = (clean_doi(filters.doi_filter) or filters.doi_filter.strip()).lower()
            query += " AND LOWER(COALESCE(w.doi, '')) LIKE ?"
            params.append(f"%{cleaned}%")

        if filters.publication_categories:
            mapped_types = {
                map_category_to_work_type(c)
                for c in filters.publication_categories
                if c.strip()
            }
            if mapped_types:
                ph = ",".join("?" for _ in mapped_types)
                query += f" AND w.work_type IN ({ph})"
                params.extend(sorted(mapped_types))

        if filters.corpus_roles:
            role_clauses: list[str] = []
            for raw_role in filters.corpus_roles:
                role = raw_role.strip().lower()
                if role == "faculty":
                    role_clauses.append("w.is_faculty_work = 1")
                elif role in ("fea_student_thesis", "student_thesis"):
                    role_clauses.append("w.work_type = 'thesis'")
                elif role in ("fea_student_paper", "student_paper"):
                    role_clauses.append(
                        """
                        w.work_id IN (
                            SELECT later.work_id
                            FROM works t
                            JOIN work_contributions sa
                              ON sa.work_id = t.work_id AND sa.role = 'author' AND sa.person_id IS NOT NULL
                            JOIN work_contributions later
                              ON later.person_id = sa.person_id AND later.work_id <> t.work_id
                            WHERE t.work_type = 'thesis'
                        )
                        """
                    )
            if role_clauses:
                query += " AND (" + " OR ".join(role_clauses) + ")"

        if filters.degree_levels:
            mapped_deg = [normalize_degree_level_code(d) for d in filters.degree_levels if d.strip()]
            if mapped_deg:
                ph = ",".join("?" for _ in mapped_deg)
                query += f" AND w.work_type = 'thesis' AND w.degree_level IN ({ph})"
                params.extend(mapped_deg)

        if filters.student_department_contains:
            pat = f"%{filters.student_department_contains.strip().lower()}%"
            query += " AND LOWER(COALESCE(w.program_name, '')) LIKE ?"
            params.append(pat)

        if filters.mentor_name_contains:
            pat = f"%{filters.mentor_name_contains.strip().lower()}%"
            query += """
                AND w.work_id IN (
                    SELECT DISTINCT wc.work_id
                    FROM work_contributions wc
                    LEFT JOIN person_aliases pa ON pa.person_id = wc.person_id
                    WHERE wc.role IN ('advisor', 'co_advisor')
                      AND (LOWER(wc.raw_person_name) LIKE ? OR LOWER(COALESCE(pa.raw_name, '')) LIKE ?)
                )
            """
            params.extend([pat, pat])

        if filters.min_consistency_score is not None:
            query += " AND w.consistency_score >= ?"
            params.append(float(filters.min_consistency_score))

        if filters.only_not_collected:
            query += " AND w.retrieval_status = 'not_collected'"
        elif filters.only_metadata_only:
            query += " AND w.retrieval_status = 'metadata_only'"
        elif filters.only_missing:
            query += " AND w.retrieval_status != 'downloaded'"

        query += """
            ORDER BY
                CASE WHEN w.oa_status IN ('gold', 'green', 'hybrid', 'diamond') THEN 0 ELSE 1 END ASC,
                CASE WHEN w.doi IS NOT NULL THEN 0 ELSE 1 END ASC,
                CASE WHEN w.openalex_id IS NOT NULL THEN 0 ELSE 1 END ASC,
                COALESCE(w.publication_date, '') DESC,
                w.work_id ASC
        """
        if filters.max_publications > 0:
            query += " LIMIT ?"
            params.append(filters.max_publications)

        return query, params

    def select_targets(self, filters: PublicationFilters) -> list[PublicationTarget]:
        with sqlite_unit_of_work(self.db_path) as conn:
            query, params = self._build_select_targets_query(conn, filters)
            rows = conn.execute(query, params).fetchall()

        return [
            PublicationTarget(
                publication_id=int(r["publication_id"]),
                title=r["title"] or "",
                doi=r["doi"],
                external_id=r["openalex_work_id"],
                publication_date=r["publication_date"],
                work_type=r["work_type"],
                publication_category="thesis-dissertation" if r["work_type"] == "thesis" else r["work_type"],
                venue=r["venue"],
                language=r["language"],
                authors=r["authors"],
                publication_url=r["publication_url"],
                pmcid=r["pmcid"],
            )
            for r in rows
        ]

    @staticmethod
    def _persist_enrichment(
        conn: sqlite3.Connection,
        work_id: int,
        target: PublicationTarget,
        meta: Any,
        source_code: str,
        now_iso: str,
    ) -> None:
        cur = conn.execute("SELECT * FROM works WHERE work_id = ?", (work_id,)).fetchone()
        if not cur:
            return

        existing_abs = clean_text(cur["abstract"]) or None
        incoming_abs = clean_text(meta.abstract) or None
        abs_val = existing_abs or incoming_abs
        abs_src = _safe_source_code(meta.abstract_source, fallback=source_code) if (not existing_abs and incoming_abs) else None

        lang = cur["language"] or _safe_language_code(meta.language)
        tldr = clean_text(cur["tldr"]) or clean_text(meta.tldr) or None
        oa_status = cur["oa_status"]
        if oa_status == "unknown" and meta.oa_status:
            cand_oa = meta.oa_status.strip().lower()
            if cand_oa in _OA_STATUS_VALID:
                oa_status = cand_oa
            elif meta.is_oa:
                oa_status = "green"
        oa_version = cur["oa_version"] or (clean_text(meta.oa_version) or None)
        lic_url = cur["license_url"] or (clean_text(meta.license) or None)

        biblio = meta.biblio if isinstance(meta.biblio, dict) else {}
        vol = cur["volume"] or (clean_text(biblio.get("volume")) or None)
        iss = cur["issue"] or (clean_text(biblio.get("issue")) or None)
        fp = cur["first_page"] or (clean_text(biblio.get("first_page")) or None)
        lp = cur["last_page"] or (clean_text(biblio.get("last_page")) or None)

        pub_date = cur["publication_date"]
        if not pub_date and biblio.get("year"):
            d, _ = to_precision_date(str(biblio.get("year")))
            if d:
                pub_date = d
        pub_year = cur["publication_year"] or extract_publication_year(pub_date or biblio.get("year"))
        pub_name = cur["publisher_name"] or (clean_text(meta.publisher) or None)

        venue_id = cur["venue_id"]
        if venue_id is None and (biblio.get("venue") or meta.issn):
            venue_id = resolve_or_create_venue(
                conn,
                venue_name=clean_text(biblio.get("venue")),
                issn=meta.issn,
                venue_type="journal",
                publisher_name=pub_name,
                source_system=source_code,
                now_iso=now_iso,
            )

        doi_val = cur["doi"]
        norm_doi = normalize_external_id("doi", meta.doi) or target.cleaned_doi
        if norm_doi:
            if not doi_val and not conn.execute("SELECT 1 FROM works WHERE doi = ? AND work_id <> ?", (norm_doi, work_id)).fetchone():
                doi_val = norm_doi
            elif doi_val != norm_doi:
                record_source_evidence(
                    conn,
                    subject_type="work",
                    subject_id=work_id,
                    source_system=source_code,
                    source_key=f"doi:{norm_doi}",
                    raw_label=cur["title"],
                    id_provider="doi",
                    external_id=norm_doi,
                    now_iso=now_iso,
                )

        oa_val = cur["openalex_id"]
        norm_oa = normalize_external_id("openalex_work", meta.openalex_id)
        if norm_oa:
            if not oa_val and not conn.execute("SELECT 1 FROM works WHERE openalex_id = ? AND work_id <> ?", (norm_oa, work_id)).fetchone():
                oa_val = norm_oa
            elif oa_val != norm_oa:
                record_source_evidence(
                    conn,
                    subject_type="work",
                    subject_id=work_id,
                    source_system=source_code,
                    source_key=f"openalex_work:{norm_oa}",
                    raw_label=cur["title"],
                    id_provider="openalex_work",
                    external_id=norm_oa,
                    now_iso=now_iso,
                )

        pmcid_val = cur["pmcid"] or normalize_external_id("pmcid", meta.pmcid)
        isbn_val = cur["isbn"] or normalize_external_id("isbn", meta.isbn)
        arxiv_val = cur["arxiv_id"] or normalize_external_id("arxiv", meta.arxiv_id)

        kw_items = [
            clean_text(raw)[:200]
            for raw in re.split(r"[;,|]", meta.keywords or "")
            if len(normalize_ascii(clean_text(raw))) >= 2
        ]
        jel_items = [
            raw.strip().upper()
            for raw in re.split(r"[;,|\s]+", meta.jel_codes or "")
            if _JEL_RE.match(raw.strip().upper())
        ]
        sdg_items = [clean_text(raw) for raw in re.split(r"[;|]", meta.sdgs or "") if clean_text(raw)]
        grant_items = [clean_text(raw) for raw in re.split(r"[;|]", meta.grants or "") if clean_text(raw)]
        ref_items = [
            normalize_openalex_work_ref(norm_ref)
            for raw in re.split(r"[;|]", meta.referenced_works or "")
            if (norm_ref := normalize_external_id("openalex_work", raw))
        ]

        new_kw = merge_consolidated_terms(cur["keywords"], kw_items, case_insensitive=True)
        new_jel = merge_consolidated_terms(cur["jel_codes"], jel_items)
        new_sdgs = merge_consolidated_terms(cur["sdgs"], sdg_items, case_insensitive=True)
        new_grants = merge_consolidated_terms(cur["grants"], grant_items, case_insensitive=True)
        new_refs = merge_consolidated_terms(cur["referenced_works"], ref_items)
        new_abs_source = cur["abstract_source"] or abs_src

        new_fwci = round(float(meta.fwci), 4) if (meta.fwci is not None and meta.fwci >= 0) else cur["fwci"]
        new_ref_cnt = (
            int(meta.reference_count)
            if (meta.reference_count is not None and meta.reference_count >= 0)
            else cur["reference_count"]
        )

        src_url_low = (cur["source_url"] or target.publication_url or "").lower()
        c_score = compute_publication_consistency_score(
            has_doi=bool(doi_val),
            has_institutional_handle=any(
                h in src_url_low for h in ("teses.usp.br", "repositorio.usp.br", "bdta.abcd.usp.br")
            ),
            authoritative_source=True,
            title_match_only=bool(cur["has_title_match_only"]),
            doi_resolved_by_title=bool(cur["has_doi_resolved_by_title"]),
            missing_date=(pub_date is None and pub_year is None),
        )
        conn.execute(
            """
            UPDATE works SET
                publication_year = ?,
                publication_date = ?,
                language = ?,
                venue_id = ?,
                publisher_name = ?,
                volume = ?,
                issue = ?,
                first_page = ?,
                last_page = ?,
                doi = ?,
                openalex_id = ?,
                isbn = ?,
                pmcid = ?,
                arxiv_id = ?,
                abstract = ?,
                abstract_source = ?,
                tldr = ?,
                keywords = ?,
                jel_codes = ?,
                sdgs = ?,
                grants = ?,
                referenced_works = ?,
                oa_status = ?,
                oa_version = ?,
                license_url = ?,
                reference_count = ?,
                fwci = ?,
                consistency_score = ?,
                updated_at = ?
            WHERE work_id = ?
            """,
            (
                pub_year,
                pub_date,
                lang,
                venue_id,
                pub_name,
                vol,
                iss,
                fp,
                lp,
                doi_val,
                oa_val,
                isbn_val,
                pmcid_val,
                arxiv_val,
                abs_val,
                new_abs_source,
                tldr,
                new_kw,
                new_jel,
                new_sdgs,
                new_grants,
                new_refs,
                oa_status,
                oa_version,
                lic_url,
                new_ref_cnt,
                new_fwci,
                c_score,
                now_iso,
                work_id,
            ),
        )
        id_prov = "doi" if norm_doi else ("openalex_work" if norm_oa else None)
        ext_val = norm_doi or norm_oa
        record_source_evidence(
            conn,
            subject_type="work",
            subject_id=work_id,
            source_system=source_code,
            source_key=f"doi:{doi_val}" if doi_val else f"work:{work_id}:{source_code}",
            raw_label=cur["title"],
            id_provider=id_prov,
            external_id=ext_val,
            detail=f"oa_status={oa_status}",
            now_iso=now_iso,
        )

    def _save_single_outcome(
        self,
        conn: sqlite3.Connection,
        target: PublicationTarget,
        result: DownloadResult,
        *,
        raw_path: Path | None,
        mark_final: bool,
        tracker: CollectionRunTracker | None,
        now: str,
    ) -> None:
        is_downloaded = (
            result.success
            and raw_path is not None
            and bool(result.sha256)
            and (result.byte_size > 0 or len(result.raw_bytes) > 0)
        )
        meta = result.meta
        provenance = meta.to_provenance_dict(download_source=result.download_source if result.success else None)
        if self.cache_dir is not None and (meta.biblio or provenance):
            _cache_publication_metadata_json(self.cache_dir, target.publication_id, meta.biblio, provenance)

        deferred_tasks: list[tuple[str, str, str | None, str | None]] = []
        src_code = _safe_source_code(
            result.download_source or (next(iter(meta.sources_hit), None) if meta.sources_hit else None),
            fallback="crossref",
        )
        self._persist_enrichment(conn, target.publication_id, target, meta, src_code, now)

        if is_downloaded and raw_path is not None:
            fmt_code = result.detected_format if result.detected_format in _FILE_FORMAT_VALID else "pdf"
            raw_method = result.download_method or classify_download_method(result.attempts, True)
            method_code = raw_method if raw_method in _RETRIEVAL_METHOD_VALID else "api"
            http_status = result.status_code if (result.status_code and 100 <= result.status_code <= 599) else None
            conn.execute(
                """
                INSERT INTO work_files (
                    work_id, file_format, sha256, byte_size, storage_path,
                    source_url, final_url, source_system, retrieval_method,
                    http_status, content_type, retrieved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(storage_path) DO UPDATE SET
                    sha256 = excluded.sha256,
                    byte_size = excluded.byte_size,
                    final_url = excluded.final_url,
                    source_system = excluded.source_system,
                    retrieval_method = excluded.retrieval_method,
                    http_status = excluded.http_status,
                    content_type = excluded.content_type,
                    retrieved_at = excluded.retrieved_at
                """,
                (
                    target.publication_id,
                    fmt_code,
                    result.sha256,
                    result.byte_size if result.byte_size > 0 else len(result.raw_bytes),
                    str(raw_path),
                    result.final_url or target.publication_url or f"https://doi.org/{target.doi}" if target.doi else "unknown",
                    result.final_url,
                    src_code,
                    method_code,
                    http_status,
                    result.content_type,
                    now,
                ),
            )
            conn.execute(
                "UPDATE works SET retrieval_status = 'downloaded', updated_at = ? WHERE work_id = ?",
                (now, target.publication_id),
            )
            deferred_tasks.append((src_code, "collected", None, result.final_url))
        elif mark_final:
            skipped = list(result.skipped_sources)
            if not skipped and result.rate_limited:
                skipped = [("crossref", "http_429")]
            if skipped:
                new_status = "not_collected"
                for raw_src, raw_reason in skipped:
                    safe_src = _safe_source_code(raw_src, fallback="crossref")
                    safe_reason = _safe_reason_code(raw_reason)
                    deferred_tasks.append((safe_src, "not_collected", safe_reason, result.error))
            else:
                new_status = "metadata_only"
                deferred_tasks.append((src_code, "no_data", None, result.error))
            conn.execute(
                """
                UPDATE works SET
                    retrieval_status = CASE WHEN retrieval_status = 'downloaded' THEN 'downloaded' ELSE ? END,
                    updated_at = ?
                WHERE work_id = ?
                """,
                (new_status, now, target.publication_id),
            )

        if deferred_tasks:
            if tracker is not None:
                tracker.record_tasks_batch(
                    [
                        TaskOutcome(
                            source_system_code=s_code,
                            task_type_code="work_fulltext",
                            status=st,
                            entity_id=target.publication_id,
                            reason_code=rsn,
                            detail=dtl,
                            label=target.title[:60],
                        )
                        for s_code, st, rsn, dtl in deferred_tasks
                    ],
                    conn=conn,
                )
            else:
                run_id = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(run_id), 0) + 1 FROM collection_tasks WHERE pipeline_stage = 'publications'"
                    ).fetchone()[0]
                    or 1
                )
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO collection_tasks (
                        run_id, pipeline_stage, source_system, task_type,
                        subject_type, subject_id, target_key, status, reason_code, detail, attempted_at
                    ) VALUES (?, 'publications', ?, 'work_fulltext', 'work', ?, NULL, ?, ?, ?, ?)
                    """,
                    [
                        (run_id, s_code, target.publication_id, st, rsn, dtl, now)
                        for s_code, st, rsn, dtl in deferred_tasks
                    ],
                )

    def save_outcome(
        self,
        target: PublicationTarget,
        result: DownloadResult,
        *,
        raw_path: Path | None,
        mark_final: bool = True,
        tracker: CollectionRunTracker | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        now = utc_now_iso()
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            self._save_single_outcome(
                active_conn,
                target,
                result,
                raw_path=raw_path,
                mark_final=mark_final,
                tracker=tracker,
                now=now,
            )

    def save_outcomes_batch(
        self,
        items: Sequence[tuple[PublicationTarget, DownloadResult, Path | None, bool]],
        *,
        tracker: CollectionRunTracker | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Persist multiple publication download outcomes in a single SQLite unit-of-work."""
        if not items:
            return
        now = utc_now_iso()
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            for target, result, raw_path, mark_final in items:
                self._save_single_outcome(
                    active_conn,
                    target,
                    result,
                    raw_path=raw_path,
                    mark_final=mark_final,
                    tracker=tracker,
                    now=now,
                )

    def summary_stats(self) -> dict[str, Any]:
        queries = {
            "by_status": ("SELECT retrieval_status, COUNT(*) FROM works GROUP BY retrieval_status", "pending"),
            "by_method": ("SELECT retrieval_method, COUNT(*) FROM work_files GROUP BY retrieval_method", "pending"),
            "by_download_source": ("SELECT source_system, COUNT(*) FROM work_files GROUP BY source_system", "none"),
            "by_abstract_source": (
                "SELECT CASE WHEN abstract IS NOT NULL AND TRIM(abstract) != '' THEN COALESCE(abstract_source, discovery_source) ELSE 'none' END, COUNT(*) FROM works GROUP BY 1",
                "none",
            ),
            "by_format": ("SELECT file_format, COUNT(*) FROM work_files GROUP BY file_format", "pending"),
        }
        with open_sqlite(self.db_path) as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM works").fetchone()[0])
            stats: dict[str, Any] = {"total_publications": total}
            for key, (sql, default_label) in queries.items():
                stats[key] = {row[0] or default_label: int(row[1]) for row in conn.execute(sql).fetchall()}
        return stats
