"""Discipline, course offering, and instructor persistence for Stage 1."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

from academic_core.db import sqlite_unit_of_work, utc_now_iso
from academic_core.domain_mappings import normalize_source_system_code
from academic_core.person_resolution import PersonResolver
from academic_core.provenance import format_offering_schedule, record_source_evidence
from academic_core.text import (
    clean_discipline_name,
    clean_text,
    extract_publication_year,
    to_precision_date,
)

from .models import CourseOfferingRecord, DisciplineRecord

_CODE_ALNUM_RE = re.compile(r"[^A-Z0-9]")


class CourseStore:
    """Persists USP courses, offerings, weekly schedules, and resolved instructors."""

    def __init__(
        self,
        db_path: Path,
        resolver: PersonResolver,
        *,
        on_mutate: Callable[[], None] | None = None,
    ) -> None:
        self.db_path = db_path
        self.resolver = resolver
        self._on_mutate = on_mutate or (lambda: None)

    def upsert_discipline(
        self,
        record: DisciplineRecord,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        """Upsert a `courses` syllabus-version record cleanly."""
        code = _CODE_ALNUM_RE.sub("", clean_text(record.code).upper())
        if not code:
            return None
        level = "graduate" if str(record.level or "").lower().startswith("pos") else "undergraduate"
        src_sys = "janus" if level == "graduate" else "jupiterweb"
        ver_raw = clean_text(record.version)
        ver_num = int(ver_raw) if ver_raw.isdigit() else 0
        act_d, _ = to_precision_date(record.activated_date)
        deact_d, _ = to_precision_date(record.deactivated_date)
        if act_d and deact_d and deact_d < act_d:
            deact_d = None
        now = utc_now_iso()

        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            active_conn.execute(
                """
                INSERT INTO courses (
                    course_code, version_number, course_level, department_code, title, title_en,
                    credits_lecture, credits_work, total_hours, course_type,
                    activation_date, deactivation_date, objectives, syllabus_summary,
                    program_text, evaluation_text, bibliography_text, source_system, source_url
                ) VALUES (?, ?, ?, 'usp.fea.eae', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(course_code, version_number) DO UPDATE SET
                    title = COALESCE(NULLIF(excluded.title, ''), courses.title),
                    title_en = COALESCE(NULLIF(excluded.title_en, ''), courses.title_en),
                    credits_lecture = COALESCE(excluded.credits_lecture, courses.credits_lecture),
                    credits_work = COALESCE(excluded.credits_work, courses.credits_work),
                    total_hours = COALESCE(excluded.total_hours, courses.total_hours),
                    course_type = COALESCE(NULLIF(excluded.course_type, ''), courses.course_type),
                    activation_date = COALESCE(excluded.activation_date, courses.activation_date),
                    deactivation_date = COALESCE(excluded.deactivation_date, courses.deactivation_date),
                    objectives = COALESCE(NULLIF(excluded.objectives, ''), courses.objectives),
                    syllabus_summary = COALESCE(NULLIF(excluded.syllabus_summary, ''), courses.syllabus_summary),
                    program_text = COALESCE(NULLIF(excluded.program_text, ''), courses.program_text),
                    evaluation_text = COALESCE(NULLIF(excluded.evaluation_text, ''), courses.evaluation_text),
                    bibliography_text = COALESCE(NULLIF(excluded.bibliography_text, ''), courses.bibliography_text)
                """,
                (
                    code,
                    ver_num,
                    level,
                    clean_discipline_name(code, record.raw_name) or code,
                    clean_text(record.name_en) or None,
                    record.credits_lecture,
                    record.credits_work,
                    record.total_hours,
                    clean_text(record.discipline_type) or None,
                    act_d,
                    deact_d,
                    clean_text(record.objectives) or None,
                    clean_text(record.summary_program) or None,
                    clean_text(record.program) or None,
                    clean_text(record.evaluation) or None,
                    clean_text(record.bibliography) or None,
                    src_sys,
                    clean_text(record.source_url),
                ),
            )
            course_id = int(
                active_conn.execute(
                    "SELECT course_id FROM courses WHERE course_code = ? AND version_number = ?",
                    (code, ver_num),
                ).fetchone()[0]
            )
            record_source_evidence(
                active_conn,
                subject_type="course",
                subject_id=course_id,
                source_system=src_sys,
                source_key=f"{code}:v{ver_num}",
                source_url=record.source_url,
                raw_label=record.raw_name or code,
                now_iso=now,
            )
            return course_id

    def save_course_version_teacher(
        self,
        *,
        course_id: int,
        version: str,
        person_id: int,
        source_system_code: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Link an instructor to a specific course syllabus version."""
        ver_num = int(version) if str(version).strip().isdigit() else 0
        src = normalize_source_system_code(source_system_code, fallback="fea_portal")
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            row = active_conn.execute(
                "SELECT course_code FROM courses WHERE course_id = ?",
                (course_id,),
            ).fetchone()
            if not row:
                return
            active_conn.execute(
                """
                INSERT OR IGNORE INTO course_instructors (
                    person_id, course_code, version_number, offering_code, role, source_system
                ) VALUES (?, ?, ?, NULL, 'version_responsible', ?)
                """,
                (person_id, str(row[0]), ver_num, src),
            )

    def save_course_offerings(
        self,
        offerings: list[CourseOfferingRecord],
        *,
        course_level: str = "undergraduate",
        source_system_code: str = "jupiterweb",
        name_filter: str = "",
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """Persist course offerings, weekly schedules JSON, and resolved instructors."""
        if not offerings:
            return 0
        saved_links = 0
        src = normalize_source_system_code(source_system_code, fallback="fea_portal")
        needle = name_filter.strip().lower()
        now = utc_now_iso()

        with (
            sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn,
            self.resolver.session(active_conn),
        ):
            for off in offerings:
                code = _CODE_ALNUM_RE.sub("", off.course_code.upper())
                if not code:
                    continue
                sd, _ = to_precision_date(off.start_date)
                ed, _ = to_precision_date(off.end_date)
                if sd and ed and ed < sd:
                    ed = None
                year = extract_publication_year(sd) or extract_publication_year(off.offering_code)
                schedule_text = format_offering_schedule(
                    (int(wd), st, et) for wd, st, et in off.sessions if 1 <= wd <= 7 and et > st
                )
                active_conn.execute(
                    """
                    INSERT OR IGNORE INTO course_offerings (
                        course_code, offering_code, course_level, year,
                        start_date, end_date, offering_type, schedule_text, source_system, source_url
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        code,
                        off.offering_code,
                        course_level,
                        year,
                        sd,
                        ed,
                        clean_text(off.offering_type) or None,
                        schedule_text,
                        src,
                        off.source_url,
                    ),
                )
                for teacher_name, is_resp in off.instructors:
                    if needle and needle not in teacher_name.lower():
                        continue
                    outcome = self.resolver.resolve_person(
                        active_conn,
                        raw_name=teacher_name,
                        source_system=src,
                        department_code="usp.fea.eae",
                        allow_create=True,
                        is_fea_faculty=True,
                        now_iso=now,
                    )
                    if outcome.person_id is None:
                        continue
                    role = "offering_responsible" if is_resp else "offering_instructor"
                    active_conn.execute(
                        """
                        INSERT INTO course_instructors (
                            person_id, course_code, version_number, offering_code,
                            role, raw_instructor_name, source_system
                        ) VALUES (?, ?, NULL, ?, ?, ?, ?)
                        ON CONFLICT DO UPDATE SET
                            role = CASE
                                WHEN excluded.role = 'offering_responsible' THEN 'offering_responsible'
                                ELSE course_instructors.role
                            END
                        """,
                        (outcome.person_id, code, off.offering_code, role, teacher_name, src),
                    )
                    saved_links += 1
        self._on_mutate()
        return saved_links
