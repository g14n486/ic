"""Read-only SQLite projections and lookup caches for Stage 1 `faculty-collector`."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from academic_core.config import FacultyOverrides
from academic_core.db import ALL_TABLES, count_tables, sqlite_unit_of_work
from academic_core.domain_mappings import normalize_degree_level_code
from academic_core.scoring import compute_faculty_completeness_score

_TARGET_PROJECTION_SQL = """
    WITH aff_agg AS (
        SELECT person_id,
               MIN(CASE WHEN start_date IS NOT NULL THEN CAST(substr(start_date, 1, 4) AS INTEGER) END) AS first_seen_year,
               MAX(CASE WHEN end_date IS NOT NULL THEN CAST(substr(end_date, 1, 4) AS INTEGER)
                        WHEN start_date IS NOT NULL THEN CAST(substr(start_date, 1, 4) AS INTEGER) END) AS last_seen_year
        FROM person_affiliations
        GROUP BY person_id
    ),
    alts_agg AS (
        SELECT person_id,
               GROUP_CONCAT(raw_name, '; ') AS display_name_alternatives
        FROM person_aliases
        WHERE alias_kind <> 'canonical'
        GROUP BY person_id
    )
    SELECT p.person_id AS id,
           p.full_name,
           p.normalized_name,
           CASE WHEN p.orcid IS NOT NULL THEN 'https://orcid.org/' || p.orcid END AS orcid_url,
           p.openalex_id,
           p.consistency_score,
           p.profile_url,
           p.lattes_url,
           p.is_student_representative,
           p.department AS departamento,
           aff.first_seen_year,
           aff.last_seen_year,
           alts.display_name_alternatives
    FROM persons p
    LEFT JOIN aff_agg aff ON aff.person_id = p.person_id
    LEFT JOIN alts_agg alts ON alts.person_id = p.person_id
    WHERE p.is_fea_faculty = 1
    ORDER BY p.full_name ASC
"""

_FULL_FACULTY_SQL = """
    WITH aff_agg AS (
        SELECT person_id,
               MIN(CASE WHEN start_date IS NOT NULL THEN CAST(substr(start_date, 1, 4) AS INTEGER) END) AS first_seen_year,
               MAX(CASE WHEN end_date IS NOT NULL THEN CAST(substr(end_date, 1, 4) AS INTEGER)
                        WHEN start_date IS NOT NULL THEN CAST(substr(start_date, 1, 4) AS INTEGER) END) AS last_seen_year,
               GROUP_CONCAT(
                   CASE
                       WHEN role_code = 'employment' AND role_label IS NOT NULL THEN
                           role_label ||
                           CASE
                               WHEN start_date IS NOT NULL OR end_date IS NOT NULL THEN
                                   ' (' || COALESCE(substr(start_date, 1, 4), '') || '-' || COALESCE(substr(end_date, 1, 4), '') || ')'
                               ELSE ''
                           END
                       WHEN role_code = 'employment' THEN organization_name
                   END,
                   '; '
               ) AS employments_summary,
               GROUP_CONCAT(
                   CASE WHEN source_system = 'openalex' THEN COALESCE(role_label, organization_name) END,
                   '; '
               ) AS affiliations_summary
        FROM person_affiliations
        GROUP BY person_id
    ),
    alts_agg AS (
        SELECT person_id,
               GROUP_CONCAT(raw_name, '; ') AS display_name_alternatives
        FROM person_aliases
        WHERE alias_kind <> 'canonical'
        GROUP BY person_id
    )
    SELECT p.person_id AS id,
           p.full_name,
           p.normalized_name,
           p.email,
           p.phone AS telefone,
           p.academic_title AS titulacao,
           p.biography AS bio,
           p.role_category AS categoria_principal,
           p.department AS departamento,
           p.is_student_representative,
           CASE WHEN p.orcid IS NOT NULL THEN 'https://orcid.org/' || p.orcid END AS orcid_url,
           p.openalex_id,
           p.profile_url,
           p.lattes_url,
           p.google_scholar_url,
           p.repec_url,
           p.linkedin_url,
           p.website_url,
           p.photo_url,
           p.works_count AS works_count_openalex,
           p.cited_by_count AS cited_by_count_openalex,
           p.awards_count,
           p.h_index,
           p.i10_index,
           p.two_year_mean_citedness AS two_yr_mean_citedness,
           p.consistency_score,
           p.primary_topic,
           p.primary_field,
           p.primary_domain,
           p.topics_summary,
           p.educations_summary,
           p.fundings_summary,
           aff.first_seen_year,
           aff.last_seen_year,
           aff.employments_summary,
           aff.affiliations_summary,
           alts.display_name_alternatives
    FROM persons p
    LEFT JOIN aff_agg aff ON aff.person_id = p.person_id
    LEFT JOIN alts_agg alts ON alts.person_id = p.person_id
    WHERE p.is_fea_faculty = 1
    ORDER BY p.full_name ASC
