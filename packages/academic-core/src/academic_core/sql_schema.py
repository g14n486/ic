"""Simplified 13-table STRICT SQLite schema and 3 analytical views."""

from __future__ import annotations

CORE_DOMAIN_TABLES: tuple[str, ...] = (
    "persons",
    "person_aliases",
    "person_affiliations",
    "person_yearly_metrics",
    "venues",
    "works",
    "work_contributions",
    "work_files",
    "courses",
    "course_offerings",
    "course_instructors",
    "source_records",
    "collection_tasks",
)

# Stored in `PRAGMA user_version`. 0 means a database created before versioning existed.
SCHEMA_VERSION = 1

_DATE_CHECK_FMT = "{col} GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date({col}) IS {col}"
_TS_CHECK_FMT = (
    "{col} GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' "
    "AND strftime('%Y-%m-%dT%H:%M:%SZ', {col}) IS {col}"
)

_PERSONS_DDL = f"""
CREATE TABLE IF NOT EXISTS persons (
    person_id                 INTEGER NOT NULL,
    full_name                 TEXT    NOT NULL,
    normalized_name           TEXT    NOT NULL,
    is_fea_faculty            INTEGER NOT NULL DEFAULT 1,
    is_student_representative INTEGER NOT NULL DEFAULT 0,
    department                TEXT    NULL,
    department_code           TEXT    NULL,
    role_category             TEXT    NULL,
    academic_title            TEXT    NULL,
    email                     TEXT    NULL,
    phone                     TEXT    NULL,
    biography                 TEXT    NULL,
    orcid                     TEXT    NULL,
    openalex_id               TEXT    NULL,
    lattes_id                 TEXT    NULL,
    profile_url               TEXT    NULL,
    lattes_url                TEXT    NULL,
    photo_url                 TEXT    NULL,
    website_url               TEXT    NULL,
    google_scholar_url        TEXT    NULL,
    repec_url                 TEXT    NULL,
    linkedin_url              TEXT    NULL,
    primary_topic             TEXT    NULL,
    primary_field             TEXT    NULL,
    primary_domain            TEXT    NULL,
    topics_summary            TEXT    NULL,
    educations_summary        TEXT    NULL,
    fundings_summary          TEXT    NULL,
    works_count               INTEGER NULL,
    cited_by_count            INTEGER NULL,
    awards_count              INTEGER NULL,
    h_index                   INTEGER NULL,
    i10_index                 INTEGER NULL,
    two_year_mean_citedness   REAL    NULL,
    consistency_score         REAL    NOT NULL DEFAULT 0.35,
    discovery_source          TEXT    NOT NULL,
    created_at                TEXT    NOT NULL,
    updated_at                TEXT    NOT NULL,
    CONSTRAINT pk_persons PRIMARY KEY (person_id),
    CONSTRAINT chk_persons_full_name CHECK (trim(full_name) <> ''),
    CONSTRAINT chk_persons_norm_name CHECK (normalized_name <> ''),
    CONSTRAINT chk_persons_is_fea CHECK (is_fea_faculty IN (0, 1)),
    CONSTRAINT chk_persons_is_sr CHECK (is_student_representative IN (0, 1)),
    CONSTRAINT chk_persons_email CHECK (
        email IS NULL
        OR (instr(email, ' ') = 0 AND instr(email, '@') > 1 AND instr(substr(email, instr(email, '@') + 1), '.') > 1)
    ),
    CONSTRAINT chk_persons_orcid CHECK (
        orcid IS NULL
        OR orcid GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9X]'
    ),
    CONSTRAINT chk_persons_openalex CHECK (
        openalex_id IS NULL OR (openalex_id GLOB 'A[0-9]*' AND length(openalex_id) >= 2)
    ),
    CONSTRAINT chk_persons_consistency CHECK (consistency_score BETWEEN -1.0 AND 1.0),
    CONSTRAINT chk_persons_created_at CHECK ({_TS_CHECK_FMT.format(col='created_at')}),
    CONSTRAINT chk_persons_updated_at CHECK ({_TS_CHECK_FMT.format(col='updated_at')})
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_orcid ON persons (orcid) WHERE orcid IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_openalex ON persons (openalex_id) WHERE openalex_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_persons_lattes ON persons (lattes_id) WHERE lattes_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_persons_normalized_name ON persons (normalized_name);
CREATE INDEX IF NOT EXISTS idx_persons_department_code ON persons (department_code);
CREATE INDEX IF NOT EXISTS idx_persons_is_fea_faculty ON persons (is_fea_faculty);

CREATE TABLE IF NOT EXISTS person_aliases (
    alias_id        INTEGER NOT NULL,
    person_id       INTEGER NOT NULL,
    raw_name        TEXT    NOT NULL,
    normalized_name TEXT    NOT NULL,
    alias_kind      TEXT    NOT NULL DEFAULT 'source_spelling',
    source_system   TEXT    NOT NULL,
    CONSTRAINT pk_person_aliases PRIMARY KEY (alias_id),
    CONSTRAINT uq_person_aliases_person_norm UNIQUE (person_id, normalized_name),
    CONSTRAINT fk_person_aliases_persons FOREIGN KEY (person_id) REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT chk_person_aliases_raw CHECK (trim(raw_name) <> ''),
    CONSTRAINT chk_person_aliases_norm CHECK (normalized_name <> '' AND normalized_name = trim(normalized_name))
) STRICT;
CREATE INDEX IF NOT EXISTS idx_person_aliases_norm ON person_aliases (normalized_name);
CREATE INDEX IF NOT EXISTS idx_person_aliases_person ON person_aliases (person_id);

CREATE TABLE IF NOT EXISTS person_affiliations (
    affiliation_id    INTEGER NOT NULL,
    person_id         INTEGER NOT NULL,
    department_code   TEXT    NULL,
    organization_name TEXT    NOT NULL,
    role_code         TEXT    NOT NULL,
    role_label        TEXT    NULL,
    start_date        TEXT    NULL,
    end_date          TEXT    NULL,
    source_system     TEXT    NOT NULL,
    source_url        TEXT    NULL,
    CONSTRAINT pk_person_affiliations PRIMARY KEY (affiliation_id),
    CONSTRAINT fk_person_affiliations_persons FOREIGN KEY (person_id) REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT chk_person_affiliations_start CHECK (start_date IS NULL OR ({_DATE_CHECK_FMT.format(col='start_date')})),
    CONSTRAINT chk_person_affiliations_end CHECK (end_date IS NULL OR ({_DATE_CHECK_FMT.format(col='end_date')})),
    CONSTRAINT chk_person_affiliations_period CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date)
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_person_affiliations_natural
    ON person_affiliations (
        person_id, organization_name, role_code, COALESCE(start_date, ''), COALESCE(role_label, '')
    );
CREATE INDEX IF NOT EXISTS idx_person_affiliations_person ON person_affiliations (person_id);
CREATE INDEX IF NOT EXISTS idx_person_affiliations_dept ON person_affiliations (department_code);
CREATE INDEX IF NOT EXISTS idx_person_affiliations_role ON person_affiliations (role_code);

CREATE TABLE IF NOT EXISTS person_yearly_metrics (
    person_id      INTEGER NOT NULL,
    year           INTEGER NOT NULL,
    works_count    INTEGER NOT NULL,
    oa_works_count INTEGER NOT NULL,
    cited_by_count INTEGER NOT NULL,
    source_system  TEXT    NOT NULL,
    observed_at    TEXT    NOT NULL,
    CONSTRAINT pk_person_yearly_metrics PRIMARY KEY (person_id, source_system, year),
    CONSTRAINT fk_person_yearly_metrics_persons FOREIGN KEY (person_id) REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT chk_person_yearly_metrics_year CHECK (year BETWEEN 1900 AND 2100),
    CONSTRAINT chk_person_yearly_metrics_counts CHECK (
        works_count >= 0 AND cited_by_count >= 0 AND oa_works_count BETWEEN 0 AND works_count
    ),
    CONSTRAINT chk_person_yearly_metrics_obs CHECK ({_TS_CHECK_FMT.format(col='observed_at')})
) STRICT;
"""

