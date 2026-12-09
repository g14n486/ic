"""Fan-out-safe cross-table analytical queries on the simplified 13-table schema."""

from __future__ import annotations

import sqlite3
from typing import Any


def query_department_faculty_summary(
    conn: sqlite3.Connection,
    *,
    department_code: str = "usp.fea.eae",
    start_year: int = 2015,
    end_year: int = 2024,
) -> list[dict[str, Any]]:
    """Aggregate faculty works, theses advised, and courses taught without M:N fan-out."""
    sql = """
        WITH dept_faculty AS (
            SELECT p.person_id,
                   p.full_name AS display_name,
                   p.orcid
            FROM persons p
            WHERE p.is_fea_faculty = 1
              AND p.is_student_representative = 0
              AND (
                  p.department_code = ?
                  OR EXISTS (
                      SELECT 1 FROM person_affiliations pa
                      WHERE pa.person_id = p.person_id
                        AND pa.department_code = ?
                        AND pa.role_code IN (
                            'faculty_active', 'faculty_senior', 'faculty_emeritus',
                            'coordinator', 'department_head', 'department_vice_head'
                        )
                  )
              )
        ),
        works_per_person AS (
            SELECT wc.person_id,
                   COUNT(DISTINCT wc.work_id) AS work_count,
                   COUNT(DISTINCT CASE WHEN w.oa_status NOT IN ('closed', 'unknown') THEN wc.work_id END) AS open_access_work_count
            FROM work_contributions wc
            JOIN works w ON w.work_id = wc.work_id
            WHERE wc.role = 'author'
              AND wc.person_id IN (SELECT person_id FROM dept_faculty)
              AND w.publication_year BETWEEN ? AND ?
            GROUP BY wc.person_id
        ),
        advising_per_person AS (
            SELECT wc.person_id,
                   COUNT(DISTINCT CASE WHEN w.degree_level IN ('masters', 'professional_masters') THEN w.work_id END) AS masters_advised_count,
                   COUNT(DISTINCT CASE WHEN w.degree_level = 'doctorate' THEN w.work_id END) AS doctorates_advised_count
            FROM work_contributions wc
            JOIN works w ON w.work_id = wc.work_id
            WHERE wc.role IN ('advisor', 'co_advisor')
              AND w.work_type = 'thesis'
              AND wc.person_id IN (SELECT person_id FROM dept_faculty)
            GROUP BY wc.person_id
        ),
        teaching_per_person AS (
            SELECT ci.person_id,
                   COUNT(DISTINCT ci.course_code) AS course_count
            FROM course_instructors ci
            WHERE ci.person_id IN (SELECT person_id FROM dept_faculty)
            GROUP BY ci.person_id
        )
        SELECT df.person_id,
               df.display_name,
               df.orcid,
               COALESCE(wp.work_count, 0) AS work_count,
               COALESCE(wp.open_access_work_count, 0) AS open_access_work_count,
               COALESCE(ap.masters_advised_count, 0) AS masters_advised_count,
               COALESCE(ap.doctorates_advised_count, 0) AS doctorates_advised_count,
               COALESCE(tp.course_count, 0) AS course_count
        FROM dept_faculty df
        LEFT JOIN works_per_person wp ON wp.person_id = df.person_id
        LEFT JOIN advising_per_person ap ON ap.person_id = df.person_id
        LEFT JOIN teaching_per_person tp ON tp.person_id = df.person_id
        ORDER BY work_count DESC, df.display_name ASC
    """
    rows = conn.execute(sql, (department_code, department_code, start_year, end_year)).fetchall()
    return [dict(r) for r in rows]
