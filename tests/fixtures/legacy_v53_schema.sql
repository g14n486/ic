CREATE TABLE source_systems (
    source_system_code TEXT NOT NULL,
    description        TEXT NOT NULL,
    base_url           TEXT NULL,  -- NULL: non-web source ('manual', 'legacy_sqlite', 'local_fulltext')
    CONSTRAINT pk_source_systems PRIMARY KEY (source_system_code),
    CONSTRAINT chk_source_systems_code CHECK (
        source_system_code <> '' AND source_system_code = lower(source_system_code)
        AND source_system_code NOT GLOB '*[^a-z0-9_]*'
    )
) STRICT;
CREATE TABLE id_providers (
    provider_code               TEXT NOT NULL,
    applicable_entity_type_code TEXT NOT NULL,
    description                 TEXT NOT NULL,
    CONSTRAINT pk_id_providers PRIMARY KEY (provider_code),
    CONSTRAINT uq_id_providers_provider_entity_type UNIQUE (provider_code, applicable_entity_type_code),
    CONSTRAINT chk_id_providers_code CHECK (
        provider_code <> '' AND provider_code = lower(provider_code)
        AND provider_code NOT GLOB '*[^a-z0-9_]*'
    ),
    CONSTRAINT chk_id_providers_entity_type CHECK (
        applicable_entity_type_code IN ('person', 'organization', 'venue', 'work')
    )
) STRICT;
CREATE TABLE variant_types (
    variant_type_code TEXT NOT NULL,
    description       TEXT NOT NULL,
    CONSTRAINT pk_variant_types PRIMARY KEY (variant_type_code),
    CONSTRAINT chk_variant_types_code CHECK (variant_type_code <> '' AND variant_type_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE organization_types (
    organization_type_code TEXT NOT NULL,
    description            TEXT NOT NULL,
    CONSTRAINT pk_organization_types PRIMARY KEY (organization_type_code),
    CONSTRAINT chk_organization_types_code CHECK (organization_type_code <> '' AND organization_type_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE venue_types (
    venue_type_code TEXT NOT NULL,
    description     TEXT NOT NULL,
    CONSTRAINT pk_venue_types PRIMARY KEY (venue_type_code),
    CONSTRAINT chk_venue_types_code CHECK (venue_type_code <> '' AND venue_type_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE work_types (
    work_type_code TEXT NOT NULL,
    description    TEXT NOT NULL,
    CONSTRAINT pk_work_types PRIMARY KEY (work_type_code),
    CONSTRAINT chk_work_types_code CHECK (work_type_code <> '' AND work_type_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE degree_levels (
    degree_level_code TEXT NOT NULL,
    description       TEXT NOT NULL,
    CONSTRAINT pk_degree_levels PRIMARY KEY (degree_level_code),
    CONSTRAINT chk_degree_levels_code CHECK (degree_level_code <> '' AND degree_level_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE affiliation_roles (
    affiliation_role_code TEXT NOT NULL,
    description           TEXT NOT NULL,
    CONSTRAINT pk_affiliation_roles PRIMARY KEY (affiliation_role_code),
    CONSTRAINT chk_affiliation_roles_code CHECK (affiliation_role_code <> '' AND affiliation_role_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE web_link_types (
    web_link_type_code TEXT NOT NULL,
    description        TEXT NOT NULL,
    CONSTRAINT pk_web_link_types PRIMARY KEY (web_link_type_code),
    CONSTRAINT chk_web_link_types_code CHECK (web_link_type_code <> '' AND web_link_type_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE file_formats (
    file_format_code TEXT NOT NULL,
    description      TEXT NOT NULL,
    CONSTRAINT pk_file_formats PRIMARY KEY (file_format_code),
    CONSTRAINT chk_file_formats_code CHECK (file_format_code <> '' AND file_format_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE retrieval_methods (
    retrieval_method_code TEXT NOT NULL,
    description           TEXT NOT NULL,
    CONSTRAINT pk_retrieval_methods PRIMARY KEY (retrieval_method_code),
    CONSTRAINT chk_retrieval_methods_code CHECK (retrieval_method_code <> '' AND retrieval_method_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE ranking_systems (
    ranking_system_code TEXT NOT NULL,
    description         TEXT NOT NULL,
    CONSTRAINT pk_ranking_systems PRIMARY KEY (ranking_system_code),
    CONSTRAINT chk_ranking_systems_code CHECK (ranking_system_code <> '' AND ranking_system_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE collection_task_types (
    collection_task_type_code TEXT NOT NULL,
    description               TEXT NOT NULL,
    CONSTRAINT pk_collection_task_types PRIMARY KEY (collection_task_type_code),
    CONSTRAINT chk_collection_task_types_code CHECK (collection_task_type_code <> '' AND collection_task_type_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE not_collected_reasons (
    not_collected_reason_code TEXT NOT NULL,
    description               TEXT NOT NULL,
    CONSTRAINT pk_not_collected_reasons PRIMARY KEY (not_collected_reason_code),
    CONSTRAINT chk_not_collected_reasons_code CHECK (not_collected_reason_code <> '' AND not_collected_reason_code NOT GLOB '*[^a-z0-9_]*')
) STRICT;
CREATE TABLE entities (
    entity_id        INTEGER NOT NULL,
    entity_type_code TEXT    NOT NULL,
    created_at       TEXT    NOT NULL,
    CONSTRAINT pk_entities PRIMARY KEY (entity_id),
    CONSTRAINT uq_entities_id_type UNIQUE (entity_id, entity_type_code),
    CONSTRAINT chk_entities_entity_type CHECK (entity_type_code IN ('person', 'organization', 'venue', 'work')),
    CONSTRAINT chk_entities_created_at CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', created_at) IS created_at)
) STRICT;
CREATE TABLE persons (
    person_id        INTEGER NOT NULL,
    entity_type_code TEXT    NOT NULL DEFAULT 'person',
    email            TEXT    NULL,  -- NULL: no source publishes institutional email
    phone            TEXT    NULL,  -- NULL: no source publishes phone
    academic_title   TEXT    NULL,  -- NULL: no titulacao recorded
    biography        TEXT    NULL,  -- NULL: no biography collected
    updated_at       TEXT    NOT NULL,
    CONSTRAINT pk_persons PRIMARY KEY (person_id),
    CONSTRAINT fk_persons_entities FOREIGN KEY (person_id, entity_type_code)
        REFERENCES entities (entity_id, entity_type_code) ON DELETE CASCADE,
    CONSTRAINT chk_persons_entity_type CHECK (entity_type_code = 'person'),
    CONSTRAINT chk_persons_email CHECK (
        email IS NULL
        OR (instr(email, ' ') = 0 AND instr(email, '@') > 1 AND instr(substr(email, instr(email, '@') + 1), '.') > 1)
    ),
    CONSTRAINT chk_persons_updated_at CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', updated_at) IS updated_at)
) STRICT;
CREATE TABLE organizations (
    organization_id        INTEGER NOT NULL,
    entity_type_code       TEXT    NOT NULL DEFAULT 'organization',
    organization_type_code TEXT    NOT NULL,
    parent_organization_id INTEGER NULL,  -- NULL: root/top-level institution
    organization_code      TEXT    NULL,  -- NULL: external org; internal e.g. 'usp.fea.eae'
    acronym                TEXT    NULL,  -- NULL: no acronym
    country_code           TEXT    NULL,  -- NULL: country unknown
    updated_at             TEXT    NOT NULL,
    CONSTRAINT pk_organizations PRIMARY KEY (organization_id),
    CONSTRAINT uq_organizations_code UNIQUE (organization_code),
    CONSTRAINT fk_organizations_entities FOREIGN KEY (organization_id, entity_type_code)
        REFERENCES entities (entity_id, entity_type_code) ON DELETE CASCADE,
    CONSTRAINT fk_organizations_organization_types FOREIGN KEY (organization_type_code)
        REFERENCES organization_types (organization_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_organizations_parent FOREIGN KEY (parent_organization_id)
        REFERENCES organizations (organization_id) ON DELETE RESTRICT,
    CONSTRAINT chk_organizations_entity_type CHECK (entity_type_code = 'organization'),
    CONSTRAINT chk_organizations_not_own_parent CHECK (parent_organization_id IS NULL OR parent_organization_id <> organization_id),
    CONSTRAINT chk_organizations_code CHECK (organization_code IS NULL OR (organization_code <> '' AND organization_code NOT GLOB '*[^a-z0-9._]*')),
    CONSTRAINT chk_organizations_country CHECK (country_code IS NULL OR (length(country_code) = 2 AND country_code = upper(country_code) AND country_code NOT GLOB '*[^A-Z]*')),
    CONSTRAINT chk_organizations_updated_at CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', updated_at) IS updated_at)
) STRICT;
CREATE INDEX idx_organizations_type ON organizations (organization_type_code);
CREATE INDEX idx_organizations_parent ON organizations (parent_organization_id);
CREATE TABLE venues (
    venue_id                  INTEGER NOT NULL,
    entity_type_code          TEXT    NOT NULL DEFAULT 'venue',
    venue_type_code           TEXT    NOT NULL,
    publisher_organization_id INTEGER NULL,  -- NULL: publisher unknown
    updated_at                TEXT    NOT NULL,
    CONSTRAINT pk_venues PRIMARY KEY (venue_id),
    CONSTRAINT fk_venues_entities FOREIGN KEY (venue_id, entity_type_code)
        REFERENCES entities (entity_id, entity_type_code) ON DELETE CASCADE,
    CONSTRAINT fk_venues_venue_types FOREIGN KEY (venue_type_code)
        REFERENCES venue_types (venue_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_venues_publisher FOREIGN KEY (publisher_organization_id)
        REFERENCES organizations (organization_id) ON DELETE SET NULL,
    CONSTRAINT chk_venues_entity_type CHECK (entity_type_code = 'venue'),
    CONSTRAINT chk_venues_updated_at CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', updated_at) IS updated_at)
) STRICT;
CREATE INDEX idx_venues_type ON venues (venue_type_code);
CREATE INDEX idx_venues_publisher ON venues (publisher_organization_id);
CREATE TABLE works (
    work_id                     INTEGER NOT NULL,
    entity_type_code            TEXT    NOT NULL DEFAULT 'work',
    work_type_code              TEXT    NOT NULL,
    publication_date            TEXT    NULL,  -- NULL: undated in every source
    publication_date_precision  TEXT    NULL,  -- NULL iff publication_date IS NULL
    language_code               TEXT    NULL,  -- NULL: language unknown
    venue_id                    INTEGER NULL,  -- NULL: unpublished or venue unknown
    publisher_organization_id   INTEGER NULL,  -- NULL: publisher unknown
    volume                      TEXT    NULL,
    issue                       TEXT    NULL,
    first_page                  TEXT    NULL,
    last_page                   TEXT    NULL,
    abstract                    TEXT    NULL,
    abstract_source_system_code TEXT    NULL,  -- NULL iff abstract IS NULL
    tldr                        TEXT    NULL,
    oa_status                   TEXT    NOT NULL DEFAULT 'unknown',
    oa_version                  TEXT    NULL,
    license_url                 TEXT    NULL,
    source_url                  TEXT    NULL,
    discovery_source_system_code TEXT   NOT NULL,
    is_faculty_attributed       INTEGER NOT NULL DEFAULT 0,
    has_doi_resolved_by_title   INTEGER NOT NULL DEFAULT 0,
    has_title_match_only        INTEGER NOT NULL DEFAULT 0,
    consistency_score_bps       INTEGER NOT NULL DEFAULT 0,
    created_at                  TEXT    NOT NULL,
    updated_at                  TEXT    NOT NULL,
    CONSTRAINT pk_works PRIMARY KEY (work_id),
    CONSTRAINT uq_works_id_type UNIQUE (work_id, work_type_code),
    CONSTRAINT fk_works_entities FOREIGN KEY (work_id, entity_type_code)
        REFERENCES entities (entity_id, entity_type_code) ON DELETE CASCADE,
    CONSTRAINT fk_works_work_types FOREIGN KEY (work_type_code)
        REFERENCES work_types (work_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_works_venues FOREIGN KEY (venue_id)
        REFERENCES venues (venue_id) ON DELETE SET NULL,
    CONSTRAINT fk_works_publisher FOREIGN KEY (publisher_organization_id)
        REFERENCES organizations (organization_id) ON DELETE SET NULL,
    CONSTRAINT fk_works_abstract_source FOREIGN KEY (abstract_source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT fk_works_discovery_source FOREIGN KEY (discovery_source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_works_entity_type CHECK (entity_type_code = 'work'),
    CONSTRAINT chk_works_date_pair CHECK ((publication_date IS NULL) = (publication_date_precision IS NULL)),
    CONSTRAINT chk_works_date_fmt CHECK (publication_date IS NULL OR (publication_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(publication_date) IS publication_date)),
    CONSTRAINT chk_works_date_precision CHECK (publication_date_precision IS NULL OR publication_date_precision IN ('day', 'month', 'year')),
    CONSTRAINT chk_works_date_trunc CHECK (
        publication_date_precision IS NULL
        OR publication_date_precision = 'day'
        OR (publication_date_precision = 'month' AND substr(publication_date, 9, 2) = '01')
        OR (publication_date_precision = 'year' AND substr(publication_date, 6, 5) = '01-01')
    ),
    CONSTRAINT chk_works_language CHECK (language_code IS NULL OR (length(language_code) BETWEEN 2 AND 3 AND language_code = lower(language_code))),
    CONSTRAINT chk_works_abstract_source CHECK ((abstract IS NULL) = (abstract_source_system_code IS NULL)),
    CONSTRAINT chk_works_oa_status CHECK (oa_status IN ('gold', 'green', 'hybrid', 'bronze', 'diamond', 'closed', 'unknown')),
    CONSTRAINT chk_works_is_faculty CHECK (is_faculty_attributed IN (0, 1)),
    CONSTRAINT chk_works_has_doi_resolved CHECK (has_doi_resolved_by_title IN (0, 1)),
    CONSTRAINT chk_works_has_title_match CHECK (has_title_match_only IN (0, 1)),
    CONSTRAINT chk_works_consistency_bps CHECK (consistency_score_bps BETWEEN -10000 AND 10000),
    CONSTRAINT chk_works_created_at CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', created_at) IS created_at),
    CONSTRAINT chk_works_updated_at CHECK (updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', updated_at) IS updated_at)
) STRICT;
CREATE INDEX idx_works_type ON works (work_type_code);
CREATE INDEX idx_works_venue ON works (venue_id);
CREATE INDEX idx_works_publisher ON works (publisher_organization_id);
CREATE INDEX idx_works_abstract_source ON works (abstract_source_system_code);
CREATE INDEX idx_works_discovery_source ON works (discovery_source_system_code);
CREATE INDEX idx_works_publication_date ON works (publication_date);
CREATE INDEX idx_works_faculty_attr ON works (is_faculty_attributed);
CREATE TABLE theses (
    work_id                 INTEGER NOT NULL,
    work_type_code          TEXT    NOT NULL DEFAULT 'thesis',
    degree_level_code       TEXT    NOT NULL,
    program_organization_id INTEGER NULL,  -- NULL: program unresolved
    raw_program_name        TEXT    NULL,  -- NULL: program not stated
    defense_date            TEXT    NULL,  -- NULL: exact defense date unknown (year in works.publication_date)
    page_count              INTEGER NULL,
    CONSTRAINT pk_theses PRIMARY KEY (work_id),
    CONSTRAINT fk_theses_works FOREIGN KEY (work_id, work_type_code)
        REFERENCES works (work_id, work_type_code) ON DELETE CASCADE,
    CONSTRAINT fk_theses_degree_levels FOREIGN KEY (degree_level_code)
        REFERENCES degree_levels (degree_level_code) ON DELETE RESTRICT,
    CONSTRAINT fk_theses_program FOREIGN KEY (program_organization_id)
        REFERENCES organizations (organization_id) ON DELETE RESTRICT,
    CONSTRAINT chk_theses_work_type CHECK (work_type_code = 'thesis'),
    CONSTRAINT chk_theses_defense_date CHECK (defense_date IS NULL OR (defense_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(defense_date) IS defense_date)),
    CONSTRAINT chk_theses_page_count CHECK (page_count IS NULL OR page_count > 0)
) STRICT;
CREATE INDEX idx_theses_degree ON theses (degree_level_code);
CREATE INDEX idx_theses_program ON theses (program_organization_id);
CREATE TABLE name_variants (
    name_variant_id    INTEGER NOT NULL,
    entity_id          INTEGER NOT NULL,
    raw_name           TEXT    NOT NULL,
    normalized_name    TEXT    NOT NULL,
    variant_type_code  TEXT    NOT NULL,
    source_system_code TEXT    NOT NULL,
    language_code      TEXT    NULL,  -- NULL: language-neutral
    is_canonical       INTEGER NOT NULL DEFAULT 0,
    first_seen_at      TEXT    NOT NULL,
    CONSTRAINT pk_name_variants PRIMARY KEY (name_variant_id),
    CONSTRAINT uq_name_variants_entity_normalized UNIQUE (entity_id, normalized_name),
    CONSTRAINT fk_name_variants_entities FOREIGN KEY (entity_id)
        REFERENCES entities (entity_id) ON DELETE CASCADE,
    CONSTRAINT fk_name_variants_variant_types FOREIGN KEY (variant_type_code)
        REFERENCES variant_types (variant_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_name_variants_source_systems FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_name_variants_raw_name CHECK (trim(raw_name) <> ''),
    CONSTRAINT chk_name_variants_normalized CHECK (
        normalized_name <> '' AND normalized_name = trim(normalized_name)
        AND normalized_name NOT GLOB '*[^a-z0-9 ]*'
        AND normalized_name NOT LIKE '%  %'
    ),
    CONSTRAINT chk_name_variants_language CHECK (language_code IS NULL OR (length(language_code) BETWEEN 2 AND 3 AND language_code = lower(language_code))),
    CONSTRAINT chk_name_variants_is_canonical CHECK (is_canonical IN (0, 1)),
    CONSTRAINT chk_name_variants_canonical_pair CHECK ((is_canonical = 1) = (variant_type_code = 'canonical')),
    CONSTRAINT chk_name_variants_first_seen CHECK (first_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', first_seen_at) IS first_seen_at)
) STRICT;
CREATE UNIQUE INDEX uq_name_variants_one_canonical ON name_variants (entity_id) WHERE is_canonical = 1;
CREATE INDEX idx_name_variants_entity ON name_variants (entity_id);
CREATE INDEX idx_name_variants_normalized ON name_variants (normalized_name);
CREATE INDEX idx_name_variants_type ON name_variants (variant_type_code);
CREATE INDEX idx_name_variants_source ON name_variants (source_system_code);
CREATE TABLE external_ids (
    provider_code        TEXT    NOT NULL,
    external_id          TEXT    NOT NULL,
    entity_id            INTEGER NOT NULL,
    entity_type_code     TEXT    NOT NULL,
    match_method         TEXT    NOT NULL,
    match_confidence_bps INTEGER NOT NULL,
    source_system_code   TEXT    NOT NULL,
    is_verified          INTEGER NOT NULL DEFAULT 0,
    first_seen_at        TEXT    NOT NULL,
    CONSTRAINT pk_external_ids PRIMARY KEY (provider_code, external_id),
    CONSTRAINT fk_external_ids_entities FOREIGN KEY (entity_id, entity_type_code)
        REFERENCES entities (entity_id, entity_type_code) ON DELETE CASCADE,
    CONSTRAINT fk_external_ids_id_providers FOREIGN KEY (provider_code, entity_type_code)
        REFERENCES id_providers (provider_code, applicable_entity_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_external_ids_source_systems FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_external_ids_match_method CHECK (match_method IN (
        'source_asserted', 'exact_external_id', 'exact_name_context',
        'fuzzy_name_context', 'manual_review', 'legacy_migration'
    )),
    CONSTRAINT chk_external_ids_confidence_bps CHECK (match_confidence_bps BETWEEN -10000 AND 10000),
    CONSTRAINT chk_external_ids_trimmed CHECK (external_id <> '' AND external_id = trim(external_id)),
    CONSTRAINT chk_external_ids_is_verified CHECK (is_verified IN (0, 1)),
    CONSTRAINT chk_external_ids_orcid CHECK (
        provider_code <> 'orcid'
        OR external_id GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9X]'
    ),
    CONSTRAINT chk_external_ids_doi CHECK (
        provider_code <> 'doi'
        OR (external_id LIKE '10.%/%' AND external_id = lower(external_id) AND instr(external_id, ' ') = 0)
    ),
    CONSTRAINT chk_external_ids_openalex_author CHECK (
        provider_code <> 'openalex_author' OR (external_id GLOB 'A[0-9]*' AND length(external_id) >= 2)
    ),
    CONSTRAINT chk_external_ids_openalex_work CHECK (
        provider_code <> 'openalex_work' OR (external_id GLOB 'W[0-9]*' AND length(external_id) >= 2)
    ),
    CONSTRAINT chk_external_ids_issn CHECK (
        provider_code <> 'issn' OR external_id GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9X]'
    ),
    CONSTRAINT chk_external_ids_first_seen CHECK (first_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', first_seen_at) IS first_seen_at)
) STRICT;
CREATE INDEX idx_external_ids_entity ON external_ids (entity_id, entity_type_code);
CREATE INDEX idx_external_ids_provider_type ON external_ids (provider_code, entity_type_code);
CREATE INDEX idx_external_ids_source ON external_ids (source_system_code);
CREATE UNIQUE INDEX uq_external_ids_single_valued
    ON external_ids (entity_id, provider_code) WHERE provider_code IN ('orcid', 'lattes', 'ror');
CREATE TABLE entity_merges (
    merged_entity_id    INTEGER NOT NULL,
    surviving_entity_id INTEGER NOT NULL,
    merge_reason        TEXT    NOT NULL,
    merged_at           TEXT    NOT NULL,
    CONSTRAINT pk_entity_merges PRIMARY KEY (merged_entity_id),
    CONSTRAINT fk_entity_merges_surviving FOREIGN KEY (surviving_entity_id)
        REFERENCES entities (entity_id) ON DELETE RESTRICT,
    CONSTRAINT chk_entity_merges_distinct CHECK (merged_entity_id <> surviving_entity_id),
    CONSTRAINT chk_entity_merges_merged_at CHECK (merged_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', merged_at) IS merged_at)
) STRICT;
CREATE INDEX idx_entity_merges_surviving ON entity_merges (surviving_entity_id);
CREATE TABLE affiliations (
    affiliation_id        INTEGER NOT NULL,
    person_id             INTEGER NOT NULL,
    organization_id       INTEGER NOT NULL,
    affiliation_role_code TEXT    NOT NULL,
    role_label            TEXT    NULL,
    start_date            TEXT    NULL,
    start_date_precision  TEXT    NULL,
    end_date              TEXT    NULL,
    end_date_precision    TEXT    NULL,
    source_system_code    TEXT    NOT NULL,
    source_url            TEXT    NULL,
    CONSTRAINT pk_affiliations PRIMARY KEY (affiliation_id),
    CONSTRAINT fk_affiliations_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_affiliations_organizations FOREIGN KEY (organization_id)
        REFERENCES organizations (organization_id) ON DELETE RESTRICT,
    CONSTRAINT fk_affiliations_roles FOREIGN KEY (affiliation_role_code)
        REFERENCES affiliation_roles (affiliation_role_code) ON DELETE RESTRICT,
    CONSTRAINT fk_affiliations_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_affiliations_start_pair CHECK ((start_date IS NULL) = (start_date_precision IS NULL)),
    CONSTRAINT chk_affiliations_end_pair CHECK ((end_date IS NULL) = (end_date_precision IS NULL)),
    CONSTRAINT chk_affiliations_start_fmt CHECK (start_date IS NULL OR (start_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(start_date) IS start_date)),
    CONSTRAINT chk_affiliations_end_fmt CHECK (end_date IS NULL OR (end_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(end_date) IS end_date)),
    CONSTRAINT chk_affiliations_prec CHECK (
        (start_date_precision IS NULL OR start_date_precision IN ('day', 'month', 'year'))
        AND (end_date_precision IS NULL OR end_date_precision IN ('day', 'month', 'year'))
    ),
    CONSTRAINT chk_affiliations_period CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date)
) STRICT;
CREATE UNIQUE INDEX uq_affiliations_person_org_role_start
    ON affiliations (person_id, organization_id, affiliation_role_code, COALESCE(start_date, ''));
CREATE INDEX idx_affiliations_person ON affiliations (person_id);
CREATE INDEX idx_affiliations_org ON affiliations (organization_id);
CREATE INDEX idx_affiliations_role ON affiliations (affiliation_role_code);
CREATE INDEX idx_affiliations_source ON affiliations (source_system_code);
CREATE TABLE person_degrees (
    person_degree_id            INTEGER NOT NULL,
    person_id                   INTEGER NOT NULL,
    degree_level_code           TEXT    NULL,
    institution_organization_id INTEGER NULL,
    raw_institution_name        TEXT    NOT NULL,
    degree_title                TEXT    NULL,
    start_year                  INTEGER NULL,
    end_year                    INTEGER NULL,
    source_system_code          TEXT    NOT NULL,
    CONSTRAINT pk_person_degrees PRIMARY KEY (person_degree_id),
    CONSTRAINT fk_person_degrees_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_person_degrees_levels FOREIGN KEY (degree_level_code)
        REFERENCES degree_levels (degree_level_code) ON DELETE RESTRICT,
    CONSTRAINT fk_person_degrees_institution FOREIGN KEY (institution_organization_id)
        REFERENCES organizations (organization_id) ON DELETE RESTRICT,
    CONSTRAINT fk_person_degrees_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_person_degrees_years CHECK (
        (start_year IS NULL OR start_year BETWEEN 1900 AND 2100)
        AND (end_year IS NULL OR end_year BETWEEN 1900 AND 2100)
        AND (start_year IS NULL OR end_year IS NULL OR end_year >= start_year)
    )
) STRICT;
CREATE UNIQUE INDEX uq_person_degrees_natural
    ON person_degrees (person_id, COALESCE(degree_title, ''), raw_institution_name, COALESCE(start_year, -1), COALESCE(end_year, -1));
CREATE INDEX idx_person_degrees_person ON person_degrees (person_id);
CREATE INDEX idx_person_degrees_level ON person_degrees (degree_level_code);
CREATE INDEX idx_person_degrees_institution ON person_degrees (institution_organization_id);
CREATE INDEX idx_person_degrees_source ON person_degrees (source_system_code);
CREATE TABLE person_fundings (
    person_funding_id     INTEGER NOT NULL,
    person_id             INTEGER NOT NULL,
    raw_title             TEXT    NOT NULL,
    raw_organization_name TEXT    NULL,
    start_year            INTEGER NULL,
    end_year              INTEGER NULL,
    source_system_code    TEXT    NOT NULL,
    CONSTRAINT pk_person_fundings PRIMARY KEY (person_funding_id),
    CONSTRAINT fk_person_fundings_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_person_fundings_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_person_fundings_years CHECK (
        (start_year IS NULL OR start_year BETWEEN 1900 AND 2100)
        AND (end_year IS NULL OR end_year BETWEEN 1900 AND 2100)
        AND (start_year IS NULL OR end_year IS NULL OR end_year >= start_year)
    )
) STRICT;
CREATE UNIQUE INDEX uq_person_fundings_natural
    ON person_fundings (person_id, raw_title, COALESCE(raw_organization_name, ''), COALESCE(start_year, -1));
CREATE INDEX idx_person_fundings_person ON person_fundings (person_id);
CREATE INDEX idx_person_fundings_source ON person_fundings (source_system_code);
CREATE TABLE person_web_links (
    person_id          INTEGER NOT NULL,
    web_link_type_code TEXT    NOT NULL,
    url                TEXT    NOT NULL,
    source_system_code TEXT    NOT NULL,
    CONSTRAINT pk_person_web_links PRIMARY KEY (person_id, web_link_type_code, url),
    CONSTRAINT fk_person_web_links_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_person_web_links_types FOREIGN KEY (web_link_type_code)
        REFERENCES web_link_types (web_link_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_person_web_links_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_person_web_links_url CHECK (url LIKE 'http://%' OR url LIKE 'https://%')
) STRICT;
CREATE INDEX idx_person_web_links_type ON person_web_links (web_link_type_code);
CREATE INDEX idx_person_web_links_source ON person_web_links (source_system_code);
CREATE TABLE person_metric_snapshots (
    person_id                     INTEGER NOT NULL,
    source_system_code            TEXT    NOT NULL,
    observed_date                 TEXT    NOT NULL,
    works_count                   INTEGER NOT NULL,
    cited_by_count                INTEGER NOT NULL,
    awards_count                  INTEGER NULL,
    h_index                       INTEGER NULL,
    i10_index                     INTEGER NULL,
    two_year_mean_citedness_milli INTEGER NULL,
    CONSTRAINT pk_person_metric_snapshots PRIMARY KEY (person_id, source_system_code, observed_date),
    CONSTRAINT fk_person_metric_snapshots_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_person_metric_snapshots_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_person_metric_snapshots_date CHECK (observed_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(observed_date) IS observed_date),
    CONSTRAINT chk_person_metric_snapshots_non_neg CHECK (
        works_count >= 0 AND cited_by_count >= 0
        AND (awards_count IS NULL OR awards_count >= 0)
        AND (h_index IS NULL OR h_index >= 0)
        AND (i10_index IS NULL OR i10_index >= 0)
        AND (two_year_mean_citedness_milli IS NULL OR two_year_mean_citedness_milli >= 0)
    )
) STRICT;
CREATE INDEX idx_person_metric_snapshots_source ON person_metric_snapshots (source_system_code);
CREATE TABLE person_yearly_metrics (
    person_id          INTEGER NOT NULL,
    source_system_code TEXT    NOT NULL,
    metric_year        INTEGER NOT NULL,
    works_count        INTEGER NOT NULL,
    oa_works_count     INTEGER NOT NULL,
    cited_by_count     INTEGER NOT NULL,
    observed_at        TEXT    NOT NULL,
    CONSTRAINT pk_person_yearly_metrics PRIMARY KEY (person_id, source_system_code, metric_year),
    CONSTRAINT fk_person_yearly_metrics_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_person_yearly_metrics_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_person_yearly_metrics_year CHECK (metric_year BETWEEN 1900 AND 2100),
    CONSTRAINT chk_person_yearly_metrics_counts CHECK (
        works_count >= 0 AND cited_by_count >= 0 AND oa_works_count BETWEEN 0 AND works_count
    ),
    CONSTRAINT chk_person_yearly_metrics_obs CHECK (observed_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', observed_at) IS observed_at)
) STRICT;
CREATE INDEX idx_person_yearly_metrics_source ON person_yearly_metrics (source_system_code);
CREATE TABLE research_topics (
    research_topic_id        INTEGER NOT NULL,
    source_system_code       TEXT    NOT NULL,
    source_topic_key         TEXT    NOT NULL,
    display_name             TEXT    NOT NULL,
    topic_level              TEXT    NOT NULL,
    parent_research_topic_id INTEGER NULL,
    CONSTRAINT pk_research_topics PRIMARY KEY (research_topic_id),
    CONSTRAINT uq_research_topics_source_key UNIQUE (source_system_code, source_topic_key),
    CONSTRAINT fk_research_topics_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT fk_research_topics_parent FOREIGN KEY (parent_research_topic_id)
        REFERENCES research_topics (research_topic_id) ON DELETE RESTRICT,
    CONSTRAINT chk_research_topics_level CHECK (topic_level IN ('domain', 'field', 'subfield', 'topic'))
) STRICT;
CREATE INDEX idx_research_topics_parent ON research_topics (parent_research_topic_id);
CREATE TABLE person_research_topics (
    person_id         INTEGER NOT NULL,
    research_topic_id INTEGER NOT NULL,
    work_count        INTEGER NOT NULL DEFAULT 0,
    is_primary        INTEGER NOT NULL DEFAULT 0,
    observed_at       TEXT    NOT NULL,
    CONSTRAINT pk_person_research_topics PRIMARY KEY (person_id, research_topic_id),
    CONSTRAINT fk_person_research_topics_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE CASCADE,
    CONSTRAINT fk_person_research_topics_topics FOREIGN KEY (research_topic_id)
        REFERENCES research_topics (research_topic_id) ON DELETE CASCADE,
    CONSTRAINT chk_person_research_topics_count CHECK (work_count >= 0),
    CONSTRAINT chk_person_research_topics_primary CHECK (is_primary IN (0, 1)),
    CONSTRAINT chk_person_research_topics_obs CHECK (observed_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', observed_at) IS observed_at)
) STRICT;
CREATE INDEX idx_person_research_topics_topic ON person_research_topics (research_topic_id);
CREATE TABLE work_authorships (
    authorship_id          INTEGER NOT NULL,
    work_id                INTEGER NOT NULL,
    author_position        INTEGER NULL,  -- NULL: source lacks explicit author position (e.g. ORCID)
    raw_author_name        TEXT    NOT NULL,
    normalized_author_name TEXT    NOT NULL,
    raw_affiliation        TEXT    NULL,
    person_id              INTEGER NULL,  -- NULL: unresolved external co-author or pending review
    match_method           TEXT    NULL,  -- NULL iff person_id IS NULL
    match_confidence_bps   INTEGER NULL,  -- NULL iff person_id IS NULL
    is_corresponding       INTEGER NOT NULL DEFAULT 0,
    source_system_code     TEXT    NOT NULL,
    CONSTRAINT pk_work_authorships PRIMARY KEY (authorship_id),
    CONSTRAINT fk_work_authorships_works FOREIGN KEY (work_id)
        REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_authorships_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE RESTRICT,
    CONSTRAINT fk_work_authorships_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_work_authorships_pos CHECK (author_position IS NULL OR author_position >= 1),
    CONSTRAINT chk_work_authorships_raw CHECK (trim(raw_author_name) <> ''),
    CONSTRAINT chk_work_authorships_norm CHECK (normalized_author_name <> ''),
    CONSTRAINT chk_work_authorships_res CHECK (
        (person_id IS NULL) = (match_method IS NULL)
        AND (person_id IS NULL) = (match_confidence_bps IS NULL)
    ),
    CONSTRAINT chk_work_authorships_method CHECK (match_method IS NULL OR match_method IN (
        'source_asserted', 'exact_external_id', 'exact_name_context',
        'fuzzy_name_context', 'manual_review', 'legacy_migration'
    )),
    CONSTRAINT chk_work_authorships_conf_bps CHECK (match_confidence_bps IS NULL OR match_confidence_bps BETWEEN -10000 AND 10000),
    CONSTRAINT chk_work_authorships_corr CHECK (is_corresponding IN (0, 1))
) STRICT;
CREATE UNIQUE INDEX uq_work_authorships_work_pos
    ON work_authorships (work_id, author_position) WHERE author_position IS NOT NULL;
CREATE UNIQUE INDEX uq_work_authorships_work_person
    ON work_authorships (work_id, person_id) WHERE person_id IS NOT NULL;
CREATE UNIQUE INDEX uq_work_authorships_work_norm
    ON work_authorships (work_id, normalized_author_name);
CREATE INDEX idx_work_authorships_work ON work_authorships (work_id);
CREATE INDEX idx_work_authorships_person ON work_authorships (person_id);
CREATE INDEX idx_work_authorships_source ON work_authorships (source_system_code);
CREATE TABLE thesis_advisors (
    work_id              INTEGER NOT NULL,
    person_id            INTEGER NOT NULL,
    advisor_role         TEXT    NOT NULL,
    match_method         TEXT    NOT NULL,
    match_confidence_bps INTEGER NOT NULL,
    source_system_code   TEXT    NOT NULL,
    CONSTRAINT pk_thesis_advisors PRIMARY KEY (work_id, person_id),
    CONSTRAINT fk_thesis_advisors_theses FOREIGN KEY (work_id)
        REFERENCES theses (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_thesis_advisors_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE RESTRICT,
    CONSTRAINT fk_thesis_advisors_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_thesis_advisors_role CHECK (advisor_role IN ('advisor', 'co_advisor')),
    CONSTRAINT chk_thesis_advisors_method CHECK (match_method IN (
        'source_asserted', 'exact_external_id', 'exact_name_context',
        'fuzzy_name_context', 'manual_review', 'legacy_migration'
    )),
    CONSTRAINT chk_thesis_advisors_conf_bps CHECK (match_confidence_bps BETWEEN -10000 AND 10000)
) STRICT;
CREATE INDEX idx_thesis_advisors_person ON thesis_advisors (person_id);
CREATE INDEX idx_thesis_advisors_source ON thesis_advisors (source_system_code);
CREATE TABLE work_keywords (
    work_id            INTEGER NOT NULL,
    raw_keyword        TEXT    NOT NULL,
    normalized_keyword TEXT    NOT NULL,
    source_system_code TEXT    NOT NULL,
    CONSTRAINT pk_work_keywords PRIMARY KEY (work_id, normalized_keyword),
    CONSTRAINT fk_work_keywords_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_keywords_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_work_keywords_norm CHECK (normalized_keyword <> '' AND normalized_keyword = trim(normalized_keyword))
) STRICT;
CREATE INDEX idx_work_keywords_norm ON work_keywords (normalized_keyword);
CREATE INDEX idx_work_keywords_source ON work_keywords (source_system_code);
CREATE TABLE work_jel_codes (
    work_id            INTEGER NOT NULL,
    jel_code           TEXT    NOT NULL,
    source_system_code TEXT    NOT NULL,
    CONSTRAINT pk_work_jel_codes PRIMARY KEY (work_id, jel_code),
    CONSTRAINT fk_work_jel_codes_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_jel_codes_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_work_jel_codes_fmt CHECK (jel_code GLOB '[A-Z][0-9][0-9]' OR jel_code GLOB '[A-Z][0-9]' OR jel_code GLOB '[A-Z]')
) STRICT;
CREATE INDEX idx_work_jel_codes_code ON work_jel_codes (jel_code);
CREATE INDEX idx_work_jel_codes_source ON work_jel_codes (source_system_code);
CREATE TABLE work_sdgs (
    work_id   INTEGER NOT NULL,
    sdg_label TEXT    NOT NULL,
    score_bps INTEGER NULL,
    CONSTRAINT pk_work_sdgs PRIMARY KEY (work_id, sdg_label),
    CONSTRAINT fk_work_sdgs_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT chk_work_sdgs_label CHECK (trim(sdg_label) <> ''),
    CONSTRAINT chk_work_sdgs_score CHECK (score_bps IS NULL OR score_bps BETWEEN 0 AND 10000)
) STRICT;
CREATE TABLE work_research_topics (
    work_id           INTEGER NOT NULL,
    research_topic_id INTEGER NOT NULL,
    score_bps         INTEGER NOT NULL DEFAULT 10000,
    is_primary        INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT pk_work_research_topics PRIMARY KEY (work_id, research_topic_id),
    CONSTRAINT fk_work_research_topics_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_research_topics_topics FOREIGN KEY (research_topic_id)
        REFERENCES research_topics (research_topic_id) ON DELETE CASCADE,
    CONSTRAINT chk_work_research_topics_score CHECK (score_bps BETWEEN 0 AND 10000),
    CONSTRAINT chk_work_research_topics_primary CHECK (is_primary IN (0, 1))
) STRICT;
CREATE UNIQUE INDEX uq_work_research_topics_one_primary
    ON work_research_topics (work_id) WHERE is_primary = 1;
CREATE INDEX idx_work_research_topics_topic ON work_research_topics (research_topic_id);
CREATE TABLE work_grants (
    work_grant_id          INTEGER NOT NULL,
    work_id                INTEGER NOT NULL,
    raw_funder_name        TEXT    NOT NULL,
    funder_organization_id INTEGER NULL,
    award_number           TEXT    NULL,
    CONSTRAINT pk_work_grants PRIMARY KEY (work_grant_id),
    CONSTRAINT fk_work_grants_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_grants_funder FOREIGN KEY (funder_organization_id)
        REFERENCES organizations (organization_id) ON DELETE SET NULL,
    CONSTRAINT chk_work_grants_funder_name CHECK (trim(raw_funder_name) <> '')
) STRICT;
CREATE UNIQUE INDEX uq_work_grants_natural
    ON work_grants (work_id, raw_funder_name, COALESCE(award_number, ''));
CREATE INDEX idx_work_grants_work ON work_grants (work_id);
CREATE INDEX idx_work_grants_funder ON work_grants (funder_organization_id);
CREATE TABLE work_references (
    citing_work_id      INTEGER NOT NULL,
    cited_provider_code TEXT    NOT NULL,
    cited_external_id   TEXT    NOT NULL,
    CONSTRAINT pk_work_references PRIMARY KEY (citing_work_id, cited_provider_code, cited_external_id),
    CONSTRAINT fk_work_references_works FOREIGN KEY (citing_work_id)
        REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_references_providers FOREIGN KEY (cited_provider_code)
        REFERENCES id_providers (provider_code) ON DELETE RESTRICT
) STRICT;
CREATE INDEX idx_work_references_cited ON work_references (cited_provider_code, cited_external_id);
CREATE TABLE work_metric_snapshots (
    work_id            INTEGER NOT NULL,
    source_system_code TEXT    NOT NULL,
    observed_date      TEXT    NOT NULL,
    cited_by_count     INTEGER NOT NULL DEFAULT 0,
    reference_count    INTEGER NULL,
    fwci_milli         INTEGER NULL,
    CONSTRAINT pk_work_metric_snapshots PRIMARY KEY (work_id, source_system_code, observed_date),
    CONSTRAINT fk_work_metric_snapshots_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_metric_snapshots_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_work_metric_snapshots_date CHECK (observed_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(observed_date) IS observed_date),
    CONSTRAINT chk_work_metric_snapshots_non_neg CHECK (
        cited_by_count >= 0
        AND (reference_count IS NULL OR reference_count >= 0)
        AND (fwci_milli IS NULL OR fwci_milli >= 0)
    )
) STRICT;
CREATE INDEX idx_work_metric_snapshots_source ON work_metric_snapshots (source_system_code);
CREATE TABLE work_source_records (
    source_system_code TEXT    NOT NULL,
    source_record_key  TEXT    NOT NULL,
    work_id            INTEGER NOT NULL,
    first_seen_at      TEXT    NOT NULL,
    last_seen_at       TEXT    NOT NULL,
    CONSTRAINT pk_work_source_records PRIMARY KEY (source_system_code, source_record_key),
    CONSTRAINT fk_work_source_records_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT fk_work_source_records_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT chk_work_source_records_first CHECK (first_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', first_seen_at) IS first_seen_at),
    CONSTRAINT chk_work_source_records_last CHECK (last_seen_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', last_seen_at) IS last_seen_at AND last_seen_at >= first_seen_at)
) STRICT;
CREATE INDEX idx_work_source_records_work ON work_source_records (work_id);
CREATE TABLE work_files (
    work_file_id                 INTEGER NOT NULL,
    work_id                      INTEGER NOT NULL,
    file_format_code             TEXT    NOT NULL,
    sha256                       TEXT    NOT NULL,
    byte_size                    INTEGER NOT NULL,
    storage_path                 TEXT    NOT NULL,
    source_url                   TEXT    NOT NULL,
    final_url                    TEXT    NULL,
    retrieval_source_system_code TEXT    NOT NULL,
    retrieval_method_code        TEXT    NOT NULL,
    http_status                  INTEGER NULL,
    content_type                 TEXT    NULL,
    retrieved_at                 TEXT    NOT NULL,
    extracted_page_count         INTEGER NULL,
    extracted_word_count         INTEGER NULL,
    text_extracted_at            TEXT    NULL,
    CONSTRAINT pk_work_files PRIMARY KEY (work_file_id),
    CONSTRAINT uq_work_files_work_sha256 UNIQUE (work_id, sha256),
    CONSTRAINT uq_work_files_storage_path UNIQUE (storage_path),
    CONSTRAINT fk_work_files_works FOREIGN KEY (work_id) REFERENCES works (work_id) ON DELETE CASCADE,
    CONSTRAINT fk_work_files_formats FOREIGN KEY (file_format_code)
        REFERENCES file_formats (file_format_code) ON DELETE RESTRICT,
    CONSTRAINT fk_work_files_sources FOREIGN KEY (retrieval_source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT fk_work_files_methods FOREIGN KEY (retrieval_method_code)
        REFERENCES retrieval_methods (retrieval_method_code) ON DELETE RESTRICT,
    CONSTRAINT chk_work_files_sha256 CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    CONSTRAINT chk_work_files_byte_size CHECK (byte_size > 0),
    CONSTRAINT chk_work_files_http_status CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    CONSTRAINT chk_work_files_retrieved_at CHECK (retrieved_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', retrieved_at) IS retrieved_at),
    CONSTRAINT chk_work_files_extracted_pair CHECK ((text_extracted_at IS NULL) = (extracted_word_count IS NULL)),
    CONSTRAINT chk_work_files_extracted_at CHECK (text_extracted_at IS NULL OR (text_extracted_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', text_extracted_at) IS text_extracted_at))
) STRICT;
CREATE INDEX idx_work_files_work ON work_files (work_id);
CREATE INDEX idx_work_files_format ON work_files (file_format_code);
CREATE INDEX idx_work_files_source ON work_files (retrieval_source_system_code);
CREATE INDEX idx_work_files_method ON work_files (retrieval_method_code);
CREATE TABLE venue_rankings (
    venue_ranking_id    INTEGER NOT NULL,
    venue_id            INTEGER NOT NULL,
    ranking_system_code TEXT    NOT NULL,
    ranking_period      TEXT    NOT NULL,
    evaluation_area     TEXT    NULL,
    qualis_stratum      TEXT    NULL,
    sjr_quartile        TEXT    NULL,
    sjr_score_milli     INTEGER NULL,
    CONSTRAINT pk_venue_rankings PRIMARY KEY (venue_ranking_id),
    CONSTRAINT fk_venue_rankings_venues FOREIGN KEY (venue_id) REFERENCES venues (venue_id) ON DELETE CASCADE,
    CONSTRAINT fk_venue_rankings_systems FOREIGN KEY (ranking_system_code)
        REFERENCES ranking_systems (ranking_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_venue_rankings_stratum CHECK (qualis_stratum IS NULL OR qualis_stratum IN ('A1', 'A2', 'A3', 'A4', 'B1', 'B2', 'B3', 'B4', 'B5', 'C')),
    CONSTRAINT chk_venue_rankings_quartile CHECK (sjr_quartile IS NULL OR sjr_quartile IN ('Q1', 'Q2', 'Q3', 'Q4')),
    CONSTRAINT chk_venue_rankings_score CHECK (sjr_score_milli IS NULL OR sjr_score_milli >= 0),
    CONSTRAINT chk_venue_rankings_by_system CHECK (
        (ranking_system_code = 'qualis' AND qualis_stratum IS NOT NULL AND sjr_quartile IS NULL AND sjr_score_milli IS NULL)
        OR (ranking_system_code = 'sjr' AND qualis_stratum IS NULL AND (sjr_quartile IS NOT NULL OR sjr_score_milli IS NOT NULL))
    )
) STRICT;
CREATE UNIQUE INDEX uq_venue_rankings_natural
    ON venue_rankings (venue_id, ranking_system_code, ranking_period, COALESCE(evaluation_area, ''));
CREATE INDEX idx_venue_rankings_venue ON venue_rankings (venue_id);
CREATE INDEX idx_venue_rankings_system ON venue_rankings (ranking_system_code);
CREATE TABLE courses (
    course_id              INTEGER NOT NULL,
    course_code            TEXT    NOT NULL,
    course_level           TEXT    NOT NULL,
    owning_organization_id INTEGER NOT NULL,
    CONSTRAINT pk_courses PRIMARY KEY (course_id),
    CONSTRAINT uq_courses_course_code UNIQUE (course_code),
    CONSTRAINT fk_courses_organizations FOREIGN KEY (owning_organization_id)
        REFERENCES organizations (organization_id) ON DELETE RESTRICT,
    CONSTRAINT chk_courses_code CHECK (course_code <> '' AND course_code = upper(course_code) AND course_code NOT GLOB '*[^A-Z0-9]*'),
    CONSTRAINT chk_courses_level CHECK (course_level IN ('undergraduate', 'graduate'))
) STRICT;
CREATE INDEX idx_courses_org ON courses (owning_organization_id);
CREATE TABLE course_versions (
    course_id         INTEGER NOT NULL,
    version_number    INTEGER NOT NULL,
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
    source_url        TEXT    NOT NULL,
    CONSTRAINT pk_course_versions PRIMARY KEY (course_id, version_number),
    CONSTRAINT fk_course_versions_courses FOREIGN KEY (course_id) REFERENCES courses (course_id) ON DELETE CASCADE,
    CONSTRAINT chk_course_versions_ver CHECK (version_number >= 0),
    CONSTRAINT chk_course_versions_credits CHECK (
        (credits_lecture IS NULL OR credits_lecture >= 0)
        AND (credits_work IS NULL OR credits_work >= 0)
        AND (total_hours IS NULL OR total_hours >= 0)
    ),
    CONSTRAINT chk_course_versions_act_date CHECK (activation_date IS NULL OR (activation_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(activation_date) IS activation_date)),
    CONSTRAINT chk_course_versions_deact_date CHECK (deactivation_date IS NULL OR (deactivation_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(deactivation_date) IS deactivation_date)),
    CONSTRAINT chk_course_versions_period CHECK (activation_date IS NULL OR deactivation_date IS NULL OR deactivation_date >= activation_date)
) STRICT;
CREATE TABLE course_version_instructors (
    course_id          INTEGER NOT NULL,
    version_number     INTEGER NOT NULL,
    person_id          INTEGER NOT NULL,
    source_system_code TEXT    NOT NULL,
    CONSTRAINT pk_course_version_instructors PRIMARY KEY (course_id, version_number, person_id),
    CONSTRAINT fk_course_version_instructors_versions FOREIGN KEY (course_id, version_number)
        REFERENCES course_versions (course_id, version_number) ON DELETE CASCADE,
    CONSTRAINT fk_course_version_instructors_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE RESTRICT,
    CONSTRAINT fk_course_version_instructors_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT
) STRICT;
CREATE INDEX idx_course_version_instructors_person ON course_version_instructors (person_id);
CREATE INDEX idx_course_version_instructors_source ON course_version_instructors (source_system_code);
CREATE TABLE course_offerings (
    course_id     INTEGER NOT NULL,
    offering_code TEXT    NOT NULL,
    start_date    TEXT    NULL,
    end_date      TEXT    NULL,
    offering_type TEXT    NULL,
    source_url    TEXT    NOT NULL,
    CONSTRAINT pk_course_offerings PRIMARY KEY (course_id, offering_code),
    CONSTRAINT fk_course_offerings_courses FOREIGN KEY (course_id) REFERENCES courses (course_id) ON DELETE CASCADE,
    CONSTRAINT chk_course_offerings_start CHECK (start_date IS NULL OR (start_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(start_date) IS start_date)),
    CONSTRAINT chk_course_offerings_end CHECK (end_date IS NULL OR (end_date GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]' AND date(end_date) IS end_date)),
    CONSTRAINT chk_course_offerings_period CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date)
) STRICT;
CREATE TABLE course_offering_instructors (
    course_id          INTEGER NOT NULL,
    offering_code      TEXT    NOT NULL,
    person_id          INTEGER NOT NULL,
    is_responsible     INTEGER NOT NULL DEFAULT 0,
    source_system_code TEXT    NOT NULL,
    CONSTRAINT pk_course_offering_instructors PRIMARY KEY (course_id, offering_code, person_id),
    CONSTRAINT fk_course_offering_instructors_offerings FOREIGN KEY (course_id, offering_code)
        REFERENCES course_offerings (course_id, offering_code) ON DELETE CASCADE,
    CONSTRAINT fk_course_offering_instructors_persons FOREIGN KEY (person_id)
        REFERENCES persons (person_id) ON DELETE RESTRICT,
    CONSTRAINT fk_course_offering_instructors_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT chk_course_offering_instructors_resp CHECK (is_responsible IN (0, 1))
) STRICT;
CREATE INDEX idx_course_offering_instructors_person ON course_offering_instructors (person_id);
CREATE INDEX idx_course_offering_instructors_source ON course_offering_instructors (source_system_code);
CREATE TABLE course_offering_sessions (
    course_id     INTEGER NOT NULL,
    offering_code TEXT    NOT NULL,
    weekday       INTEGER NOT NULL,
    start_time    TEXT    NOT NULL,
    end_time      TEXT    NOT NULL,
    CONSTRAINT pk_course_offering_sessions PRIMARY KEY (course_id, offering_code, weekday, start_time),
    CONSTRAINT fk_course_offering_sessions_offerings FOREIGN KEY (course_id, offering_code)
        REFERENCES course_offerings (course_id, offering_code) ON DELETE CASCADE,
    CONSTRAINT chk_course_offering_sessions_weekday CHECK (weekday BETWEEN 1 AND 7),
    CONSTRAINT chk_course_offering_sessions_start CHECK (start_time GLOB '[0-2][0-9]:[0-5][0-9]'),
    CONSTRAINT chk_course_offering_sessions_end CHECK (end_time GLOB '[0-2][0-9]:[0-5][0-9]' AND end_time > start_time)
) STRICT;
CREATE TABLE match_reviews (
    match_review_id         INTEGER NOT NULL,
    entity_type_code        TEXT    NOT NULL,
    mention_kind            TEXT    NOT NULL,
    source_system_code      TEXT    NOT NULL,
    raw_name                TEXT    NOT NULL,
    normalized_name         TEXT    NOT NULL,
    provider_code           TEXT    NULL,
    external_id             TEXT    NULL,
    context_organization_id INTEGER NULL,
    context_work_id         INTEGER NULL,
    context_year            INTEGER NULL,
    authorship_id           INTEGER NULL,
    best_candidate_score_bps INTEGER NULL,
    review_status           TEXT    NOT NULL DEFAULT 'pending',
    resolved_entity_id      INTEGER NULL,
    reviewed_by             TEXT    NULL,
    reviewed_at             TEXT    NULL,
    created_at              TEXT    NOT NULL,
    CONSTRAINT pk_match_reviews PRIMARY KEY (match_review_id),
    CONSTRAINT fk_match_reviews_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT fk_match_reviews_providers FOREIGN KEY (provider_code, entity_type_code)
        REFERENCES id_providers (provider_code, applicable_entity_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_match_reviews_ctx_org FOREIGN KEY (context_organization_id)
        REFERENCES organizations (organization_id) ON DELETE SET NULL,
    CONSTRAINT fk_match_reviews_ctx_work FOREIGN KEY (context_work_id)
        REFERENCES works (work_id) ON DELETE SET NULL,
    CONSTRAINT fk_match_reviews_authorship FOREIGN KEY (authorship_id)
        REFERENCES work_authorships (authorship_id) ON DELETE SET NULL,
    CONSTRAINT fk_match_reviews_resolved FOREIGN KEY (resolved_entity_id)
        REFERENCES entities (entity_id) ON DELETE RESTRICT,
    CONSTRAINT chk_match_reviews_entity_type CHECK (entity_type_code IN ('person', 'organization', 'venue', 'work')),
    CONSTRAINT chk_match_reviews_mention_kind CHECK (mention_kind IN ('author', 'advisor', 'co_advisor', 'instructor', 'directory_listing', 'affiliation')),
    CONSTRAINT chk_match_reviews_external_pair CHECK ((provider_code IS NULL) = (external_id IS NULL)),
    CONSTRAINT chk_match_reviews_status CHECK (review_status IN ('pending', 'accepted', 'rejected', 'new_entity')),
    CONSTRAINT chk_match_reviews_resolution CHECK ((review_status IN ('accepted', 'new_entity')) = (resolved_entity_id IS NOT NULL)),
    CONSTRAINT chk_match_reviews_reviewed CHECK ((review_status = 'pending') = (reviewed_at IS NULL) AND (reviewed_at IS NULL) = (reviewed_by IS NULL)),
    CONSTRAINT chk_match_reviews_reviewed_at CHECK (reviewed_at IS NULL OR (reviewed_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', reviewed_at) IS reviewed_at)),
    CONSTRAINT chk_match_reviews_created_at CHECK (created_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', created_at) IS created_at),
    CONSTRAINT chk_match_reviews_score CHECK (best_candidate_score_bps IS NULL OR best_candidate_score_bps BETWEEN 0 AND 10000),
    CONSTRAINT chk_match_reviews_year CHECK (context_year IS NULL OR context_year BETWEEN 1900 AND 2100)
) STRICT;
CREATE UNIQUE INDEX uq_match_reviews_pending_mention
    ON match_reviews (
        entity_type_code, mention_kind, source_system_code, normalized_name,
        COALESCE(context_organization_id, -1), COALESCE(context_work_id, -1)
    ) WHERE review_status = 'pending';
CREATE INDEX idx_match_reviews_source ON match_reviews (source_system_code);
CREATE INDEX idx_match_reviews_provider ON match_reviews (provider_code, entity_type_code);
CREATE INDEX idx_match_reviews_ctx_org ON match_reviews (context_organization_id);
CREATE INDEX idx_match_reviews_ctx_work ON match_reviews (context_work_id);
CREATE INDEX idx_match_reviews_authorship ON match_reviews (authorship_id);
CREATE INDEX idx_match_reviews_resolved ON match_reviews (resolved_entity_id);
CREATE INDEX idx_match_reviews_status_created ON match_reviews (review_status, created_at);
CREATE TABLE match_review_candidates (
    match_review_id     INTEGER NOT NULL,
    candidate_entity_id INTEGER NOT NULL,
    candidate_rank      INTEGER NOT NULL,
    similarity_bps      INTEGER NOT NULL,
    evidence            TEXT    NULL,
    CONSTRAINT pk_match_review_candidates PRIMARY KEY (match_review_id, candidate_entity_id),
    CONSTRAINT uq_match_review_candidates_rank UNIQUE (match_review_id, candidate_rank),
    CONSTRAINT fk_match_review_candidates_reviews FOREIGN KEY (match_review_id)
        REFERENCES match_reviews (match_review_id) ON DELETE CASCADE,
    CONSTRAINT fk_match_review_candidates_entities FOREIGN KEY (candidate_entity_id)
        REFERENCES entities (entity_id) ON DELETE CASCADE,
    CONSTRAINT chk_match_review_candidates_rank CHECK (candidate_rank >= 1),
    CONSTRAINT chk_match_review_candidates_score CHECK (similarity_bps BETWEEN 0 AND 10000)
) STRICT;
CREATE INDEX idx_match_review_candidates_entity ON match_review_candidates (candidate_entity_id);
CREATE TABLE collection_runs (
    collection_run_id INTEGER NOT NULL,
    pipeline_stage    TEXT    NOT NULL,
    run_status        TEXT    NOT NULL DEFAULT 'running',
    started_at        TEXT    NOT NULL,
    finished_at       TEXT    NULL,
    cli_arguments     TEXT    NULL,
    CONSTRAINT pk_collection_runs PRIMARY KEY (collection_run_id),
    CONSTRAINT chk_collection_runs_stage CHECK (pipeline_stage IN ('faculty', 'publications', 'text_processing', 'legacy_migration')),
    CONSTRAINT chk_collection_runs_status CHECK (run_status IN ('running', 'completed', 'interrupted', 'failed')),
    CONSTRAINT chk_collection_runs_finished CHECK ((run_status = 'running') = (finished_at IS NULL)),
    CONSTRAINT chk_collection_runs_started_at CHECK (started_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', started_at) IS started_at),
    CONSTRAINT chk_collection_runs_finished_at CHECK (finished_at IS NULL OR (finished_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', finished_at) IS finished_at AND finished_at >= started_at))
) STRICT;
CREATE TABLE collection_tasks (
    collection_task_id        INTEGER NOT NULL,
    collection_run_id         INTEGER NOT NULL,
    source_system_code        TEXT    NOT NULL,
    collection_task_type_code TEXT    NOT NULL,
    entity_id                 INTEGER NULL,
    target_key                TEXT    NULL,
    collection_status         TEXT    NOT NULL,
    not_collected_reason_code TEXT    NULL,
    detail                    TEXT    NULL,
    attempted_at              TEXT    NOT NULL,
    CONSTRAINT pk_collection_tasks PRIMARY KEY (collection_task_id),
    CONSTRAINT fk_collection_tasks_runs FOREIGN KEY (collection_run_id)
        REFERENCES collection_runs (collection_run_id) ON DELETE CASCADE,
    CONSTRAINT fk_collection_tasks_sources FOREIGN KEY (source_system_code)
        REFERENCES source_systems (source_system_code) ON DELETE RESTRICT,
    CONSTRAINT fk_collection_tasks_types FOREIGN KEY (collection_task_type_code)
        REFERENCES collection_task_types (collection_task_type_code) ON DELETE RESTRICT,
    CONSTRAINT fk_collection_tasks_entities FOREIGN KEY (entity_id)
        REFERENCES entities (entity_id) ON DELETE CASCADE,
    CONSTRAINT fk_collection_tasks_reasons FOREIGN KEY (not_collected_reason_code)
        REFERENCES not_collected_reasons (not_collected_reason_code) ON DELETE RESTRICT,
    CONSTRAINT chk_collection_tasks_one_target CHECK ((entity_id IS NOT NULL) <> (target_key IS NOT NULL)),
    CONSTRAINT chk_collection_tasks_status CHECK (collection_status IN ('collected', 'no_data', 'not_collected')),
    CONSTRAINT chk_collection_tasks_reason CHECK ((collection_status = 'not_collected') = (not_collected_reason_code IS NOT NULL)),
    CONSTRAINT chk_collection_tasks_attempted CHECK (attempted_at GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z' AND strftime('%Y-%m-%dT%H:%M:%SZ', attempted_at) IS attempted_at)
) STRICT;
CREATE UNIQUE INDEX uq_collection_tasks_run_target
    ON collection_tasks (
        collection_run_id, source_system_code, collection_task_type_code,
        COALESCE(entity_id, -1), COALESCE(target_key, '')
    );
CREATE INDEX idx_collection_tasks_latest
    ON collection_tasks (source_system_code, collection_task_type_code, entity_id, target_key, attempted_at DESC);
CREATE INDEX idx_collection_tasks_run ON collection_tasks (collection_run_id);
CREATE INDEX idx_collection_tasks_type ON collection_tasks (collection_task_type_code);
CREATE INDEX idx_collection_tasks_entity ON collection_tasks (entity_id);
CREATE INDEX idx_collection_tasks_reason ON collection_tasks (not_collected_reason_code);
CREATE VIEW v_entity_display_names AS
SELECT nv.entity_id, nv.raw_name AS display_name, nv.normalized_name
FROM name_variants nv
WHERE nv.is_canonical = 1;
/* v_entity_display_names(entity_id,display_name,normalized_name) */
CREATE VIEW v_latest_collection_status AS
SELECT ct.source_system_code,
       ct.collection_task_type_code,
       ct.entity_id,
       ct.target_key,
       ct.collection_status,
       ct.not_collected_reason_code,
       ct.detail,
       ct.attempted_at,
       ct.collection_run_id
FROM collection_tasks ct
WHERE ct.collection_task_id = (
    SELECT ct2.collection_task_id
    FROM collection_tasks ct2
    WHERE ct2.source_system_code = ct.source_system_code
      AND ct2.collection_task_type_code = ct.collection_task_type_code
      AND COALESCE(ct2.entity_id, -1) = COALESCE(ct.entity_id, -1)
      AND COALESCE(ct2.target_key, '') = COALESCE(ct.target_key, '')
    ORDER BY ct2.attempted_at DESC, ct2.collection_task_id DESC
    LIMIT 1
);
/* v_latest_collection_status(source_system_code,collection_task_type_code,entity_id,target_key,collection_status,not_collected_reason_code,detail,attempted_at,collection_run_id) */
CREATE VIEW v_work_retrieval_status AS
SELECT w.work_id,
       CASE
           WHEN EXISTS (SELECT 1 FROM work_files wf WHERE wf.work_id = w.work_id) THEN 'downloaded'
           WHEN EXISTS (
               SELECT 1 FROM v_latest_collection_status s
               WHERE s.entity_id = w.work_id
                 AND s.collection_task_type_code = 'work_fulltext'
                 AND s.collection_status = 'not_collected'
           ) THEN 'not_collected'
           WHEN EXISTS (
               SELECT 1 FROM v_latest_collection_status s
               WHERE s.entity_id = w.work_id
                 AND s.collection_task_type_code = 'work_fulltext'
           ) THEN 'metadata_only'
           ELSE 'pending'
       END AS retrieval_status
FROM works w;
/* v_work_retrieval_status(work_id,retrieval_status) */
CREATE VIEW v_student_subsequent_works AS
SELECT ta.person_id AS advisor_person_id,
       sa.person_id AS student_person_id,
       t.work_id    AS thesis_work_id,
       later.work_id AS subsequent_work_id,
       EXISTS (
           SELECT 1 FROM work_authorships co
           WHERE co.work_id = later.work_id AND co.person_id = ta.person_id
       ) AS is_advisor_coauthor
FROM theses t
JOIN thesis_advisors ta     ON ta.work_id = t.work_id
JOIN work_authorships sa    ON sa.work_id = t.work_id AND sa.person_id IS NOT NULL
JOIN work_authorships later ON later.person_id = sa.person_id AND later.work_id <> t.work_id;
/* v_student_subsequent_works(advisor_person_id,student_person_id,thesis_work_id,subsequent_work_id,is_advisor_coauthor) */
