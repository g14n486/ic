"""SQLite persistence repository for Stage 3 local text extraction and ranking enrichment."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from academic_core.db import ensure_schema, sqlite_unit_of_work, utc_now_iso
from academic_core.provenance import merge_consolidated_terms, record_source_evidence
from academic_core.text import clean_text, normalize_ascii, normalize_issn

from .extractor import ExtractedDocumentMetadata
from .rankings import JournalRankingLookup

_JEL_RE = re.compile(r"^[A-Z](?:[0-9]{1,2})?$")
_QUALIS_VALID = frozenset({"A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4", "B5", "C"})
_SJR_QUARTILE_VALID = frozenset({"Q1", "Q2", "Q3", "Q4"})


def _extract_venue_issns(row: sqlite3.Row) -> list[str]:
    issns: list[str] = []
    for raw_val in (row["issn"], row["eissn"]):
        if raw_val and (norm := normalize_issn(str(raw_val))) and norm not in issns:
            issns.append(norm)
    return issns


class TextProcessingRepository:
    """Reads downloaded work files and saves extracted metadata and venue rankings non-destructively."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        if not db_path.exists():
            raise FileNotFoundError(f"Unified SQLite database not found at '{db_path}'.")
        ensure_schema(db_path)

    def _build_downloaded_targets_query(
        self,
        *,
        limit: int = 0,
        reprocess: bool = False,
        include_abstract: bool = True,
    ) -> tuple[str, list[Any]]:
        where_extracted = "" if reprocess else "AND wf.text_extracted_at IS NULL"
        extra_cols = (
            ", w.abstract, w.abstract_source"
            if include_abstract
            else ""
        )
        sql = f"""
            WITH ranked_files AS (
                SELECT wf.work_id AS id,
                       wf.work_file_id,
                       wf.storage_path AS raw_file_path,
                       wf.file_format AS detected_format{extra_cols},
                       ROW_NUMBER() OVER (PARTITION BY wf.work_id ORDER BY wf.work_file_id ASC) AS rn
                FROM work_files wf
                JOIN works w ON w.work_id = wf.work_id
                WHERE wf.storage_path IS NOT NULL
                  AND TRIM(wf.storage_path) != ''
                  {where_extracted}
            )
            SELECT id, work_file_id, raw_file_path, detected_format{', abstract, abstract_source' if include_abstract else ''}
            FROM ranked_files
            WHERE rn = 1
            ORDER BY id ASC
        """
        params: list[Any] = []
        if limit > 0:
            sql += " LIMIT ?"
            params.append(limit)
        return sql, params

    def select_downloaded_targets(self, *, limit: int = 0, reprocess: bool = False) -> list[dict[str, Any]]:
        """Return one deduplicated work file per work awaiting full-text metadata extraction."""
        sql, params = self._build_downloaded_targets_query(
            limit=limit,
            reprocess=reprocess,
            include_abstract=True,
        )
        with sqlite_unit_of_work(self.db_path) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def select_downloaded_target_tuples(
        self,
        *,
        limit: int = 0,
        reprocess: bool = False,
    ) -> list[tuple[int, int, str, str | None]]:
        """Return lean 4-tuples `(work_id, work_file_id, storage_path, detected_format)` for workers."""
        sql, params = self._build_downloaded_targets_query(
            limit=limit,
            reprocess=reprocess,
            include_abstract=False,
        )
        with sqlite_unit_of_work(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            (int(r[0]), int(r[1]), str(r[2]), str(r[3]) if r[3] is not None else None)
            for r in rows
        ]

    @staticmethod
    def _save_one(
        conn: sqlite3.Connection,
        work_id: int,
        extracted: ExtractedDocumentMetadata,
        now: str,
    ) -> dict[str, bool]:
        cur = conn.execute(
            "SELECT title, abstract, abstract_source, keywords, jel_codes FROM works WHERE work_id = ?",
            (work_id,),
        ).fetchone()
        if not cur:
            return {"abstract_filled": False, "keywords_filled": False, "jel_filled": False}

        existing_abs = clean_text(cur["abstract"])
        new_abs = clean_text(extracted.abstract)
        abstract_filled = bool(not existing_abs and new_abs)

        kw_candidates = [
            clean_text(raw)[:200]
            for raw in re.split(r"[;,|]", extracted.keywords or "")
            if len(normalize_ascii(clean_text(raw))) >= 2
        ]
        new_kw = merge_consolidated_terms(cur["keywords"], kw_candidates, case_insensitive=True)
        keywords_filled = (new_kw or "") != (cur["keywords"] or "")

        jel_candidates = [
            raw.strip().upper()
            for raw in re.split(r"[;,|\s]+", extracted.jel_codes or "")
            if _JEL_RE.match(raw.strip().upper())
        ]
        new_jel = merge_consolidated_terms(cur["jel_codes"], jel_candidates)
        jel_filled = (new_jel or "") != (cur["jel_codes"] or "")

        if abstract_filled or keywords_filled or jel_filled:
            new_abs_source = "local_fulltext" if abstract_filled else cur["abstract_source"]
            conn.execute(
                """
                UPDATE works SET
                    abstract = ?,
                    abstract_source = ?,
                    keywords = ?,
                    jel_codes = ?,
                    updated_at = ?
                WHERE work_id = ?
                """,
                (
                    new_abs if abstract_filled else cur["abstract"],
                    new_abs_source,
                    new_kw,
                    new_jel,
                    now,
                    work_id,
                ),
            )
            filled_tags = [
                tag
                for tag, flag in (
                    ("abstract", abstract_filled),
                    ("keywords", keywords_filled),
                    ("jel_codes", jel_filled),
                )
                if flag
            ]
            record_source_evidence(
                conn,
                subject_type="work",
                subject_id=work_id,
                source_system="local_fulltext",
                source_key=f"fulltext:{work_id}",
                raw_label=cur["title"],
                detail=", ".join(filled_tags) if filled_tags else None,
                now_iso=now,
            )

        page_count = extracted.page_count if (extracted.page_count is not None and extracted.page_count > 0) else None
        word_count = max(0, int(extracted.word_count))
        conn.execute(
            """
            UPDATE work_files
            SET extracted_page_count = COALESCE(?, extracted_page_count),
                extracted_word_count = ?,
                text_extracted_at = ?
            WHERE work_id = ?
            """,
            (page_count, word_count, now, work_id),
        )
        return {
            "abstract_filled": abstract_filled,
            "keywords_filled": keywords_filled,
            "jel_filled": jel_filled,
        }

    def save_extracted_metadata(
        self,
        publication_id: int,
        extracted: ExtractedDocumentMetadata,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, bool]:
        """Update work metadata and file extraction telemetry non-destructively."""
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            return self._save_one(active_conn, publication_id, extracted, utc_now_iso())

    def save_extracted_metadata_batch(
        self,
        items: list[tuple[int, ExtractedDocumentMetadata]],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, int]:
        """Persist a batch of extracted document metadata records in a single SQLite transaction."""
        if not items:
            return {"processed": 0, "abstracts_filled": 0, "keywords_filled": 0, "jel_filled": 0}
        now = utc_now_iso()
        totals = {"processed": 0, "abstracts_filled": 0, "keywords_filled": 0, "jel_filled": 0}
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            for work_id, extracted in items:
                outcome = self._save_one(active_conn, work_id, extracted, now)
                totals["processed"] += 1
                totals["abstracts_filled"] += int(outcome["abstract_filled"])
                totals["keywords_filled"] += int(outcome["keywords_filled"])
                totals["jel_filled"] += int(outcome["jel_filled"])
        return totals

    def apply_journal_rankings(
        self,
        lookup: JournalRankingLookup,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """Upsert Qualis and SJR fields directly onto `venues` by primary or secondary ISSN."""
        if not len(lookup):
            return 0
        now = utc_now_iso()
        updated_venues = 0
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            rows = active_conn.execute(
                """
                SELECT venue_id, name, issn, eissn, qualis_stratum, sjr_quartile, sjr_score
                FROM venues
                WHERE issn IS NOT NULL OR eissn IS NOT NULL
                """
            ).fetchall()
            for row in rows:
                ranking = None
                matched_issn = None
                for cand_issn in _extract_venue_issns(row):
                    if found := lookup.get(cand_issn):
                        ranking = found
                        matched_issn = cand_issn
                        break
                if ranking is None:
                    continue

                venue_id = int(row["venue_id"])
                q_str = (ranking.qualis_stratum or "").strip().upper() or None
                if q_str not in _QUALIS_VALID:
                    q_str = None
                s_quar = (ranking.sjr_quartile or "").strip().upper() or None
                if s_quar not in _SJR_QUARTILE_VALID:
                    s_quar = None
                s_score = round(float(ranking.sjr_score), 3) if (ranking.sjr_score is not None and ranking.sjr_score >= 0) else None

                if q_str is None and s_quar is None and s_score is None:
                    continue

                active_conn.execute(
                    """
                    UPDATE venues SET
                        qualis_stratum = COALESCE(?, qualis_stratum),
                        sjr_quartile = COALESCE(?, sjr_quartile),
                        sjr_score = COALESCE(?, sjr_score),
                        updated_at = ?
                    WHERE venue_id = ?
                    """,
                    (q_str, s_quar, s_score, now, venue_id),
                )
                if q_str:
                    record_source_evidence(
                        active_conn,
                        subject_type="venue",
                        subject_id=venue_id,
                        source_system="qualis",
                        source_key=f"qualis:{matched_issn}",
                        raw_label=row["name"],
                        id_provider="issn",
                        external_id=matched_issn,
                        detail=f"qualis_stratum={q_str}",
                        now_iso=now,
                    )
                if s_quar is not None or s_score is not None:
                    sjr_detail = ", ".join(
                        p
                        for p in (
                            f"sjr_quartile={s_quar}" if s_quar else None,
                            f"sjr_score={s_score}" if s_score is not None else None,
                        )
                        if p
                    )
                    record_source_evidence(
                        active_conn,
                        subject_type="venue",
                        subject_id=venue_id,
                        source_system="sjr",
                        source_key=f"sjr:{matched_issn}",
                        raw_label=row["name"],
                        id_provider="issn",
                        external_id=matched_issn,
                        detail=sjr_detail or None,
                        now_iso=now,
                    )
                updated_venues += 1
        return updated_venues
