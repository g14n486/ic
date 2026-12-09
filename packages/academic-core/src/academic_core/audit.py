"""Automated relational data reliability, foreign-key, consistency, and provenance audit."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .db import ALL_TABLES, count_tables, open_sqlite
from .text import has_relevant_academic_domain


def _score_bucket(score: float | None) -> str:
    if score is None:
        return "unset"
    if score < 0.0:
        return "inconsistent_<0.0"
    if score < 0.3:
        return "low_0.0_to_0.3"
    if score < 0.7:
        return "moderate_0.3_to_0.7"
    return "high_>=0.7"


def run_database_audit(db_path: Path) -> dict[str, Any]:
    """Run integrity, foreign-key, consistency, provenance, coverage, and `not_collected` audits."""
    with open_sqlite(db_path) as conn:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        fk_errors = [dict(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]

        student_reps = int(
            conn.execute("SELECT COUNT(*) FROM persons WHERE is_student_representative = 1").fetchone()[0]
        )

        fac_rows = conn.execute(
            """
            SELECT person_id, full_name, openalex_id, orcid, consistency_score,
                   primary_topic, primary_field, primary_domain, topics_summary
            FROM persons
            WHERE is_fea_faculty = 1
            ORDER BY person_id
            """
        ).fetchall()
        fac_score_counts: Counter[str] = Counter()
        review_faculty: list[dict[str, Any]] = []
        for row in fac_rows:
            score = float(row["consistency_score"])
            match_notes: str | None = None
            if (
                has_relevant_academic_domain(
                    row["primary_topic"],
                    field=row["primary_field"],
                    domain=row["primary_domain"],
                    summary=row["topics_summary"],
                )
                is False
            ):
                score = min(score, -0.40)
                match_notes = "non_economics_topics_detected"
            fac_score_counts[_score_bucket(score)] += 1
            if score < 0.0:
                review_faculty.append(
                    {
                        "id": int(row["person_id"]),
                        "full_name": row["full_name"],
                        "openalex_id": row["openalex_id"],
                        "consistency_score": score,
                        "match_notes": match_notes,
                    }
                )

        pub_score_counts: Counter[str] = Counter()
        for (score,) in conn.execute("SELECT consistency_score FROM works").fetchall():
            pub_score_counts[_score_bucket(float(score))] += 1

        cov_row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN w.doi IS NOT NULL AND TRIM(w.doi) != '' THEN 1 ELSE 0 END) AS with_doi,
                SUM(CASE WHEN w.abstract IS NOT NULL AND TRIM(w.abstract) != '' THEN 1 ELSE 0 END) AS with_abstract,
                SUM(CASE WHEN w.keywords IS NOT NULL AND TRIM(w.keywords) <> '' THEN 1 ELSE 0 END) AS with_keywords,
                SUM(CASE WHEN (w.topics IS NOT NULL AND TRIM(w.topics) <> '')
                           OR (w.primary_topic IS NOT NULL AND TRIM(w.primary_topic) <> '') THEN 1 ELSE 0 END) AS with_topics,
                SUM(CASE WHEN w.jel_codes IS NOT NULL AND TRIM(w.jel_codes) <> '' THEN 1 ELSE 0 END) AS with_jel_codes,
                SUM(CASE WHEN (w.isbn IS NOT NULL AND TRIM(w.isbn) != '')
                           OR (v.issn IS NOT NULL AND TRIM(v.issn) != '')
                           OR (v.eissn IS NOT NULL AND TRIM(v.eissn) != '') THEN 1 ELSE 0 END) AS with_isbn_or_issn,
                SUM(CASE WHEN v.qualis_stratum IS NOT NULL OR v.sjr_quartile IS NOT NULL THEN 1 ELSE 0 END) AS with_qualis_or_sjr,
                SUM(CASE WHEN EXISTS (
                    SELECT 1 FROM work_files wf WHERE wf.work_id = w.work_id AND wf.text_extracted_at IS NOT NULL
                ) THEN 1 ELSE 0 END) AS full_text_extracted
            FROM works w
            LEFT JOIN venues v ON v.venue_id = w.venue_id
            """
        ).fetchone()
        pub_coverage = {key: int(val or 0) for key, val in dict(cov_row).items()} if cov_row else {}

        pub_status_counts = {
            str(r["retrieval_status"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT retrieval_status, COUNT(*) AS cnt FROM works GROUP BY retrieval_status"
            ).fetchall()
        }
        pub_source_counts = {
            str(r["source_system"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT source_system, COUNT(*) AS cnt FROM work_files GROUP BY source_system"
            ).fetchall()
        }
        pub_method_counts = {
            str(r["retrieval_method"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT retrieval_method, COUNT(*) AS cnt FROM work_files GROUP BY retrieval_method"
            ).fetchall()
        }
        thesis_degree_counts = {
            str(r["degree_level"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT degree_level, COUNT(*) AS cnt FROM works WHERE work_type = 'thesis' AND degree_level IS NOT NULL GROUP BY degree_level"
            ).fetchall()
        }
        source_provenance_counts = {
            f"{r['subject_type']}:{r['source_system']}": int(r["cnt"])
            for r in conn.execute(
                "SELECT subject_type, source_system, COUNT(*) AS cnt FROM source_records GROUP BY subject_type, source_system ORDER BY cnt DESC"
            ).fetchall()
        }
        not_collected_summary = [
            dict(r)
            for r in conn.execute(
                """
                WITH ranked AS (
                    SELECT source_system, task_type, status, reason_code,
                           ROW_NUMBER() OVER (
                               PARTITION BY source_system, task_type, COALESCE(subject_id, -1), COALESCE(target_key, '')
                               ORDER BY attempted_at DESC, task_id DESC
                           ) AS rn
                    FROM collection_tasks
                )
                SELECT source_system, task_type, reason_code, COUNT(*) AS cnt
                FROM ranked
                WHERE rn = 1 AND status = 'not_collected'
                GROUP BY source_system, task_type, reason_code
                ORDER BY cnt DESC, source_system
                """
            ).fetchall()
        ]
        pubs_without_doi = int(
            conn.execute("SELECT COUNT(*) FROM works WHERE doi IS NULL OR TRIM(doi) = ''").fetchone()[0]
        )

    return {
        "integrity_check": integrity,
        "foreign_key_check": fk_errors,
        "table_counts": count_tables(db_path, ALL_TABLES),
        "source_provenance_counts": source_provenance_counts,
        "student_representatives_count": student_reps,
        "faculty_by_consistency_band": dict(fac_score_counts),
        "review_recommended_faculty": review_faculty,
        "publications_by_consistency_band": dict(pub_score_counts),
        "publication_metadata_coverage": pub_coverage,
        "publications_by_status": pub_status_counts,
        "publications_by_download_source": pub_source_counts,
        "publications_by_download_method": pub_method_counts,
        "theses_by_degree_level": thesis_degree_counts,
        "not_collected_summary": not_collected_summary,
        "publications_without_doi": pubs_without_doi,
    }
