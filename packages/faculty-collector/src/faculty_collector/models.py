"""Typed domain records for `collect-faculty` persistence."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class FacultyUpsert:
    full_name: str
    unidade: str | None = None
    departamento: str | None = None
    titulacao: str | None = None
    categoria_principal: str | None = None
    email: str | None = None
    telefone: str | None = None
    bio: str | None = None
    foto_url: str | None = None
    profile_url: str | None = None
    website_url: str | None = None
    lattes_url: str | None = None
    orcid_url: str | None = None
    openalex_id: str | None = None
    google_scholar_url: str | None = None
    repec_url: str | None = None
    works_count_openalex: int | None = None
    cited_by_count_openalex: int | None = None
    awards_count: int | None = None
    display_name_alternatives: list[str] | None = None
    topics: list[dict[str, Any]] | None = None
    h_index: int | None = None
    i10_index: int | None = None
    two_yr_mean_citedness: float | None = None
    affiliations_summary: str | None = None
    is_student_representative: bool | None = None
    educations_summary: str | None = None
    employments_summary: str | None = None
    fundings_summary: str | None = None
    consistency_score: float | None = None
    match_notes: str | None = None
    seen_year: int | None = None


@dataclass(slots=True)
class HistoricalEntry:
    faculty_id: int
    source_name: str
    source_url: str
    record_type: str
    role_or_title: str | None = None
    period_label: str | None = None
    date: str | None = None
    start_year: int | None = None
    end_year: int | None = None
    start_date: str | None = None
    end_date: str | None = None
    works_count: int | None = None
    oa_works_count: int | None = None
    cited_by_count: int | None = None


@dataclass(slots=True)
class DisciplineRecord:
    code: str
    source_url: str
    version: str = ""
    level: str = "graduacao"
    raw_name: str | None = None
    name_en: str | None = None
    credits_lecture: int | None = None
    credits_work: int | None = None
    total_hours: int | None = None
    discipline_type: str | None = None
    activated_date: str | None = None
    deactivated_date: str | None = None
    objectives: str | None = None
    summary_program: str | None = None
    program: str | None = None
    evaluation: str | None = None
    bibliography: str | None = None


@dataclass(slots=True)
class CourseOfferingRecord:
    course_code: str
    offering_code: str
    source_url: str
    start_date: str | None = None
    end_date: str | None = None
    offering_type: str | None = None
    instructors: list[tuple[str, bool]] = field(default_factory=list)
    sessions: list[tuple[int, str, str]] = field(default_factory=list)


@dataclass(slots=True)
class PublicationStub:
    title: str
    faculty_id: int | None = None
    is_faculty_work: bool = True
    external_id: str | None = None
    publication_year: int | None = None
    publication_date: str | None = None
    work_type: str | None = None
    venue: str | None = None
    language: str | None = None
    doi: str | None = None
    url: str | None = None
    cited_by_count: int | None = None
    authors: list[str] = field(default_factory=list)
    discovery_source: str | None = None
    keywords: str | None = None
    abstract: str | None = None
    isbn: str | None = None
    issn: str | None = None
    publisher: str | None = None
    primary_topic: str | None = None
    topics: str | None = None
    sdgs: str | None = None
    fwci: float | None = None
    reference_count: int | None = None
    referenced_works: str | None = None
    grants: str | None = None
    license: str | None = None
    oa_version: str | None = None
    tldr: str | None = None
    author_affiliations: str | None = None
    jel_codes: str | None = None
    consistency_score: float | None = None


@dataclass(slots=True)
class MentorshipLink:
    publication_id: int
    mentor_faculty_id: int
    mentor_name: str
    student_name: str
    mentor_role: str = "orientador"
    student_faculty_id: int | None = None
    student_openalex_id: str | None = None
    student_department: str | None = None
    student_program: str | None = None
    degree_level: str = ""
    defense_year: int | None = None
    relation_type: str = "student_thesis"
    is_mentor_coauthored: bool = False
    consistency_score: float | None = None
    discovery_source: str | None = None