_WORKS_DDL = f"""
CREATE TABLE IF NOT EXISTS venues (
    venue_id           INTEGER NOT NULL,
    name               TEXT    NOT NULL,
    normalized_name    TEXT    NOT NULL,
    venue_type         TEXT    NOT NULL DEFAULT 'other',
    issn               TEXT    NULL,
    eissn              TEXT    NULL,
    openalex_id        TEXT    NULL,
    publisher_name     TEXT    NULL,
    qualis_stratum     TEXT    NULL,
    sjr_quartile       TEXT    NULL,
    sjr_score          REAL    NULL,
    discovery_source   TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL,
    CONSTRAINT pk_venues PRIMARY KEY (venue_id),
    CONSTRAINT chk_venues_name CHECK (trim(name) <> ''),
    CONSTRAINT chk_venues_issn CHECK (
        issn IS NULL OR issn GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9X]'
    ),
    CONSTRAINT chk_venues_eissn CHECK (
        eissn IS NULL OR eissn GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9X]'
    ),
    CONSTRAINT chk_venues_qualis CHECK (
        qualis_stratum IS NULL OR qualis_stratum IN ('A1', 'A2', 'A3', 'A4', 'B1', 'B2', 'B3', 'B4', 'B5', 'C')
    ),
    CONSTRAINT chk_venues_sjr_q CHECK (sjr_quartile IS NULL OR sjr_quartile IN ('Q1', 'Q2', 'Q3', 'Q4')),
    CONSTRAINT chk_venues_sjr_score CHECK (sjr_score IS NULL OR sjr_score >= 0.0),
    CONSTRAINT chk_venues_updated_at CHECK ({_TS_CHECK_FMT.format(col='updated_at')})
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_venues_issn ON venues (issn) WHERE issn IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_venues_eissn ON venues (eissn) WHERE eissn IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_venues_openalex ON venues (openalex_id) WHERE openalex_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_venues_normalized_name ON venues (normalized_name);

CREATE TABLE IF NOT EXISTS works (
    work_id                   INTEGER NOT NULL,
    title                     TEXT    NOT NULL,
    normalized_title          TEXT    NOT NULL,
    work_type                 TEXT    NOT NULL,
    publication_year          INTEGER NULL,
    publication_date          TEXT    NULL,
    language                  TEXT    NULL,
    venue_id                  INTEGER NULL,
    publisher_name            TEXT    NULL,
    volume                    TEXT    NULL,
    issue                     TEXT    NULL,
    first_page                TEXT    NULL,
    last_page                 TEXT    NULL,
    doi                       TEXT    NULL,
    openalex_id               TEXT    NULL,
    isbn                      TEXT    NULL,
    pmcid                     TEXT    NULL,
    arxiv_id                  TEXT    NULL,
    source_url                TEXT    NULL,
    abstract                  TEXT    NULL,
    abstract_source           TEXT    NULL,
    tldr                      TEXT    NULL,
    keywords                  TEXT    NULL,
    jel_codes                 TEXT    NULL,
    primary_topic             TEXT    NULL,
    topics                    TEXT    NULL,
    sdgs                      TEXT    NULL,
    grants                    TEXT    NULL,
    referenced_works          TEXT    NULL,
    degree_level              TEXT    NULL,
    program_name              TEXT    NULL,
    defense_date              TEXT    NULL,
    page_count                INTEGER NULL,
    oa_status                 TEXT    NOT NULL DEFAULT 'unknown',
    oa_version                TEXT    NULL,
    license_url               TEXT    NULL,
    cited_by_count            INTEGER NOT NULL DEFAULT 0,
    reference_count           INTEGER NULL,
    fwci                      REAL    NULL,
    retrieval_status          TEXT    NOT NULL DEFAULT 'pending',
    is_faculty_work           INTEGER NOT NULL DEFAULT 0,
    has_doi_resolved_by_title INTEGER NOT NULL DEFAULT 0,
    has_title_match_only      INTEGER NOT NULL DEFAULT 0,
    consistency_score         REAL    NOT NULL DEFAULT 0.0,
    discovery_source          TEXT    NOT NULL,
    created_at                TEXT    NOT NULL,
    updated_at                TEXT    NOT NULL,
    CONSTRAINT pk_works PRIMARY KEY (work_id),
    CONSTRAINT fk_works_venues FOREIGN KEY (venue_id) REFERENCES venues (venue_id) ON DELETE SET NULL,
    CONSTRAINT chk_works_title CHECK (trim(title) <> ''),
    CONSTRAINT chk_works_type CHECK (
        work_type IN ('journal_article', 'working_paper', 'conference_paper', 'book', 'book_chapter', 'thesis', 'report', 'other')
    ),
    CONSTRAINT chk_works_year CHECK (publication_year IS NULL OR publication_year BETWEEN 1900 AND 2100),
    CONSTRAINT chk_works_date CHECK (publication_date IS NULL OR ({_DATE_CHECK_FMT.format(col='publication_date')})),
    CONSTRAINT chk_works_defense_date CHECK (defense_date IS NULL OR ({_DATE_CHECK_FMT.format(col='defense_date')})),
    CONSTRAINT chk_works_doi CHECK (
        doi IS NULL OR (doi LIKE '10.%/%' AND doi = lower(doi) AND instr(doi, ' ') = 0)
    ),
    CONSTRAINT chk_works_openalex CHECK (
        openalex_id IS NULL OR (openalex_id GLOB 'W[0-9]*' AND length(openalex_id) >= 2)
    ),
    CONSTRAINT chk_works_oa_status CHECK (oa_status IN ('gold', 'green', 'hybrid', 'bronze', 'diamond', 'closed', 'unknown')),
    CONSTRAINT chk_works_retrieval_status CHECK (retrieval_status IN ('pending', 'downloaded', 'metadata_only', 'not_collected')),
    CONSTRAINT chk_works_is_faculty CHECK (is_faculty_work IN (0, 1)),
    CONSTRAINT chk_works_doi_resolved CHECK (has_doi_resolved_by_title IN (0, 1)),
    CONSTRAINT chk_works_title_only CHECK (has_title_match_only IN (0, 1)),
    CONSTRAINT chk_works_consistency CHECK (consistency_score BETWEEN -1.0 AND 1.0),
    CONSTRAINT chk_works_created_at CHECK ({_TS_CHECK_FMT.format(col='created_at')}),
    CONSTRAINT chk_works_updated_at CHECK ({_TS_CHECK_FMT.format(col='updated_at')})
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_works_doi ON works (doi) WHERE doi IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_works_openalex ON works (openalex_id) WHERE openalex_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_works_venue ON works (venue_id);
CREATE INDEX IF NOT EXISTS idx_works_year ON works (publication_year);
CREATE INDEX IF NOT EXISTS idx_works_type ON works (work_type);
CREATE INDEX IF NOT EXISTS idx_works_retrieval_status ON works (retrieval_status);
CREATE INDEX IF NOT EXISTS idx_works_faculty ON works (is_faculty_work);
CREATE INDEX IF NOT EXISTS idx_works_title_year ON works (normalized_title, publication_year);

CREATE TABLE IF NOT EXISTS work_contributions (
    contribution_id        INTEGER NOT NULL,
    work_id                INTEGER NOT NULL,
    person_id              INTEGER NULL,
    role                   TEXT    NOT NULL DEFAULT 'author',
    position               INTEGER NULL,
    is_corresponding       INTEGER NOT NULL DEFAULT 0,
    raw_person_name        TEXT    NOT NULL,
    normalized_person_name TEXT    NOT NULL,
    raw_affiliation        TEXT    NULL,
    match_method           TEXT    NULL,
    match_confidence       REAL    NULL,
    source_system          TEXT    NOT NULL,
    CONSTRAINT pk_work_contributions PRIMARY KEY (contribution_id),
    CONSTRAINT fk_work_contributions_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_contributions_persons FOREIGN KEY (person_id) REFERENCES persons (person_id) ON DELETE RESTRICT,
    CONSTRAINT chk_work_contributions_role CHECK (role IN ('author', 'advisor', 'co_advisor')),
    CONSTRAINT chk_work_contributions_pos CHECK (position IS NULL OR position >= 1),
    CONSTRAINT chk_work_contributions_corr CHECK (is_corresponding IN (0, 1)),
    CONSTRAINT chk_work_contributions_raw CHECK (trim(raw_person_name) <> ''),
    CONSTRAINT chk_work_contributions_norm CHECK (normalized_person_name <> ''),
    CONSTRAINT chk_work_contributions_conf CHECK (match_confidence IS NULL OR match_confidence BETWEEN -1.0 AND 1.0)
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_work_contributions_work_role_person
    ON work_contributions (work_id, role, person_id) WHERE person_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_work_contributions_work_role_norm
    ON work_contributions (work_id, role, normalized_person_name);
CREATE INDEX IF NOT EXISTS idx_work_contributions_work ON work_contributions (work_id);
CREATE INDEX IF NOT EXISTS idx_work_contributions_person ON work_contributions (person_id);
CREATE INDEX IF NOT EXISTS idx_work_contributions_norm ON work_contributions (normalized_person_name);
CREATE INDEX IF NOT EXISTS idx_work_contributions_role ON work_contributions (role);

CREATE TABLE IF NOT EXISTS work_files (
    work_file_id         INTEGER NOT NULL,
    work_id              INTEGER NOT NULL,
    file_format          TEXT    NOT NULL,
    sha256               TEXT    NOT NULL,
    byte_size            INTEGER NOT NULL,
    storage_path         TEXT    NOT NULL,
    source_url           TEXT    NOT NULL,
    final_url            TEXT    NULL,
    source_system        TEXT    NOT NULL,
    retrieval_method     TEXT    NOT NULL,
    http_status          INTEGER NULL,
    content_type         TEXT    NULL,
    retrieved_at         TEXT    NOT NULL,
    extracted_page_count INTEGER NULL,
    extracted_word_count INTEGER NULL,
    text_extracted_at    TEXT    NULL,
    CONSTRAINT pk_work_files PRIMARY KEY (work_file_id),
    CONSTRAINT uq_work_files_work_sha256 UNIQUE (work_id, sha256),
    CONSTRAINT uq_work_files_storage_path UNIQUE (storage_path),
    CONSTRAINT fk_work_files_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT chk_work_files_format CHECK (file_format IN ('pdf', 'xml', 'html', 'txt')),
    CONSTRAINT chk_work_files_sha256 CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    CONSTRAINT chk_work_files_size CHECK (byte_size > 0),
    CONSTRAINT chk_work_files_http CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    CONSTRAINT chk_work_files_retrieved CHECK ({_TS_CHECK_FMT.format(col='retrieved_at')}),
    CONSTRAINT chk_work_files_extracted CHECK (text_extracted_at IS NULL OR ({_TS_CHECK_FMT.format(col='text_extracted_at')}))
) STRICT;
CREATE INDEX IF NOT EXISTS idx_work_files_work ON work_files (work_id);
"""

