"""v53 migration of courses, offerings and collection tasks."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any

from ...provenance import (
    format_offering_schedule,
)
from ...text import (
    extract_publication_year,
)


def migrate_courses(src: sqlite3.Connection, dst: sqlite3.Connection) -> tuple[int, int]:
    courses = src.execute(
        """
        SELECT c.course_code, c.course_level, COALESCE(o.organization_code, 'usp.fea.eae') AS dept_code,
               cv.version_number, cv.title, cv.title_en, cv.credits_lecture, cv.credits_work,
               cv.total_hours, cv.course_type, cv.activation_date, cv.deactivation_date,
               cv.objectives, cv.syllabus_summary, cv.program_text, cv.evaluation_text,
               cv.bibliography_text, cv.source_url
        FROM courses c
        JOIN course_versions cv ON cv.course_id = c.course_id
        LEFT JOIN organizations o ON o.organization_id = c.owning_organization_id
        ORDER BY c.course_id, cv.version_number
        """
    ).fetchall()
    for row in courses:
        src_sys = "jupiterweb" if row["course_level"] == "undergraduate" else "janus"
        dst.execute(
            """
            INSERT OR IGNORE INTO courses (
                course_code, version_number, course_level, department_code, title, title_en,
                credits_lecture, credits_work, total_hours, course_type,
                activation_date, deactivation_date, objectives, syllabus_summary,
                program_text, evaluation_text, bibliography_text, source_system, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["course_code"],
                int(row["version_number"]),
                row["course_level"],
                row["dept_code"],
                row["title"],
                row["title_en"],
                row["credits_lecture"],
                row["credits_work"],
                row["total_hours"],
                row["course_type"],
                row["activation_date"],
                row["deactivation_date"],
                row["objectives"],
                row["syllabus_summary"],
                row["program_text"],
                row["evaluation_text"],
                row["bibliography_text"],
                src_sys,
                row["source_url"],
            ),
        )

    sessions_map: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        "SELECT course_id, offering_code, weekday, start_time, end_time FROM course_offering_sessions ORDER BY weekday, start_time"
    ).fetchall():
        sessions_map[(int(row["course_id"]), str(row["offering_code"]))].append(
            {
                "weekday": int(row["weekday"]),
                "start_time": row["start_time"],
                "end_time": row["end_time"],
            }
        )

    offerings = src.execute(
        """
        SELECT co.course_id, c.course_code, c.course_level, co.offering_code,
               co.start_date, co.end_date, co.offering_type, co.source_url
        FROM course_offerings co
        JOIN courses c ON c.course_id = co.course_id
        ORDER BY co.course_id, co.offering_code
        """
    ).fetchall()
    for row in offerings:
        src_sys = "jupiterweb" if row["course_level"] == "undergraduate" else "janus"
        year = extract_publication_year(row["start_date"]) or extract_publication_year(row["offering_code"])
        sched = sessions_map.get((int(row["course_id"]), str(row["offering_code"])), [])
        dst.execute(
            """
            INSERT OR IGNORE INTO course_offerings (
                course_code, offering_code, course_level, year, start_date, end_date,
                offering_type, schedule_text, source_system, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["course_code"],
                row["offering_code"],
                row["course_level"],
                year,
                row["start_date"],
                row["end_date"],
                row["offering_type"],
                format_offering_schedule(sched),
                src_sys,
                row["source_url"],
            ),
        )

    for row in src.execute(
        """
        SELECT cvi.person_id, c.course_code, cvi.version_number, cvi.source_system_code
        FROM course_version_instructors cvi
        JOIN courses c ON c.course_id = cvi.course_id
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO course_instructors (
                person_id, course_code, version_number, offering_code, role, source_system
            ) VALUES (?, ?, ?, NULL, 'version_responsible', ?)
            """,
            (
                int(row["person_id"]),
                row["course_code"],
                int(row["version_number"]),
                row["source_system_code"],
            ),
        )

    for row in src.execute(
        """
        SELECT coi.person_id, c.course_code, coi.offering_code, coi.is_responsible, coi.source_system_code
        FROM course_offering_instructors coi
        JOIN courses c ON c.course_id = coi.course_id
        """
    ).fetchall():
        role = "offering_responsible" if int(row["is_responsible"]) == 1 else "offering_instructor"
        dst.execute(
            """
            INSERT OR IGNORE INTO course_instructors (
                person_id, course_code, version_number, offering_code, role, source_system
            ) VALUES (?, ?, NULL, ?, ?, ?)
            """,
            (
                int(row["person_id"]),
                row["course_code"],
                row["offering_code"],
                role,
                row["source_system_code"],
            ),
        )
    return len(courses), len(offerings)


def migrate_collection_tasks(src: sqlite3.Connection, dst: sqlite3.Connection) -> int:
    rows = src.execute(
        """
        SELECT ct.collection_task_id, ct.collection_run_id, COALESCE(cr.pipeline_stage, 'faculty') AS pipeline_stage,
               ct.source_system_code, ct.collection_task_type_code, ct.entity_id, ct.target_key,
               ct.collection_status, ct.not_collected_reason_code, ct.detail, ct.attempted_at,
               e.entity_type_code
        FROM collection_tasks ct
        LEFT JOIN collection_runs cr ON cr.collection_run_id = ct.collection_run_id
        LEFT JOIN entities e ON e.entity_id = ct.entity_id
        ORDER BY ct.collection_task_id
        """
    ).fetchall()
    for r in rows:
        subj_type = (
            str(r["entity_type_code"])
            if r["entity_type_code"] in ("person", "work", "venue", "course")
            else ("work" if r["collection_task_type_code"] == "work_fulltext" else ("person" if r["entity_id"] is not None else None))
        )
        dst.execute(
            """
            INSERT OR IGNORE INTO collection_tasks (
                run_id, pipeline_stage, source_system, task_type, subject_type,
                subject_id, target_key, status, reason_code, detail, attempted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(r["collection_run_id"]),
                r["pipeline_stage"],
                r["source_system_code"],
                r["collection_task_type_code"],
                subj_type,
                r["entity_id"],
                r["target_key"],
                r["collection_status"],
                r["not_collected_reason_code"],
                r["detail"],
                r["attempted_at"],
            ),
        )
    return len(rows)