"""


class FacultyQueries:
    """Direct read queries and cached lookup snapshots over the 13-table schema."""

    def __init__(self, db_path: Path, overrides: FacultyOverrides) -> None:
        self.db_path = db_path
        self.overrides = overrides
        self._faculty_cache: list[dict[str, Any]] | None = None
        self._faculty_targets_cache: list[dict[str, Any]] | None = None

    def invalidate_cache(self) -> None:
        """Clear cached lookup snapshots after person, affiliation, or alias mutations."""
        self._faculty_cache = None
        self._faculty_targets_cache = None

    def get_faculty_lookup(
        self, conn: sqlite3.Connection
    ) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
        """Return `(all_persons, by_id, by_canonical_normalized_name)` cached across batch writes."""
        if self._faculty_cache is None:
            rows = conn.execute(
                """
                SELECT p.person_id AS id,
                       p.full_name,
                       p.normalized_name,
                       GROUP_CONCAT(pa.raw_name, '; ') AS all_names
                FROM persons p
                LEFT JOIN person_aliases pa ON pa.person_id = p.person_id
                GROUP BY p.person_id, p.full_name, p.normalized_name
                """
            ).fetchall()
            self._faculty_cache = []
            for r in rows:
                cands = [r["full_name"], r["normalized_name"]]
                if r["all_names"]:
                    cands.extend(x.strip() for x in str(r["all_names"]).split(";") if x.strip())
                self._faculty_cache.append(
                    {
                        "id": int(r["id"]),
                        "full_name": r["full_name"],
                        "normalized_name": r["normalized_name"],
                        "candidates": list(dict.fromkeys(cands)),
                    }
                )
        by_id = {e["id"]: e for e in self._faculty_cache}
        by_norm: dict[str, dict[str, Any]] = {}
        for e in self._faculty_cache:
            for c in e["candidates"]:
                cnorm = self.overrides.canonicalize_name(c)
                if cnorm and cnorm not in by_norm:
                    by_norm[cnorm] = e
        return self._faculty_cache, by_id, by_norm

    def list_faculty_targets(self, *, include_student_representatives: bool = False) -> list[dict[str, Any]]:
        """Return lean cached faculty projection for Stage 1 collectors."""
        if self._faculty_targets_cache is None:
            with sqlite_unit_of_work(self.db_path) as conn:
                rows = conn.execute(_TARGET_PROJECTION_SQL).fetchall()
            self._faculty_targets_cache = [dict(r) for r in rows]

        if include_student_representatives:
            return [dict(item) for item in self._faculty_targets_cache]
        return [dict(item) for item in self._faculty_targets_cache if not item["is_student_representative"]]

    def list_faculty(self, *, include_student_representatives: bool = True) -> list[dict[str, Any]]:
        """Project `persons` into enriched faculty dicts for reporting and auditing."""
        with sqlite_unit_of_work(self.db_path) as conn:
            rows = conn.execute(_FULL_FACULTY_SQL).fetchall()

        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if not include_student_representatives and d["is_student_representative"]:
                continue
            d["categoria_principal"] = d.get("categoria_principal") or "Docente"
            d["display_name_alternatives"] = d.get("display_name_alternatives") or None
            d["completeness_score"] = compute_faculty_completeness_score(d)
            result.append(d)
        return result

    def list_mentored_students(self, *, degree_levels: list[str] | None = None) -> list[dict[str, Any]]:
        """Return distinct `(student, mentor, degree_level)` edges from `works` + `work_contributions`."""
        clauses = ["w.work_type = 'thesis'"]
        params: list[Any] = []
        levels = [normalize_degree_level_code(lvl) for lvl in (degree_levels or []) if lvl and lvl.strip()]
        if levels:
            placeholders = ", ".join("?" for _ in levels)
            clauses.append(f"w.degree_level IN ({placeholders})")
            params.extend(levels)

        sql = f"""
            SELECT stu.normalized_person_name AS student_normalized_name,
                   MAX(stu.raw_person_name) AS student_name,
                   MAX(stu.person_id) AS student_faculty_id,
                   MAX(p_stu.openalex_id) AS student_openalex_id,
                   MAX(w.program_name) AS student_department,
                   MAX(w.program_name) AS student_program,
                   w.degree_level,
                   MIN(COALESCE(CAST(substr(w.defense_date, 1, 4) AS INTEGER), w.publication_year)) AS defense_year,
                   adv.person_id AS mentor_faculty_id,
                   MAX(p_adv.full_name) AS mentor_name,
                   MAX(adv.role) AS mentor_role,
                   MAX(p_adv.openalex_id) AS faculty_openalex_id
            FROM works w
            JOIN work_contributions adv
              ON adv.work_id = w.work_id
             AND adv.role IN ('advisor', 'co_advisor')
             AND adv.person_id IS NOT NULL
            JOIN persons p_adv ON p_adv.person_id = adv.person_id
            JOIN work_contributions stu
              ON stu.work_id = w.work_id
             AND stu.role = 'author'
            LEFT JOIN persons p_stu ON p_stu.person_id = stu.person_id
            WHERE {' AND '.join(clauses)}
            GROUP BY stu.normalized_person_name, adv.person_id, w.degree_level
            ORDER BY student_name, defense_year, adv.person_id
        """
        with sqlite_unit_of_work(self.db_path) as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def summary_counts(self) -> dict[str, int]:
        """Return row counts across all 13 simplified SQLite tables."""
        return count_tables(self.db_path, ALL_TABLES)