_COURSES_DDL = f"""
CREATE TABLE IF NOT EXISTS courses (
    course_id         INTEGER NOT NULL,
    course_code       TEXT    NOT NULL,
    version_number    INTEGER NOT NULL DEFAULT 0,
    course_level      TEXT    NOT NULL,
    department_code   TEXT    NOT NULL DEFAULT 'usp.fea.eae',
    title             TEXT    NOT NULL,
    title_en          TEXT    NULL,
    credits_lecture   INTEGER NULL,
    credits_work      INTEGER NULL,
    total_hours       INTEGER NULL,
    course_type       TEXT    NULL,
    activation_date   TEXT    NULL,
    deactivation_date TEXT    NULL,
    objectives        TEXT    NULL,
    syllabus_summary  TEXT    NULL,
    program_text      TEXT    NULL,
    evaluation_text   TEXT    NULL,
    bibliography_text TEXT    NULL,
    source_system     TEXT    NOT NULL,
    source_url        TEXT    NOT NULL,
    CONSTRAINT pk_courses PRIMARY KEY (course_id),
    CONSTRAINT uq_courses_code_version UNIQUE (course_code, version_number),
    CONSTRAINT chk_courses_code CHECK (course_code <> '' AND course_code = upper(course_code) AND course_code NOT GLOB '*[^A-Z0-9]*'),
    CONSTRAINT chk_courses_ver CHECK (version_number >= 0),
    CONSTRAINT chk_courses_level CHECK (course_level IN ('undergraduate', 'graduate')),
    CONSTRAINT chk_courses_act CHECK (activation_date IS NULL OR ({_DATE_CHECK_FMT.format(col='activation_date')})),
    CONSTRAINT chk_courses_deact CHECK (deactivation_date IS NULL OR ({_DATE_CHECK_FMT.format(col='deactivation_date')})),
    CONSTRAINT chk_courses_period CHECK (activation_date IS NULL OR deactivation_date IS NULL OR deactivation_date >= activation_date)
) STRICT;
CREATE INDEX IF NOT EXISTS idx_courses_code ON courses (course_code);

CREATE TABLE IF NOT EXISTS course_offerings (
    offering_id    INTEGER NOT NULL,
    course_code    TEXT    NOT NULL,
    offering_code  TEXT    NOT NULL,
    course_level   TEXT    NOT NULL DEFAULT 'undergraduate',
    year           INTEGER NULL,
    start_date     TEXT    NULL,
    end_date       TEXT    NULL,
    offering_type  TEXT    NULL,
    schedule_text  TEXT    NULL,
    source_system  TEXT    NOT NULL,
    source_url     TEXT    NOT NULL,
    CONSTRAINT pk_course_offerings PRIMARY KEY (offering_id),
    CONSTRAINT uq_course_offerings_code_off UNIQUE (course_code, offering_code),
    CONSTRAINT chk_course_offerings_level CHECK (course_level IN ('undergraduate', 'graduate')),
    CONSTRAINT chk_course_offerings_year CHECK (year IS NULL OR year BETWEEN 1900 AND 2100),
    CONSTRAINT chk_course_offerings_start CHECK (start_date IS NULL OR ({_DATE_CHECK_FMT.format(col='start_date')})),
    CONSTRAINT chk_course_offerings_end CHECK (end_date IS NULL OR ({_DATE_CHECK_FMT.format(col='end_date')})),
    CONSTRAINT chk_course_offerings_period CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date)
) STRICT;
CREATE INDEX IF NOT EXISTS idx_course_offerings_code ON course_offerings (course_code);
CREATE INDEX IF NOT EXISTS idx_course_offerings_year ON course_offerings (year);

CREATE TABLE IF NOT EXISTS course_instructors (
    instructor_id       INTEGER NOT NULL,
    person_id           INTEGER NOT NULL,
    course_code         TEXT    NOT NULL,
    version_number      INTEGER NULL,
    offering_code       TEXT    NULL,
    role                TEXT    NOT NULL,
    raw_instructor_name TEXT    NULL,
    source_system       TEXT    NOT NULL,
    CONSTRAINT pk_course_instructors PRIMARY KEY (instructor_id),
    CONSTRAINT fk_course_instructors_persons FOREIGN KEY (person_id) REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT chk_course_instructors_role CHECK (role IN ('version_responsible', 'offering_instructor', 'offering_responsible'))
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_course_instructors_natural
    ON course_instructors (person_id, course_code, COALESCE(version_number, -1), COALESCE(offering_code, ''));
CREATE INDEX IF NOT EXISTS idx_course_instructors_person ON course_instructors (person_id);
CREATE INDEX IF NOT EXISTS idx_course_instructors_code ON course_instructors (course_code);
"""

