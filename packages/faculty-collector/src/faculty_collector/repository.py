"""Typed SQLite repository facade delegating to Stage 1 cohesive stores and queries."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from academic_core.config import FacultyOverrides
from academic_core.db import ensure_schema, sqlite_unit_of_work
from academic_core.person_resolution import PersonResolver, seed_overrides_into_db

from .course_store import CourseStore
from .faculty_queries import FacultyQueries
from .faculty_store import FacultyStore
from .models import (
    CourseOfferingRecord,
    DisciplineRecord,
    FacultyUpsert,
    HistoricalEntry,
    MentorshipLink,
    PublicationStub,
)
from .work_store import WorkStore


class FacultyRepository:
    """Typed read/write facade over the simplified `fea_usp_docentes.sqlite` database."""

    def __init__(
        self,
        db_path: Path,
        *,
        overrides: FacultyOverrides | None = None,
        fuzzy_threshold: float = 0.85,
        runner_up_margin: float = 0.10,
        year_window: int = 10,
    ) -> None:
        self.db_path = db_path
        self.overrides = overrides or FacultyOverrides()
        self.resolver = PersonResolver(
            fuzzy_threshold=fuzzy_threshold,
            runner_up_margin=runner_up_margin,
            year_window=year_window,
        )
        ensure_schema(db_path)
        with sqlite_unit_of_work(db_path) as conn:
            seed_overrides_into_db(conn, self.overrides)

        self.queries = FacultyQueries(db_path, self.overrides)
        self.faculty_store = FacultyStore(
            db_path,
            self.overrides,
            self.resolver,
            on_mutate=self.queries.invalidate_cache,
        )
        self.course_store = CourseStore(
            db_path,
            self.resolver,
            on_mutate=self.queries.invalidate_cache,
        )
        self.work_store = WorkStore(
            db_path,
            self.overrides,
            self.resolver,
            self.queries,
        )

    def _invalidate_faculty_cache(self) -> None:
        self.queries.invalidate_cache()

    @contextmanager
    def transaction(self, *, checkpoint_on_close: bool = False) -> Iterator[sqlite3.Connection]:
        """Execute a batch of repository writes within a single SQLite unit-of-work and resolution cache."""
        with (
            sqlite_unit_of_work(self.db_path, checkpoint_on_close=checkpoint_on_close) as conn,
            self.resolver.session(conn),
        ):
            yield conn

    def upsert_faculty(self, record: FacultyUpsert, *, conn: sqlite3.Connection | None = None) -> int:
        return self.faculty_store.upsert_faculty(record, conn=conn)

    def upsert_faculty_batch(
        self,
        records: Sequence[FacultyUpsert],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[int]:
        return self.faculty_store.upsert_faculty_batch(records, conn=conn)

    def merge_faculty_records(
        self,
        source_id: int,
        target_id: int,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.faculty_store.merge_faculty_records(source_id, target_id, conn=conn)

    def add_link(
        self,
        faculty_id: int,
        link_type: str,
        url: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.faculty_store.add_link(faculty_id, link_type, url, conn=conn)

    def add_historical_record(
        self,
        entry: HistoricalEntry,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.faculty_store.add_historical_record(entry, conn=conn)

    def ensure_student_person(
        self,
        *,
        student_name: str,
        openalex_id: str | None = None,
        consistency_score: float = 0.85,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        return self.faculty_store.ensure_student_person(
            student_name=student_name,
            openalex_id=openalex_id,
            consistency_score=consistency_score,
            conn=conn,
        )

    def upsert_discipline(
        self,
        record: DisciplineRecord,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        return self.course_store.upsert_discipline(record, conn=conn)

    def save_course_version_teacher(
        self,
        *,
        course_id: int,
        version: str,
        person_id: int,
        source_system_code: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.course_store.save_course_version_teacher(
            course_id=course_id,
            version=version,
            person_id=person_id,
            source_system_code=source_system_code,
            conn=conn,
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
        return self.course_store.save_course_offerings(
            offerings,
            course_level=course_level,
            source_system_code=source_system_code,
            name_filter=name_filter,
            conn=conn,
        )

    def upsert_publication(
        self,
        stub: PublicationStub,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        return self.work_store.upsert_publication(stub, conn=conn)

    def upsert_publications_batch(
        self,
        stubs: list[PublicationStub],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[int | None]:
        return self.work_store.upsert_publications_batch(stubs, conn=conn)

    def upsert_mentorship_link(
        self,
        link: MentorshipLink,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        return self.work_store.upsert_mentorship_link(link, conn=conn)

    def upsert_mentorships_batch(
        self,
        pairs: list[tuple[PublicationStub, MentorshipLink]],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        return self.work_store.upsert_mentorships_batch(pairs, conn=conn)

    def list_faculty_targets(self, *, include_student_representatives: bool = False) -> list[dict[str, Any]]:
        return self.queries.list_faculty_targets(include_student_representatives=include_student_representatives)

    def list_faculty(self, *, include_student_representatives: bool = True) -> list[dict[str, Any]]:
        return self.queries.list_faculty(include_student_representatives=include_student_representatives)

    def list_mentored_students(self, *, degree_levels: list[str] | None = None) -> list[dict[str, Any]]:
        return self.queries.list_mentored_students(degree_levels=degree_levels)

    def summary_counts(self) -> dict[str, int]:
        return self.queries.summary_counts()
