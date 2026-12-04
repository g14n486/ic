"""Automated data reliability, duplicate detection, and false-positive audit for SQLite."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .db import ALL_TABLES, count_tables, open_sqlite
from .text import names_match_compatible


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
    """Run integrity, deduplication, provenance, and consistency checks on SQLite."""
    with open_sqlite(db_path) as conn:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])

        fac_rows = conn.execute(
            """
            SELECT id, full_name, normalized_name, openalex_id, consistency_score, match_notes
            FROM faculty
            ORDER BY id
            """
        ).fetchall()

        duplicate_candidates: list[dict[str, Any]] = []
        for idx, a in enumerate(fac_rows):
            for b in fac_rows[idx + 1 :]:
                if names_match_compatible(a["full_name"], b["full_name"]):
                    duplicate_candidates.append(
                        {
                            "first_id": int(a["id"]),
                            "first_name": a["full_name"],
                            "second_id": int(b["id"]),
                            "second_name": b["full_name"],
                        }
                    )

        fac_score_counts = dict(Counter(_score_bucket(r["consistency_score"]) for r in fac_rows))
        review_faculty = [
            {
                "id": int(r["id"]),
                "full_name": r["full_name"],
                "openalex_id": r["openalex_id"],
                "consistency_score": r["consistency_score"],
                "match_notes": r["match_notes"],
            }
            for r in fac_rows
            if r["consistency_score"] is not None and float(r["consistency_score"]) < 0.0
        ]

        pub_score_counts: Counter[str] = Counter()
        for (score,) in conn.execute("SELECT consistency_score FROM publications").fetchall():
            pub_score_counts[_score_bucket(score)] += 1

        pub_status_counts = {
            (r["download_status"] or "pending"): int(r["cnt"])
            for r in conn.execute(
                "SELECT download_status, COUNT(*) AS cnt FROM publications GROUP BY download_status"
            ).fetchall()
        }
        pub_source_counts = {
            (r["download_source"] or "none"): int(r["cnt"])
            for r in conn.execute(
                "SELECT download_source, COUNT(*) AS cnt FROM publications GROUP BY download_source"
            ).fetchall()
        }
        pub_method_counts = {
            (r["download_method"] or "none"): int(r["cnt"])
            for r in conn.execute(
                "SELECT download_method, COUNT(*) AS cnt FROM publications GROUP BY download_method"
            ).fetchall()
        }
        pub_corpus_counts = {
            r["corpus_bucket"]: int(r["cnt"])
            for r in conn.execute(
                """
                SELECT
                    CASE
                        WHEN p.is_faculty_work = 1 AND EXISTS (
                            SELECT 1 FROM mentorship_links ml WHERE ml.publication_id = p.id
                        ) THEN 'both_faculty_and_student'
                        WHEN p.is_faculty_work = 1 THEN 'faculty_only'
                        WHEN EXISTS (
                            SELECT 1 FROM mentorship_links ml WHERE ml.publication_id = p.id
                        ) THEN 'student_only'
                        ELSE 'unassigned'
                    END AS corpus_bucket,
                    COUNT(*) AS cnt
                FROM publications p
                GROUP BY corpus_bucket
                """
            ).fetchall()
        }
        ml_rel_counts = {
            (r["relation_type"] or "none"): int(r["cnt"])
            for r in conn.execute(
                "SELECT relation_type, COUNT(*) AS cnt FROM mentorship_links GROUP BY relation_type"
            ).fetchall()
        }
        ml_degree_counts = {
            (r["degree_level"] or "none"): int(r["cnt"])
            for r in conn.execute(
                "SELECT degree_level, COUNT(*) AS cnt FROM mentorship_links GROUP BY degree_level"
            ).fetchall()
        }
        ml_dept_counts = {
            (r["student_department"] or "none"): int(r["cnt"])
            for r in conn.execute(
                "SELECT student_department, COUNT(*) AS cnt FROM mentorship_links GROUP BY student_department"
            ).fetchall()
        }
        ml_score_counts: Counter[str] = Counter()
        for (score,) in conn.execute("SELECT consistency_score FROM mentorship_links").fetchall():
            ml_score_counts[_score_bucket(score)] += 1

        pubs_without_doi = int(
            conn.execute(
                "SELECT COUNT(*) FROM publications WHERE doi IS NULL OR TRIM(doi) = ''"
            ).fetchone()[0]
        )
        flag_counter: Counter[str] = Counter()
        for (raw_flags,) in conn.execute(
            "SELECT quality_flags FROM publications WHERE quality_flags IS NOT NULL AND TRIM(quality_flags) != ''"
        ).fetchall():
            for flag in raw_flags.split(";"):
                if cleaned := flag.strip():
                    flag_counter[cleaned] += 1

        hist_name_mismatches = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM historical_records h
                JOIN faculty f ON f.id = h.faculty_id
                WHERE h.faculty_name != f.full_name OR COALESCE(h.faculty_normalized_name, '') != f.normalized_name
                """
            ).fetchone()[0]
        )
        pubs_missing_fea_norm = int(
            conn.execute(
                "SELECT COUNT(*) FROM publications WHERE is_faculty_work = 1 AND (fea_authors_normalized IS NULL OR TRIM(fea_authors_normalized) = '')"
            ).fetchone()[0]
        )

    return {
        "integrity_check": integrity,
        "table_counts": count_tables(db_path, ALL_TABLES),
        "duplicate_faculty_candidates": duplicate_candidates,
        "faculty_by_consistency_band": fac_score_counts,
        "review_recommended_faculty": review_faculty,
        "publications_by_consistency_band": dict(pub_score_counts),
        "publications_by_status": pub_status_counts,
        "publications_by_download_source": pub_source_counts,
        "publications_by_download_method": pub_method_counts,
        "publications_by_corpus_role": pub_corpus_counts,
        "mentorship_links_by_relation_type": ml_rel_counts,
        "mentorship_links_by_degree_level": ml_degree_counts,
        "mentorship_links_by_student_department": ml_dept_counts,
        "mentorship_links_by_consistency_band": dict(ml_score_counts),
        "publications_without_doi": pubs_without_doi,
        "publication_quality_flags": dict(flag_counter),
        "historical_name_mismatches": hist_name_mismatches,
        "publications_missing_fea_normalized": pubs_missing_fea_norm,
    }