_PROVENANCE_AND_TASKS_DDL = f"""
CREATE TABLE IF NOT EXISTS source_records (
    source_record_id INTEGER NOT NULL,
    subject_type     TEXT    NOT NULL,
    subject_id       INTEGER NOT NULL,
    source_system    TEXT    NOT NULL,
    source_key       TEXT    NOT NULL,
    source_url       TEXT    NULL,
    raw_label        TEXT    NULL,
    id_provider      TEXT    NULL,
    external_id      TEXT    NULL,
    detail           TEXT    NULL,
    first_seen_at    TEXT    NOT NULL,
    last_seen_at     TEXT    NOT NULL,
    CONSTRAINT pk_source_records PRIMARY KEY (source_record_id),
    CONSTRAINT uq_source_records_natural UNIQUE (source_system, subject_type, source_key),
    CONSTRAINT chk_source_records_subject_type CHECK (subject_type IN ('person', 'work', 'venue', 'course')),
    CONSTRAINT chk_source_records_first CHECK ({_TS_CHECK_FMT.format(col='first_seen_at')}),
    CONSTRAINT chk_source_records_last CHECK ({_TS_CHECK_FMT.format(col='last_seen_at')} AND last_seen_at >= first_seen_at)
) STRICT;
CREATE INDEX IF NOT EXISTS idx_source_records_subject ON source_records (subject_type, subject_id);
CREATE INDEX IF NOT EXISTS idx_source_records_ext_id ON source_records (subject_type, id_provider, external_id) WHERE external_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS collection_tasks (
    task_id        INTEGER NOT NULL,
    run_id         INTEGER NOT NULL,
    pipeline_stage TEXT    NOT NULL,
    source_system  TEXT    NOT NULL,
    task_type      TEXT    NOT NULL,
    subject_type   TEXT    NULL,
    subject_id     INTEGER NULL,
    target_key     TEXT    NULL,
    status         TEXT    NOT NULL,
    reason_code    TEXT    NULL,
    detail         TEXT    NULL,
    attempted_at   TEXT    NOT NULL,
    CONSTRAINT pk_collection_tasks PRIMARY KEY (task_id),
    CONSTRAINT chk_collection_tasks_target CHECK ((subject_id IS NOT NULL) <> (target_key IS NOT NULL)),
    CONSTRAINT chk_collection_tasks_status CHECK (status IN ('collected', 'no_data', 'not_collected')),
    CONSTRAINT chk_collection_tasks_reason CHECK ((status = 'not_collected') = (reason_code IS NOT NULL)),
    CONSTRAINT chk_collection_tasks_attempted CHECK ({_TS_CHECK_FMT.format(col='attempted_at')})
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_collection_tasks_run_target
    ON collection_tasks (
        run_id, source_system, task_type, COALESCE(subject_id, -1), COALESCE(target_key, '')
    );
CREATE INDEX IF NOT EXISTS idx_collection_tasks_latest
    ON collection_tasks (source_system, task_type, subject_id, target_key, attempted_at DESC, task_id DESC);
CREATE INDEX IF NOT EXISTS idx_collection_tasks_subject ON collection_tasks (subject_type, subject_id);
"""

_VIEWS_DDL = """
CREATE VIEW IF NOT EXISTS v_faculty_works AS
SELECT p.person_id,
       p.full_name,
       p.department,
       p.department_code,
       p.is_fea_faculty,
       p.orcid,
       wc.role,
       wc.position,
       w.work_id,
       w.title,
       w.work_type,
       w.publication_year,
       w.publication_date,
       w.doi,
       w.openalex_id AS openalex_work_id,
       v.name AS venue_name,
       v.issn,
       v.qualis_stratum,
       v.sjr_quartile,
       v.sjr_score,
       w.cited_by_count,
       w.fwci,
       w.oa_status,
       w.retrieval_status,
       w.discovery_source
FROM persons p
JOIN work_contributions wc ON wc.person_id = p.person_id
JOIN works w ON w.work_id = wc.work_id
LEFT JOIN venues v ON v.venue_id = w.venue_id;

CREATE VIEW IF NOT EXISTS v_mentorships AS
SELECT w.work_id AS thesis_work_id,
       w.title AS thesis_title,
       w.degree_level,
       w.program_name,
       COALESCE(CAST(substr(w.defense_date, 1, 4) AS INTEGER), w.publication_year) AS defense_year,
       adv.person_id AS advisor_person_id,
       p_adv.full_name AS advisor_name,
       adv.role AS advisor_role,
       stu.person_id AS student_person_id,
       COALESCE(p_stu.full_name, stu.raw_person_name) AS student_name,
       stu.normalized_person_name AS student_normalized_name,
       w.discovery_source,
       CASE
           WHEN stu.person_id IS NULL THEN 0
           ELSE (
               SELECT COUNT(DISTINCT later.work_id)
               FROM work_contributions later
               WHERE later.person_id = stu.person_id
                 AND later.work_id <> w.work_id
           )
       END AS subsequent_work_count,
       CASE
           WHEN stu.person_id IS NULL THEN 0
           ELSE (
               SELECT COUNT(DISTINCT later.work_id)
               FROM work_contributions later
               JOIN work_contributions co
                 ON co.work_id = later.work_id
                AND co.person_id = adv.person_id
               WHERE later.person_id = stu.person_id
                 AND later.work_id <> w.work_id
           )
       END AS advisor_coauthored_work_count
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
WHERE w.work_type = 'thesis';

CREATE VIEW IF NOT EXISTS v_faculty_summary AS
WITH active_faculty AS (
    SELECT p.person_id,
           p.full_name,
           p.department,
           p.department_code,
           p.role_category,
           p.orcid,
           p.openalex_id,
           p.h_index,
           p.cited_by_count
    FROM persons p
    WHERE p.is_fea_faculty = 1
      AND p.is_student_representative = 0
),
works_per_person AS (
    SELECT wc.person_id,
           COUNT(DISTINCT wc.work_id) AS work_count,
           COUNT(DISTINCT CASE WHEN w.oa_status NOT IN ('closed', 'unknown') THEN wc.work_id END) AS open_access_work_count,
           COUNT(DISTINCT CASE WHEN v.qualis_stratum IN ('A1', 'A2', 'A3', 'A4') THEN wc.work_id END) AS qualis_a_work_count
    FROM work_contributions wc
    JOIN works w ON w.work_id = wc.work_id
    LEFT JOIN venues v ON v.venue_id = w.venue_id
    WHERE wc.role = 'author'
      AND wc.person_id IN (SELECT person_id FROM active_faculty)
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
      AND wc.person_id IN (SELECT person_id FROM active_faculty)
    GROUP BY wc.person_id
),
teaching_per_person AS (
    SELECT ci.person_id,
           COUNT(DISTINCT ci.course_code) AS course_count
    FROM course_instructors ci
    WHERE ci.person_id IN (SELECT person_id FROM active_faculty)
    GROUP BY ci.person_id
)
SELECT af.person_id,
       af.full_name,
       af.department,
       af.department_code,
       af.role_category,
       af.orcid,
       af.openalex_id,
       af.h_index,
       af.cited_by_count,
       COALESCE(wp.work_count, 0) AS work_count,
       COALESCE(wp.open_access_work_count, 0) AS open_access_work_count,
       COALESCE(wp.qualis_a_work_count, 0) AS qualis_a_work_count,
       COALESCE(ap.masters_advised_count, 0) AS masters_advised_count,
       COALESCE(ap.doctorates_advised_count, 0) AS doctorates_advised_count,
       COALESCE(tp.course_count, 0) AS course_count
FROM active_faculty af
LEFT JOIN works_per_person wp ON wp.person_id = af.person_id
LEFT JOIN advising_per_person ap ON ap.person_id = af.person_id
LEFT JOIN teaching_per_person tp ON tp.person_id = af.person_id;
"""

FULL_SCHEMA_SQL = "\n".join(
    (_PERSONS_DDL, _WORKS_DDL, _COURSES_DDL, _PROVENANCE_AND_TASKS_DDL, _VIEWS_DDL)
)
