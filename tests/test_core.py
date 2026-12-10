"""Tests for academic_core primitives: text, config, SQLite schema, and HTTP cache/breaker."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from academic_core.audit import run_database_audit
from academic_core.capes_catalog import (
    extract_capes_resource_year,
    is_capes_thesis_catalog_package,
    iter_capes_csv_text,
    sanitize_local_capes_csv_files,
)
from academic_core.collection_tracking import CollectionRunTracker
from academic_core.config import load_base_config, load_faculty_overrides
from academic_core.db import ALL_TABLES, count_tables, ensure_schema, open_sqlite
from academic_core.domain_mappings import map_category_to_work_type
from academic_core.sql_schema import SCHEMA_VERSION
from academic_core.http import (
    CachedHttpClient,
    HostCircuitBreaker,
    HttpCache,
    QuotaExhaustedError,
    ServiceQuotaGuard,
)
from academic_core.person_resolution import (
    PersonResolutionCache,
    PersonResolver,
    assign_person_external_id,
    merge_persons,
)
from academic_core.queries import query_department_faculty_summary
from academic_core.scoring import (
    clamp_score,
    clamp_unit_score,
    compute_faculty_completeness_score,
    compute_faculty_consistency_score,
    compute_mentorship_consistency_score,
    compute_publication_completeness_score,
    compute_publication_consistency_score,
    legacy_confidence_to_score,
)
from academic_core.text import (
    classify_publication_category,
    clean_abstract,
    clean_discipline_name,
    clean_doi,
    clean_text,
    expand_date_range,
    extract_jel_codes,
    extract_openalex_work_enrichment,
    extract_years,
    generate_search_name_variants,
    merge_nested_dicts,
    merge_semicolon_names,
    merge_semicolon_values,
    names_match_compatible,
    normalize_issn,
    normalize_name,
    normalize_semicolon_names,
    normalize_title,
    parse_date_range_iso,
    reconstruct_abstract,
    significant_name_tokens,
    strip_academic_titles,
    title_similarity,
    to_iso_date,
)


class TestTextNormalization(unittest.TestCase):
    def test_strip_academic_titles_handles_repeated_prefixes(self) -> None:
        self.assertEqual(strip_academic_titles("Prof. Dr. Carlos Roberto Azzoni"), "Carlos Roberto Azzoni")
        self.assertEqual(strip_academic_titles("Profa. Dra. Maria Silva"), "Maria Silva")

    def test_normalize_name_removes_accents_titles_and_punctuation(self) -> None:
        self.assertEqual(normalize_name("Prof. Dr. José-Antônio da Costa!"), "jose antonio da costa")

    def test_clean_doi_strips_resolver_prefixes_and_rejects_invalid(self) -> None:
        self.assertEqual(clean_doi("https://doi.org/10.1016/j.ecolecon.2025.108512/"), "10.1016/j.ecolecon.2025.108512")
        self.assertEqual(clean_doi("http://dx.doi.org/10.1590/0103-6351/9027"), "10.1590/0103-6351/9027")
        self.assertIsNone(clean_doi("not-a-doi"))
        self.assertIsNone(clean_doi(""))

    def test_dates_and_ranges_convert_to_iso(self) -> None:
        self.assertEqual(to_iso_date("14/07/2026"), "2026-07-14")
        self.assertEqual(to_iso_date("20240501"), "2024-05-01")
        self.assertEqual(to_iso_date("2025-03-10T12:00:00Z"), "2025-03-10")
        self.assertEqual(to_iso_date("1998"), "1998")
        self.assertEqual(parse_date_range_iso("14/07/2026 – 13/07/2028"), ("2026-07-14", "2028-07-13"))
        self.assertEqual(parse_date_range_iso("1948-2026"), ("1948", "2026"))
        self.assertEqual(expand_date_range(None, None), [""])
        self.assertEqual(expand_date_range("2020-05-01", None), ["2020-05-01"])
        self.assertEqual(expand_date_range(None, "2022"), ["2022"])
        self.assertEqual(expand_date_range("2012-05-01", "2012"), ["2012-05-01"])
        self.assertEqual(expand_date_range("1998", "2001"), ["1998", "1999", "2000", "2001"])
        self.assertEqual(expand_date_range("2025", "2020"), ["2025"])

    def test_abstract_and_discipline_helpers(self) -> None:
        self.assertEqual(
            reconstruct_abstract({"hello": [0], "world": [1], "test": [2]}),
            "hello world test",
        )
        self.assertEqual(
            clean_abstract("<jats:p>This is a sufficiently long cleaned abstract.</jats:p>"),
            "This is a sufficiently long cleaned abstract.",
        )
        self.assertIsNone(clean_abstract("too short"))
        self.assertEqual(clean_discipline_name("EAE0541", "EAE0541 - Econometria I"), "Econometria I")
        self.assertEqual(extract_years("Mandato 1998 a 2002"), [1998, 2002])

    def test_title_similarity_and_merges(self) -> None:
        self.assertEqual(normalize_title("<i>Macro</i> & Micro: 2025!"), "macro micro 2025")
        self.assertEqual(title_similarity("A Study on Trade", "A Study on Trade!"), 1.0)
        self.assertEqual(
            merge_nested_dicts({"a": 1, "nested": {"x": 10}}, {"a": 2, "b": 3, "nested": {"x": 20, "y": 30}}),
            {"a": 1, "b": 3, "nested": {"x": 10, "y": 30}},
        )
        self.assertEqual(
            merge_semicolon_names("João Silva; Maria Costa", ["Joao Silva", "Pedro Lima"]),
            "João Silva; Maria Costa; Pedro Lima",
        )
        self.assertEqual(
            normalize_semicolon_names("João Silva; Maria Costa; Joao Silva"),
            "joao silva; maria costa",
        )
        self.assertEqual(clean_text("  a\n\t b  "), "a b")

    def test_brazilian_name_matching_and_search_variants(self) -> None:
        self.assertEqual(significant_name_tokens("Prof. Dr. Eleutério F. da Silva Prado"), ["eleuterio", "f", "silva", "prado"])
        self.assertTrue(names_match_compatible("Eleutério F. da Silva Prado", "Eleutério Fernando da Silva Prado"))
        self.assertTrue(names_match_compatible("Juan Herstajn Moldau", "Juan Hersztajn Moldau"))
        self.assertTrue(names_match_compatible("Danilo Igliori", "Danilo Camargo Igliori"))
        self.assertTrue(names_match_compatible("David Daniel Turchick Rubin", "David Turchick"))
        self.assertTrue(names_match_compatible("David Daniel Turchick Rubin", "David D. Turchick"))
        self.assertTrue(names_match_compatible("Leila Albuquerque Rocha Pereira", "Leila Rocha"))
        self.assertFalse(names_match_compatible("David Daniel Turchick Rubin", "David Carlos Turchick"))
        self.assertFalse(names_match_compatible("Ana Maria Costa", "Ana Paula Costa"))
        self.assertEqual(
            generate_search_name_variants("David Daniel Turchick Rubin"),
            ["David Daniel Turchick Rubin", "David Rubin", "David Turchick"],
        )

    def test_semicolon_merge_jel_codes_and_openalex_work_enrichment(self) -> None:
        self.assertEqual(
            merge_semicolon_values("Macroeconomics; Trade", ["trade", "Monetary Policy", "  "]),
            "Macroeconomics; Trade; Monetary Policy",
        )
        self.assertIsNone(merge_semicolon_values(None, []))

        self.assertEqual(
            extract_jel_codes("JEL Classification: C23, E52; G12. Note: model A1 and C10 ignored."),
            ["C23", "E52", "G12"],
        )
        self.assertEqual(extract_jel_codes("Model A1 and table C23 without context"), [])

        work = {
            "keywords": [{"display_name": "Inflation"}, {"display_name": "Monetary Policy"}],
            "primary_topic": {"display_name": "Central Banking"},
            "topics": [{"display_name": "Central Banking"}, {"display_name": "Macroeconomics"}],
            "sustainable_development_goals": [{"display_name": "Decent work and economic growth"}],
            "fwci": 2.45,
            "referenced_works_count": 38,
            "referenced_works": ["https://openalex.org/W10", "https://openalex.org/W20"],
            "grants": [{"funder_display_name": "FAPESP", "award_id": "2023/01234-5"}],
            "ids": {"isbn": "978-0-12-345678-9"},
            "primary_location": {
                "license": "cc-by",
                "version": "acceptedVersion",
                "source": {
                    "issn_l": "0101-4161",
                    "issn": ["0101-4161", "1980-5357"],
                    "host_organization_name": "USP",
                },
            },
            "best_oa_location": {"license": "cc-by-nc", "version": "publishedVersion"},
            "authorships": [
                {
                    "institutions": [
                        {"display_name": "University of São Paulo", "country_code": "BR"},
                        {"display_name": "University of São Paulo", "country_code": "BR"},
                    ]
                }
            ],
        }
        enriched = extract_openalex_work_enrichment(work)
        self.assertEqual(enriched["keywords"], "Inflation; Monetary Policy")
        self.assertEqual(enriched["primary_topic"], "Central Banking")
        self.assertEqual(enriched["topics"], "Central Banking; Macroeconomics")
        self.assertEqual(enriched["sdgs"], "Decent work and economic growth")
        self.assertAlmostEqual(enriched["fwci"], 2.45)
        self.assertEqual(enriched["reference_count"], 38)
        self.assertEqual(enriched["referenced_works"], "W10; W20")
        self.assertEqual(enriched["grants"], "FAPESP (2023/01234-5)")
        self.assertEqual(enriched["issn"], "0101-4161")
        self.assertEqual(enriched["isbn"], "978-0-12-345678-9")
        self.assertEqual(enriched["publisher"], "USP")
        self.assertEqual(enriched["license"], "cc-by-nc")
        self.assertEqual(enriched["oa_version"], "publishedVersion")
        self.assertEqual(enriched["author_affiliations"], "University of São Paulo (BR)")

        self.assertEqual(normalize_issn("01014161"), "0101-4161")
        self.assertEqual(normalize_issn("0101-4161"), "0101-4161")
        self.assertEqual(normalize_issn("0101416x"), "0101-416X")
        self.assertIsNone(normalize_issn(None))
        self.assertIsNone(normalize_issn("abc"))


class TestDatabaseSchema(unittest.TestCase):
    def test_ensure_schema_records_the_schema_version_in_user_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "versioned.sqlite"
            ensure_schema(db_path)
            with open_sqlite(db_path) as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_orcid_work_types_without_a_close_category_are_not_all_filed_as_other(self) -> None:
        self.assertEqual(map_category_to_work_type("PREPRINT"), "working_paper")
        self.assertEqual(map_category_to_work_type("edited_book"), "book")
        self.assertEqual(map_category_to_work_type("conference_abstract"), "conference_paper")
        self.assertEqual(map_category_to_work_type("magazine_article"), "other")

    def test_ensure_schema_creates_13_strict_tables_and_3_analytical_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            ensure_schema(db_path)

            with open_sqlite(db_path) as conn:
                tables = {
                    row["name"]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                triggers = conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
                views = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()}
                strict_check = conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()

            self.assertEqual(len(ALL_TABLES), 13)
            self.assertEqual(tables, set(ALL_TABLES))
            self.assertEqual(triggers, [])
            self.assertEqual(
                views,
                {
                    "v_faculty_works",
                    "v_mentorships",
                    "v_faculty_summary",
                },
            )
            self.assertTrue(all("STRICT" in (row["sql"] or "") for row in strict_check))
            self.assertEqual(count_tables(db_path)["works"], 0)

    def test_ensure_schema_migrates_v53_database_losslessly_with_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "v53.sqlite"
            with open_sqlite(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE source_systems (source_system_code TEXT PRIMARY KEY, description TEXT, base_url TEXT) STRICT;
                    CREATE TABLE id_providers (provider_code TEXT PRIMARY KEY, applicable_entity_type_code TEXT, description TEXT) STRICT;
                    CREATE TABLE organizations (organization_id INTEGER PRIMARY KEY, entity_type_code TEXT, organization_type_code TEXT, parent_organization_id INTEGER, organization_code TEXT, acronym TEXT, country_code TEXT, updated_at TEXT) STRICT;
                    CREATE TABLE entities (entity_id INTEGER PRIMARY KEY, entity_type_code TEXT NOT NULL, created_at TEXT NOT NULL) STRICT;
                    CREATE TABLE persons (person_id INTEGER PRIMARY KEY, entity_type_code TEXT, email TEXT, phone TEXT, academic_title TEXT, biography TEXT, updated_at TEXT) STRICT;
                    CREATE TABLE venues (venue_id INTEGER PRIMARY KEY, entity_type_code TEXT, venue_type_code TEXT, publisher_organization_id INTEGER, updated_at TEXT) STRICT;
                    CREATE TABLE works (
                        work_id INTEGER PRIMARY KEY, entity_type_code TEXT, work_type_code TEXT,
                        publication_date TEXT, publication_date_precision TEXT, language_code TEXT,
                        venue_id INTEGER, publisher_organization_id INTEGER, volume TEXT, issue TEXT,
                        first_page TEXT, last_page TEXT, abstract TEXT, abstract_source_system_code TEXT,
                        tldr TEXT, oa_status TEXT, oa_version TEXT, license_url TEXT, source_url TEXT,
                        discovery_source_system_code TEXT, is_faculty_attributed INTEGER,
                        has_doi_resolved_by_title INTEGER, has_title_match_only INTEGER,
                        consistency_score_bps INTEGER, created_at TEXT, updated_at TEXT
                    ) STRICT;
                    CREATE TABLE theses (work_id INTEGER PRIMARY KEY, work_type_code TEXT, degree_level_code TEXT, program_organization_id INTEGER, raw_program_name TEXT, defense_date TEXT, page_count INTEGER) STRICT;
                    CREATE TABLE name_variants (name_variant_id INTEGER PRIMARY KEY, entity_id INTEGER, raw_name TEXT, normalized_name TEXT, variant_type_code TEXT, source_system_code TEXT, language_code TEXT, is_canonical INTEGER, first_seen_at TEXT) STRICT;
                    CREATE TABLE external_ids (provider_code TEXT, external_id TEXT, entity_id INTEGER, entity_type_code TEXT, match_method TEXT, match_confidence_bps INTEGER, source_system_code TEXT, is_verified INTEGER, first_seen_at TEXT) STRICT;
                    CREATE TABLE affiliations (affiliation_id INTEGER PRIMARY KEY, person_id INTEGER, organization_id INTEGER, affiliation_role_code TEXT, role_label TEXT, start_date TEXT, start_date_precision TEXT, end_date TEXT, end_date_precision TEXT, source_system_code TEXT, source_url TEXT) STRICT;
                    CREATE TABLE person_degrees (person_degree_id INTEGER PRIMARY KEY, person_id INTEGER, degree_level_code TEXT, institution_organization_id INTEGER, raw_institution_name TEXT, degree_title TEXT, start_year INTEGER, end_year INTEGER, source_system_code TEXT) STRICT;
                    CREATE TABLE person_fundings (person_funding_id INTEGER PRIMARY KEY, person_id INTEGER, raw_title TEXT, raw_organization_name TEXT, start_year INTEGER, end_year INTEGER, source_system_code TEXT) STRICT;
                    CREATE TABLE person_web_links (person_id INTEGER, web_link_type_code TEXT, url TEXT, source_system_code TEXT) STRICT;
                    CREATE TABLE person_metric_snapshots (person_id INTEGER, source_system_code TEXT, observed_date TEXT, works_count INTEGER, cited_by_count INTEGER, awards_count INTEGER, h_index INTEGER, i10_index INTEGER, two_year_mean_citedness_milli INTEGER) STRICT;
                    CREATE TABLE person_yearly_metrics (person_id INTEGER, source_system_code TEXT, metric_year INTEGER, works_count INTEGER, oa_works_count INTEGER, cited_by_count INTEGER, observed_at TEXT) STRICT;
                    CREATE TABLE research_topics (research_topic_id INTEGER PRIMARY KEY, source_system_code TEXT, source_topic_key TEXT, display_name TEXT, topic_level TEXT, parent_research_topic_id INTEGER) STRICT;
                    CREATE TABLE person_research_topics (person_id INTEGER, research_topic_id INTEGER, work_count INTEGER, is_primary INTEGER, observed_at TEXT) STRICT;
                    CREATE TABLE work_authorships (authorship_id INTEGER PRIMARY KEY, work_id INTEGER, author_position INTEGER, raw_author_name TEXT, normalized_author_name TEXT, raw_affiliation TEXT, person_id INTEGER, match_method TEXT, match_confidence_bps INTEGER, is_corresponding INTEGER, source_system_code TEXT) STRICT;
                    CREATE TABLE thesis_advisors (work_id INTEGER, person_id INTEGER, advisor_role TEXT, match_method TEXT, match_confidence_bps INTEGER, source_system_code TEXT) STRICT;
                    CREATE TABLE work_keywords (work_id INTEGER, raw_keyword TEXT, normalized_keyword TEXT, source_system_code TEXT) STRICT;
                    CREATE TABLE work_jel_codes (work_id INTEGER, jel_code TEXT, source_system_code TEXT) STRICT;
                    CREATE TABLE work_sdgs (work_id INTEGER, sdg_label TEXT, score_bps INTEGER) STRICT;
                    CREATE TABLE work_research_topics (work_id INTEGER, research_topic_id INTEGER, score_bps INTEGER, is_primary INTEGER) STRICT;
                    CREATE TABLE work_grants (work_grant_id INTEGER PRIMARY KEY, work_id INTEGER, raw_funder_name TEXT, funder_organization_id INTEGER, award_number TEXT) STRICT;
                    CREATE TABLE work_references (citing_work_id INTEGER, cited_provider_code TEXT, cited_external_id TEXT) STRICT;
                    CREATE TABLE work_metric_snapshots (work_id INTEGER, source_system_code TEXT, observed_date TEXT, cited_by_count INTEGER, reference_count INTEGER, fwci_milli INTEGER) STRICT;
                    CREATE TABLE work_source_records (source_system_code TEXT, source_record_key TEXT, work_id INTEGER, first_seen_at TEXT, last_seen_at TEXT) STRICT;
                    CREATE TABLE work_files (work_file_id INTEGER PRIMARY KEY, work_id INTEGER, file_format_code TEXT, sha256 TEXT, byte_size INTEGER, storage_path TEXT, source_url TEXT, final_url TEXT, retrieval_source_system_code TEXT, retrieval_method_code TEXT, http_status INTEGER, content_type TEXT, retrieved_at TEXT, extracted_page_count INTEGER, extracted_word_count INTEGER, text_extracted_at TEXT) STRICT;
                    CREATE TABLE venue_rankings (venue_ranking_id INTEGER PRIMARY KEY, venue_id INTEGER, ranking_system_code TEXT, ranking_period TEXT, evaluation_area TEXT, qualis_stratum TEXT, sjr_quartile TEXT, sjr_score_milli INTEGER) STRICT;
                    CREATE TABLE courses (course_id INTEGER PRIMARY KEY, course_code TEXT, course_level TEXT, owning_organization_id INTEGER) STRICT;
                    CREATE TABLE course_versions (course_id INTEGER, version_number INTEGER, title TEXT, title_en TEXT, credits_lecture INTEGER, credits_work INTEGER, total_hours INTEGER, course_type TEXT, activation_date TEXT, deactivation_date TEXT, objectives TEXT, syllabus_summary TEXT, program_text TEXT, evaluation_text TEXT, bibliography_text TEXT, source_url TEXT) STRICT;
                    CREATE TABLE course_version_instructors (course_id INTEGER, version_number INTEGER, person_id INTEGER, source_system_code TEXT) STRICT;
                    CREATE TABLE course_offerings (course_id INTEGER, offering_code TEXT, start_date TEXT, end_date TEXT, offering_type TEXT, source_url TEXT) STRICT;
                    CREATE TABLE course_offering_instructors (course_id INTEGER, offering_code TEXT, person_id INTEGER, is_responsible INTEGER, source_system_code TEXT) STRICT;
                    CREATE TABLE course_offering_sessions (course_id INTEGER, offering_code TEXT, weekday INTEGER, start_time TEXT, end_time TEXT) STRICT;
                    CREATE TABLE collection_runs (collection_run_id INTEGER PRIMARY KEY, pipeline_stage TEXT, run_status TEXT, started_at TEXT, finished_at TEXT, cli_arguments TEXT) STRICT;
                    CREATE TABLE collection_tasks (collection_task_id INTEGER PRIMARY KEY, collection_run_id INTEGER, source_system_code TEXT, collection_task_type_code TEXT, entity_id INTEGER, target_key TEXT, collection_status TEXT, not_collected_reason_code TEXT, detail TEXT, attempted_at TEXT) STRICT;
                    CREATE VIEW v_entity_display_names AS SELECT entity_id, raw_name AS display_name, normalized_name FROM name_variants WHERE is_canonical = 1;
                    CREATE VIEW v_work_retrieval_status AS SELECT work_id, CASE WHEN EXISTS (SELECT 1 FROM work_files wf WHERE wf.work_id = works.work_id) THEN 'downloaded' ELSE 'not_collected' END AS retrieval_status FROM works;

                    INSERT INTO entities VALUES (1, 'person', '2026-01-01T00:00:00Z');
                    INSERT INTO entities VALUES (2, 'organization', '2026-01-01T00:00:00Z');
                    INSERT INTO entities VALUES (3, 'venue', '2026-01-01T00:00:00Z');
                    INSERT INTO entities VALUES (4, 'work', '2026-01-01T00:00:00Z');
                    INSERT INTO organizations VALUES (2, 'organization', 'department', NULL, 'usp.fea.eae', 'EAE', 'BR', '2026-01-01T00:00:00Z');
                    INSERT INTO persons VALUES (1, 'person', 'ana@usp.br', NULL, 'Livre-Docente', NULL, '2026-01-01T00:00:00Z');
                    INSERT INTO venues VALUES (3, 'venue', 'journal', NULL, '2026-01-01T00:00:00Z');
                    INSERT INTO venue_rankings VALUES (1, 3, 'qualis', '2017-2020', 'ECONOMIA', 'A1', NULL, NULL);
                    INSERT INTO works VALUES (4, 'work', 'journal_article', '2024-01-01', 'year', 'en', 3, NULL, '10', '2', '1', '20', 'Abstract text.', 'openalex', NULL, 'gold', 'publishedVersion', 'cc-by', 'https://ex.org', 'openalex', 1, 0, 0, 9500, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                    INSERT INTO name_variants VALUES (1, 1, 'Ana Costa', 'ana costa', 'canonical', 'fea_portal', NULL, 1, '2026-01-01T00:00:00Z');
                    INSERT INTO name_variants VALUES (2, 2, 'Departamento de Economia', 'departamento de economia', 'canonical', 'fea_portal', NULL, 1, '2026-01-01T00:00:00Z');
                    INSERT INTO name_variants VALUES (3, 3, 'Estudos Economicos', 'estudos economicos', 'canonical', 'openalex', NULL, 1, '2026-01-01T00:00:00Z');
                    INSERT INTO name_variants VALUES (4, 4, 'Monetary Policy Paper', 'monetary policy paper', 'canonical', 'openalex', NULL, 1, '2026-01-01T00:00:00Z');
                    INSERT INTO external_ids VALUES ('openalex_author', 'A101', 1, 'person', 'source_asserted', 9500, 'openalex', 1, '2026-01-01T00:00:00Z');
                    INSERT INTO external_ids VALUES ('openalex_author', 'A102', 1, 'person', 'source_asserted', 9000, 'openalex', 0, '2026-01-02T00:00:00Z');
                    INSERT INTO external_ids VALUES ('issn', '0101-4161', 3, 'venue', 'source_asserted', 9500, 'openalex', 1, '2026-01-01T00:00:00Z');
                    INSERT INTO external_ids VALUES ('doi', '10.1000/v53', 4, 'work', 'source_asserted', 9800, 'crossref', 1, '2026-01-01T00:00:00Z');
                    INSERT INTO affiliations VALUES (1, 1, 2, 'faculty_active', 'Docente Ativo', '2020-01-01', 'year', NULL, NULL, 'fea_portal', NULL);
                    INSERT INTO work_authorships VALUES (1, 4, 1, 'Ana Costa', 'ana costa', 'USP', 1, 'exact_name_context', 9500, 1, 'openalex');
                    INSERT INTO work_keywords VALUES (4, 'Inflation', 'inflation', 'openalex');
                    INSERT INTO work_jel_codes VALUES (4, 'E52', 'local_fulltext');
                    INSERT INTO work_metric_snapshots VALUES (4, 'openalex', '2026-01-01', 12, 30, 1500);
                    """
                )

            counts = ensure_schema(db_path)
            assert counts is not None
            self.assertEqual(counts["persons"], 1)
            self.assertEqual(counts["works"], 1)
            self.assertTrue((Path(tmp) / "v53.v53_backup.sqlite").exists())

            with open_sqlite(db_path) as conn:
                tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                p = conn.execute("SELECT full_name, openalex_id, department_code FROM persons WHERE person_id = 1").fetchone()
                ext_p = conn.execute(
                    "SELECT external_id FROM source_records WHERE subject_type = 'person' AND subject_id = 1 AND external_id = 'A102'"
                ).fetchone()
                w = conn.execute("SELECT title, doi, keywords, jel_codes, fwci, consistency_score, abstract_source FROM works WHERE work_id = 4").fetchone()
                vw = conn.execute("SELECT full_name, title, qualis_stratum FROM v_faculty_works WHERE work_id = 4").fetchone()
                sr_cnt = conn.execute("SELECT COUNT(*) FROM source_records WHERE subject_id = 4 AND subject_type = 'work'").fetchone()[0]

            self.assertEqual(tables, set(ALL_TABLES))
            self.assertEqual(p["full_name"], "Ana Costa")
            self.assertEqual(p["openalex_id"], "A101")
            self.assertIsNotNone(ext_p)
            self.assertEqual(p["department_code"], "usp.fea.eae")
            self.assertEqual(w["title"], "Monetary Policy Paper")
            self.assertEqual(w["doi"], "10.1000/v53")
            self.assertIn("Inflation", w["keywords"])
            self.assertIn("E52", w["jel_codes"])
            self.assertAlmostEqual(w["fwci"], 1.5)
            self.assertAlmostEqual(w["consistency_score"], 0.95)
            self.assertEqual(w["abstract_source"], "openalex")
            self.assertEqual((vw["full_name"], vw["title"], vw["qualis_stratum"]), ("Ana Costa", "Monetary Policy Paper", "A1"))
            self.assertGreaterEqual(sr_cnt, 1)

    def test_schema_has_zero_json_columns_and_migrates_json_v13_losslessly(self) -> None:
        from academic_core.sql_schema import FULL_SCHEMA_SQL

        self.assertNotIn("_json", FULL_SCHEMA_SQL.lower())
        self.assertNotIn("json_valid", FULL_SCHEMA_SQL.lower())

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "json_v13.sqlite"
            now = "2026-01-01T00:00:00Z"
            with open_sqlite(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE persons (
                        person_id INTEGER PRIMARY KEY,
                        full_name TEXT NOT NULL,
                        normalized_name TEXT NOT NULL,
                        is_fea_faculty INTEGER NOT NULL DEFAULT 1,
                        is_student_representative INTEGER NOT NULL DEFAULT 0,
                        department TEXT NULL,
                        department_code TEXT NULL,
                        role_category TEXT NULL,
                        academic_title TEXT NULL,
                        email TEXT NULL,
                        phone TEXT NULL,
                        biography TEXT NULL,
                        orcid TEXT NULL,
                        openalex_id TEXT NULL,
                        lattes_id TEXT NULL,
                        profile_url TEXT NULL,
                        extra_ids_json TEXT NOT NULL DEFAULT '{}',
                        links_json TEXT NOT NULL DEFAULT '{}',
                        degrees_json TEXT NOT NULL DEFAULT '[]',
                        fundings_json TEXT NOT NULL DEFAULT '[]',
                        topics_json TEXT NOT NULL DEFAULT '[]',
                        works_count INTEGER NULL,
                        cited_by_count INTEGER NULL,
                        awards_count INTEGER NULL,
                        h_index INTEGER NULL,
                        i10_index INTEGER NULL,
                        two_year_mean_citedness REAL NULL,
                        consistency_score REAL NOT NULL DEFAULT 0.35,
                        discovery_source TEXT NOT NULL,
                        field_sources_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE person_aliases (
                        alias_id INTEGER PRIMARY KEY,
                        person_id INTEGER NOT NULL,
                        raw_name TEXT NOT NULL,
                        normalized_name TEXT NOT NULL,
                        alias_kind TEXT NOT NULL DEFAULT 'source_spelling',
                        source_system TEXT NOT NULL,
                        is_canonical INTEGER NOT NULL DEFAULT 0,
                        first_seen_at TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE person_affiliations (
                        affiliation_id INTEGER PRIMARY KEY,
                        person_id INTEGER NOT NULL,
                        institution_name TEXT NOT NULL,
                        department_code TEXT NULL,
                        role TEXT NULL,
                        start_year INTEGER NULL,
                        end_year INTEGER NULL,
                        is_current INTEGER NOT NULL DEFAULT 0,
                        source_system TEXT NOT NULL,
                        source_url TEXT NULL
                    ) STRICT;
                    CREATE TABLE person_yearly_metrics (
                        person_id INTEGER NOT NULL,
                        source_system TEXT NOT NULL,
                        metric_year INTEGER NOT NULL,
                        works_count INTEGER NOT NULL DEFAULT 0,
                        oa_works_count INTEGER NOT NULL DEFAULT 0,
                        cited_by_count INTEGER NOT NULL DEFAULT 0,
                        observed_at TEXT NOT NULL,
                        PRIMARY KEY (person_id, source_system, metric_year)
                    ) STRICT;
                    CREATE TABLE venues (
                        venue_id INTEGER PRIMARY KEY,
                        name TEXT NOT NULL,
                        normalized_name TEXT NOT NULL,
                        venue_type TEXT NOT NULL DEFAULT 'other',
                        issn TEXT NULL,
                        openalex_id TEXT NULL,
                        extra_ids_json TEXT NOT NULL DEFAULT '{}',
                        publisher_name TEXT NULL,
                        qualis_stratum TEXT NULL,
                        sjr_quartile TEXT NULL,
                        sjr_score REAL NULL,
                        discovery_source TEXT NOT NULL,
                        field_sources_json TEXT NOT NULL DEFAULT '{}',
                        updated_at TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE works (
                        work_id INTEGER PRIMARY KEY,
                        title TEXT NOT NULL,
                        normalized_title TEXT NOT NULL,
                        work_type TEXT NOT NULL,
                        publication_year INTEGER NULL,
                        publication_date TEXT NULL,
                        language TEXT NULL,
                        venue_id INTEGER NULL,
                        publisher_name TEXT NULL,
                        volume TEXT NULL,
                        issue TEXT NULL,
                        first_page TEXT NULL,
                        last_page TEXT NULL,
                        doi TEXT NULL,
                        openalex_id TEXT NULL,
                        isbn TEXT NULL,
                        pmcid TEXT NULL,
                        source_url TEXT NULL,
                        extra_ids_json TEXT NOT NULL DEFAULT '{}',
                        abstract TEXT NULL,
                        tldr TEXT NULL,
                        keywords_json TEXT NOT NULL DEFAULT '[]',
                        jel_codes_json TEXT NOT NULL DEFAULT '[]',
                        topics_json TEXT NOT NULL DEFAULT '[]',
                        sdgs_json TEXT NOT NULL DEFAULT '[]',
                        grants_json TEXT NOT NULL DEFAULT '[]',
                        references_json TEXT NOT NULL DEFAULT '[]',
                        degree_level TEXT NULL,
                        program_name TEXT NULL,
                        defense_date TEXT NULL,
                        page_count INTEGER NULL,
                        oa_status TEXT NOT NULL DEFAULT 'unknown',
                        oa_version TEXT NULL,
                        license_url TEXT NULL,
                        cited_by_count INTEGER NOT NULL DEFAULT 0,
                        reference_count INTEGER NULL,
                        fwci REAL NULL,
                        retrieval_status TEXT NOT NULL DEFAULT 'pending',
                        is_faculty_work INTEGER NOT NULL DEFAULT 0,
                        has_doi_resolved_by_title INTEGER NOT NULL DEFAULT 0,
                        has_title_match_only INTEGER NOT NULL DEFAULT 0,
                        consistency_score REAL NOT NULL DEFAULT 0.0,
                        discovery_source TEXT NOT NULL,
                        field_sources_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE work_contributions (
                        contribution_id INTEGER PRIMARY KEY,
                        work_id INTEGER NOT NULL,
                        person_id INTEGER NULL,
                        role TEXT NOT NULL,
                        author_position INTEGER NULL,
                        raw_person_name TEXT NOT NULL,
                        normalized_person_name TEXT NOT NULL,
                        raw_affiliation TEXT NULL,
                        is_corresponding INTEGER NOT NULL DEFAULT 0,
                        match_method TEXT NULL,
                        match_confidence REAL NOT NULL DEFAULT 0.0,
                        source_system TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE work_files (
                        work_file_id INTEGER PRIMARY KEY,
                        work_id INTEGER NOT NULL,
                        file_format TEXT NOT NULL,
                        sha256 TEXT NOT NULL,
                        byte_size INTEGER NOT NULL DEFAULT 0,
                        storage_path TEXT NOT NULL,
                        source_url TEXT NULL,
                        source_system TEXT NOT NULL,
                        retrieval_method TEXT NOT NULL,
                        retrieved_at TEXT NOT NULL,
                        extracted_page_count INTEGER NULL,
                        extracted_word_count INTEGER NULL,
                        text_extracted_at TEXT NULL
                    ) STRICT;
                    CREATE TABLE courses (
                        course_id INTEGER PRIMARY KEY,
                        course_code TEXT NOT NULL,
                        version_number INTEGER NOT NULL DEFAULT 0,
                        course_level TEXT NOT NULL,
                        department_code TEXT NOT NULL DEFAULT 'usp.fea.eae',
                        title TEXT NOT NULL,
                        title_en TEXT NULL,
                        credits_lecture INTEGER NULL,
                        credits_work INTEGER NULL,
                        total_hours INTEGER NULL,
                        course_type TEXT NULL,
                        activation_date TEXT NULL,
                        deactivation_date TEXT NULL,
                        objectives TEXT NULL,
                        syllabus_summary TEXT NULL,
                        program_text TEXT NULL,
                        evaluation_text TEXT NULL,
                        bibliography_text TEXT NULL,
                        source_system TEXT NOT NULL,
                        source_url TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE course_offerings (
                        offering_id INTEGER PRIMARY KEY,
                        course_code TEXT NOT NULL,
                        offering_code TEXT NOT NULL,
                        course_level TEXT NOT NULL DEFAULT 'undergraduate',
                        year INTEGER NULL,
                        start_date TEXT NULL,
                        end_date TEXT NULL,
                        offering_type TEXT NULL,
                        schedules_json TEXT NOT NULL DEFAULT '[]',
                        source_system TEXT NOT NULL,
                        source_url TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE course_instructors (
                        instructor_id INTEGER PRIMARY KEY,
                        person_id INTEGER NOT NULL,
                        course_code TEXT NOT NULL,
                        version_number INTEGER NULL,
                        offering_code TEXT NULL,
                        role TEXT NOT NULL,
                        raw_instructor_name TEXT NULL,
                        source_system TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE source_records (
                        source_record_id INTEGER PRIMARY KEY,
                        subject_type TEXT NOT NULL,
                        subject_id INTEGER NOT NULL,
                        source_system TEXT NOT NULL,
                        source_key TEXT NOT NULL,
                        source_url TEXT NULL,
                        raw_label TEXT NULL,
                        observed_fields_json TEXT NOT NULL DEFAULT '{}',
                        first_seen_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL
                    ) STRICT;
                    CREATE TABLE collection_tasks (
                        task_id INTEGER PRIMARY KEY,
                        run_id INTEGER NOT NULL,
                        pipeline_stage TEXT NOT NULL,
                        source_system TEXT NOT NULL,
                        task_type TEXT NOT NULL,
                        subject_type TEXT NULL,
                        subject_id INTEGER NULL,
                        target_key TEXT NULL,
                        status TEXT NOT NULL,
                        reason_code TEXT NULL,
                        http_status INTEGER NULL,
                        detail TEXT NULL,
                        recorded_at TEXT NOT NULL
                    ) STRICT;
                    """
                )
                conn.execute(
                    """
                    INSERT INTO persons (
                        person_id, full_name, normalized_name, is_fea_faculty, openalex_id,
                        extra_ids_json, links_json, degrees_json, fundings_json, topics_json,
                        discovery_source, field_sources_json, created_at, updated_at
                    ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, 'fea_portal', ?, ?, ?)
                    """,
                    (
                        1,
                        "Ana Costa",
                        "ana costa",
                        "A101",
                        '{"openalex": ["A102"]}',
                        '{"fea_profile": "https://fea.usp.br/ana", "photo": "https://fea.usp.br/themes/custom/mercurio-fea.webp", "lattes": "http://lattes.cnpq.br/123", "external": ["https://scholar.google.com/citations?user=ana"]}',
                        '[{"degree_title": "PhD in Economics", "institution": "USP", "start_year": 2010, "end_year": 2014}]',
                        '[{"title": "Monetary Shocks", "organization": "FAPESP", "start_year": 2022, "end_year": 2023}]',
                        '[{"display_name": "Monetary Policy", "field": {"display_name": "Economics"}, "domain": {"display_name": "Social Sciences"}}]',
                        '{"abstract": "openalex"}',
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO venues (venue_id, name, normalized_name, venue_type, issn, extra_ids_json, discovery_source, updated_at)
                    VALUES (1, 'Journal of Money', 'journal of money', 'journal', '1111-1111', '{"issns": ["1111-1111", "2222-2222"]}', 'openalex', ?)
                    """,
                    (now,),
                )
                conn.execute(
                    """
                    INSERT INTO works (
                        work_id, work_type, title, normalized_title, publication_year,
                        extra_ids_json, venue_id, abstract, keywords_json, jel_codes_json, topics_json,
                        sdgs_json, grants_json, references_json, discovery_source, field_sources_json,
                        created_at, updated_at
                    ) VALUES (?, 'journal_article', 'Inflation Dynamics', 'inflation dynamics', 2023,
                        '{"arxiv": "2301.00001"}', 1, 'Inflation model abstract.', '["Inflation", "Taylor Rule"]', '["E52"]',
                        '[{"display_name": "Monetary Policy"}]', '[{"display_name": "Decent Work"}]',
                        '[{"funder_display_name": "CNPq", "award_id": "42"}]', '["https://openalex.org/W2"]',
                        'openalex', '{"abstract": "crossref"}', ?, ?)
                    """,
                    (1, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO courses (course_id, course_code, version_number, title, course_level, source_system, source_url)
                    VALUES (1, 'EAE0101', 1, 'Macro', 'undergraduate', 'uspdigital', 'https://uspdigital.usp.br/EAE0101')
                    """
                )
                conn.execute(
                    """
                    INSERT INTO course_offerings (offering_id, course_code, offering_code, schedules_json, source_system, source_url)
                    VALUES (1, 'EAE0101', '2026101', '[{"weekday": "ter", "start_time": "08:00", "end_time": "10:00"}]', 'uspdigital', 'https://uspdigital.usp.br/EAE0101/off')
                    """
                )
                conn.execute(
                    """
                    INSERT INTO source_records (
                        source_record_id, subject_type, subject_id, source_system, source_key,
                        raw_label, observed_fields_json, first_seen_at, last_seen_at
                    ) VALUES (1, 'person', 1, 'fea_portal', 'fea:ana-costa', 'Ana Costa', '{"lattes": "1234567890123456"}', ?, ?)
                    """,
                    (now, now),
                )

            ensure_schema(db_path)
            self.assertTrue((Path(tmp) / "json_v13.pre_nojson_backup.sqlite").exists())

            with open_sqlite(db_path) as conn:
                for tbl in ALL_TABLES:
                    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
                    self.assertFalse(any(c.endswith("_json") for c in cols), f"{tbl} still has *_json: {cols}")

                p = conn.execute("SELECT * FROM persons WHERE person_id = 1").fetchone()
                self.assertEqual(p["lattes_url"], "http://lattes.cnpq.br/123")
                self.assertIsNone(p["photo_url"])
                self.assertEqual(p["google_scholar_url"], "https://scholar.google.com/citations?user=ana")
                self.assertEqual(p["primary_topic"], "Monetary Policy")
                self.assertEqual(p["primary_field"], "Economics")
                self.assertEqual(p["primary_domain"], "Social Sciences")
                self.assertIn("PhD in Economics", p["educations_summary"])
                self.assertIn("Monetary Shocks", p["fundings_summary"])

                ext = conn.execute(
                    "SELECT source_system, id_provider, external_id FROM source_records WHERE subject_type = 'person' AND subject_id = 1 AND external_id = 'A102'"
                ).fetchone()
                self.assertIsNotNone(ext)
                sr_orig = conn.execute(
                    "SELECT id_provider, external_id FROM source_records WHERE source_record_id = 1"
                ).fetchone()
                self.assertIsNotNone(sr_orig)
                self.assertEqual((sr_orig["id_provider"], sr_orig["external_id"]), ("lattes", "1234567890123456"))

                v = conn.execute("SELECT issn, eissn FROM venues WHERE venue_id = 1").fetchone()
                self.assertEqual(v["issn"], "1111-1111")
                self.assertEqual(v["eissn"], "2222-2222")

                w = conn.execute("SELECT * FROM works WHERE work_id = 1").fetchone()
                self.assertEqual(w["arxiv_id"], "2301.00001")
                self.assertEqual(w["abstract_source"], "crossref")
                self.assertEqual(w["keywords"], "Inflation; Taylor Rule")
                self.assertEqual(w["jel_codes"], "E52")
                self.assertEqual(w["primary_topic"], "Monetary Policy")
                self.assertEqual(w["sdgs"], "Decent Work")
                self.assertEqual(w["grants"], "CNPq (42)")
                self.assertEqual(w["referenced_works"], "W2")

                o = conn.execute("SELECT schedule_text FROM course_offerings WHERE offering_id = 1").fetchone()
                self.assertEqual(o["schedule_text"], "Ter 08:00-10:00")

    def test_load_faculty_overrides_handles_file_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = load_faculty_overrides(Path(tmp) / "missing.toml")
            self.assertEqual(missing.canonicalize_name("Ana Costa"), "ana costa")
            self.assertEqual(missing.get_pin("ana costa"), {})

            ov_file = Path(tmp) / "faculty_overrides.toml"
            ov_file.write_text(
                '[aliases]\n'
                '"Juan Herstajn Moldau" = "Juan Hersztajn Moldau"\n\n'
                '[pins."David Daniel Turchick Rubin"]\n'
                'openalex_id = "A123"\n',
                encoding="utf-8",
            )
            ov = load_faculty_overrides(ov_file)
            self.assertEqual(ov.canonicalize_name("Juan Herstajn Moldau"), "juan hersztajn moldau")
            self.assertEqual(ov.get_pin("david daniel turchick rubin")["openalex_id"], "A123")

    def test_run_database_audit_flags_non_economics_faculty_and_missing_doi_publications(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "audit.sqlite"
            ensure_schema(db_path)
            now = "2026-01-01T00:00:00Z"
            resolver = PersonResolver()
            with open_sqlite(db_path) as conn:
                hom_id = resolver.resolve_person(
                    conn,
                    raw_name="Homonym Person",
                    source_system="fea_portal",
                    openalex_id="A999",
                    consistency_score=-0.30,
                    now_iso=now,
                ).person_id
                assert hom_id is not None
                conn.execute(
                    "UPDATE persons SET primary_topic = ?, primary_field = ?, topics_summary = ? WHERE person_id = ?",
                    ("Soft Robotics", "Engineering", "Soft Robotics", hom_id),
                )
                stu_id = resolver.resolve_person(
                    conn,
                    raw_name="Student Rep",
                    source_system="fea_portal",
                    department_code="usp.fea.eae",
                    now_iso=now,
                ).person_id
                assert stu_id is not None
                conn.execute("UPDATE persons SET is_student_representative = 1 WHERE person_id = ?", (stu_id,))

                conn.execute(
                    """
                    INSERT INTO venues (
                        name, normalized_name, venue_type, issn, qualis_stratum,
                        discovery_source, updated_at
                    ) VALUES ('Estudos Economicos', 'estudos economicos', 'journal', '0101-4161', 'A2', 'openalex', ?)
                    """,
                    (now,),
                )
                vid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
                conn.execute(
                    """
                    INSERT INTO works (
                        title, normalized_title, work_type, venue_id, abstract, abstract_source,
                        keywords, jel_codes, consistency_score,
                        discovery_source, created_at, updated_at
                    ) VALUES ('Working Paper 1', 'working paper 1', 'working_paper', ?, 'Long abstract text here.', 'openalex',
                              'Inflation', 'E52', -0.10, 'openalex', ?, ?)
                    """,
                    (vid, now, now),
                )
                wid = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
                conn.execute(
                    """
                    INSERT INTO work_files (
                        work_id, file_format, sha256, byte_size, storage_path, source_url,
                        source_system, retrieval_method, retrieved_at,
                        extracted_page_count, extracted_word_count, text_extracted_at
                    ) VALUES (?, 'txt', ?, 120, '/tmp/p1.txt', 'https://ex.org/1.txt', 'openalex', 'api', ?, 1, 50, ?)
                    """,
                    (wid, "c" * 64, now, now),
                )

            report = run_database_audit(db_path)
            self.assertEqual(report["integrity_check"], "ok")
            self.assertEqual(report["foreign_key_check"], [])
            self.assertEqual(len(report["review_recommended_faculty"]), 1)
            self.assertLess(report["review_recommended_faculty"][0]["consistency_score"], 0.0)
            self.assertEqual(report["student_representatives_count"], 1)
            self.assertEqual(report["publications_without_doi"], 1)
            self.assertGreaterEqual(report["publications_by_consistency_band"].get("inconsistent_<0.0", 0), 1)
            cov = report["publication_metadata_coverage"]
            self.assertEqual(cov["with_abstract"], 1)
            self.assertEqual(cov["with_keywords"], 1)
            self.assertEqual(cov["with_jel_codes"], 1)
            self.assertEqual(cov["with_isbn_or_issn"], 1)
            self.assertEqual(cov["with_qualis_or_sjr"], 1)
            self.assertEqual(cov["full_text_extracted"], 1)

    def test_consistency_score_formulas_and_bounds(self) -> None:
        self.assertEqual(clamp_score(2.5), 1.0)
        self.assertEqual(clamp_score(-3.0), -1.0)
        self.assertEqual(legacy_confidence_to_score("high"), 0.85)
        self.assertEqual(legacy_confidence_to_score("review_recommended"), -0.5)
        self.assertEqual(compute_faculty_consistency_score(identity_source="unmatched"), 0.0)
        self.assertGreaterEqual(
            compute_faculty_consistency_score(
                identity_source="orcid",
                has_usp_affiliation=True,
                domain_relevant=True,
                year_overlap=True,
            ),
            0.9,
        )
        self.assertLess(
            compute_faculty_consistency_score(
                identity_source="name_variant",
                has_usp_affiliation=False,
                domain_relevant=False,
            ),
            0.0,
        )
        self.assertEqual(
            compute_publication_consistency_score(
                has_doi=True,
                faculty_consistency_score=0.9,
                authoritative_source=True,
            ),
            1.0,
        )
        self.assertAlmostEqual(
            compute_publication_consistency_score(
                has_doi=True,
                faculty_consistency_score=0.9,
                authoritative_source=True,
                doi_resolved_by_title=True,
            ),
            0.95,
        )
        self.assertLess(
            compute_publication_consistency_score(
                has_doi=False,
                faculty_consistency_score=-0.4,
                used_fallback_scraper=True,
                missing_date=True,
            ),
            0.0,
        )
        self.assertEqual(
            compute_mentorship_consistency_score(
                mentor_exact_match=True,
                institutional_unit_verified=True,
                degree_level_known=True,
                defense_year_known=True,
            ),
            1.0,
        )

    def test_completeness_score_formulas_and_bounds(self) -> None:
        self.assertEqual(clamp_unit_score(1.4), 1.0)
        self.assertEqual(clamp_unit_score(-0.2), 0.0)
        self.assertEqual(compute_faculty_completeness_score({}), 0.0)
        self.assertEqual(
            compute_faculty_completeness_score(
                {
                    "departamento": "Economia",
                    "titulacao": "Doutor",
                    "openalex_id": "A1",
                    "orcid_url": "https://orcid.org/0000-0001",
                    "lattes_url": "http://lattes.cnpq.br/123",
                    "works_count_openalex": 10,
                    "h_index": 5,
                    "primary_topic": "Econometrics",
                    "educations_summary": "PhD — USP",
                }
            ),
            1.0,
        )
        self.assertAlmostEqual(
            compute_faculty_completeness_score({"departamento": "Economia", "orcid_url": "https://orcid.org/0000-0001"}),
            0.20,
        )

        self.assertEqual(compute_publication_completeness_score({}), 0.0)
        self.assertAlmostEqual(
            compute_publication_completeness_score({"title": "Working Paper", "tldr": "Short summary."}),
            0.18,
        )
        self.assertEqual(
            compute_publication_completeness_score(
                {
                    "title": "Monetary Policy",
                    "authors": "Ana Costa",
                    "publication_date": "2024-01-01",
                    "venue": "Journal of Economics",
                    "doi": "10.1000/test",
                    "abstract": "Detailed abstract.",
                    "keywords": "Inflation",
                    "download_status": "downloaded",
                    "full_text_extracted": 1,
                    "cited_by_count": 5,
                }
            ),
            1.0,
        )

    def test_classify_publication_category(self) -> None:
        self.assertEqual(
            classify_publication_category("article", "SSRN Electronic Journal", "Working Paper on Growth"),
            "working-paper",
        )
        self.assertEqual(
            classify_publication_category("article", "World Development", "Regional Inequality"),
            "journal-article",
        )
        self.assertEqual(
            classify_publication_category("dissertation", None, "Essays in Macroeconomics"),
            "thesis-dissertation",
        )
        self.assertEqual(
            classify_publication_category("book-chapter", "Springer", "Chapter 1"),
            "book-chapter",
        )
        self.assertEqual(
            classify_publication_category(None, "Anais do Encontro Nacional de Economia", "Estudo"),
            "conference-paper",
        )
        self.assertEqual(classify_publication_category(None, None, "Uncategorized"), "other")


class TestHttpAndConfig(unittest.TestCase):
    def test_http_cache_respects_ttl_and_breaker_blocks_repeated_timeouts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = HttpCache(Path(tmp) / "cache.sqlite", ttl_hours=1)
            cache.set("GET", "https://example.org/a", 200, "hello", content_type="text/plain")
            hit = cache.get("GET", "https://example.org/a")
            assert hit is not None
            self.assertEqual(hit["body"], "hello")
            self.assertEqual(cache.stats()["status_200"], 1)

            expired_cache = HttpCache(Path(tmp) / "cache.sqlite", ttl_hours=0)
            time.sleep(0.01)
            self.assertIsNone(expired_cache.get("GET", "https://example.org/a"))

        breaker = HostCircuitBreaker(max_failures=2)
        url = "https://slow.example.org/paper.pdf"
        self.assertFalse(breaker.is_blocked(url))
        breaker.record_failure(url, "Read timed out")
        self.assertFalse(breaker.is_blocked(url))
        breaker.record_failure(url, "Connection refused")
        self.assertTrue(breaker.is_blocked(url))
        breaker.record_success(url)
        self.assertFalse(breaker.is_blocked(url))

    def test_cached_http_client_serves_from_cache_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.toml"
            cfg_file.write_text(
                '[paths]\ncache_dir = "cache"\ndata_dir = "data"\nlogs_dir = "logs"\n'
                'http_cache_db = "cache/http_cache.sqlite"\ndatabase = "data/db.sqlite"\n'
                'publications_cache_dir = "cache/pubs"\n'
                'publications_raw_dir = "cache/pubs/raw"\n'
                '[http]\nuser_agent = "test"\ntimeout_seconds = 5\nmax_retries = 1\n'
                'retry_backoff_seconds = 0.0\nrequest_delay_seconds = 0.0\ncache_ttl_hours = 24\n'
                'mailto = "a@b.c"\n',
                encoding="utf-8",
            )
            paths, http_settings, _ = load_base_config(cfg_file)
            cache = HttpCache(paths.http_cache_db, ttl_hours=24)
            cache.set("GET", "https://cached.example/page", 200, "<html>ok</html>")

            client = CachedHttpClient(http_settings, cache, use_cache=True)
            with patch.object(client.session, "request", side_effect=AssertionError("should not call network")):
                resp = client.get("https://cached.example/page")
            assert resp is not None
            self.assertTrue(resp.from_cache)
            self.assertEqual(resp.text, "<html>ok</html>")
            client.close()


class TestRelationalArchitectureAndEntityResolution(unittest.TestCase):
    def test_strict_check_constraints_and_fk_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "strict.sqlite"
            ensure_schema(db_path)
            now = "2026-01-01T00:00:00Z"
            resolver = PersonResolver()
            with open_sqlite(db_path) as conn:
                # Valid email with dot in local-part (regression test for INSTR bug)
                pid = resolver.resolve_person(
                    conn,
                    raw_name="Alexandre Macchione Saes",
                    email="alexandre.saes@usp.br",
                    source_system="fea_portal",
                    now_iso=now,
                ).person_id
                assert pid is not None
                # Non-ISO date must fail CHECK constraint
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO works (title, normalized_title, work_type, publication_date, discovery_source, created_at, updated_at) VALUES ('Bad Date', 'bad date', 'other', '05/12/2026', 'openalex', ?, ?)",
                        (now, now),
                    )
                # Invalid affiliation date must fail
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        """
                        INSERT INTO person_affiliations (person_id, organization_name, role_code, source_system, end_date)
                        VALUES (?, 'FEA-USP', 'faculty_active', 'fea_portal', 'bad-date')
                        """,
                        (pid,),
                    )
                # Consistency outside [-1.0, 1.0] must fail
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        """
                        INSERT INTO works (title, normalized_title, work_type, discovery_source, consistency_score, created_at, updated_at)
                        VALUES ('Bad Score', 'bad score', 'other', 'openalex', 1.5, ?, ?)
                        """,
                        (now, now),
                    )

    def test_three_step_person_resolution_is_homonym_safe_and_merges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "er.sqlite"
            ensure_schema(db_path)
            now = "2026-01-01T00:00:00Z"
            resolver = PersonResolver(fuzzy_threshold=0.85, runner_up_margin=0.10, year_window=10)

            with open_sqlite(db_path) as conn:
                p_eae = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="fea_portal",
                    orcid="0000-0001-2345-6789",
                    department_code="usp.fea.eae",
                    now_iso=now,
                ).person_id
                assert p_eae is not None
                p_ead = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="fea_portal",
                    department_code="usp.fea.ead",
                    now_iso=now,
                ).person_id
                assert p_ead is not None
                self.assertNotEqual(p_eae, p_ead)

                # Step 1: exact ORCID resolves immediately even with abbreviated name
                out1 = resolver.resolve_person(
                    conn,
                    raw_name="C. Silva",
                    source_system="orcid",
                    orcid="0000-0001-2345-6789",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertEqual((out1.person_id, out1.match_method), (p_eae, "exact_external_id"))

                # Step 2: homonym resolved unambiguously by department context
                out2 = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="fea_portal",
                    department_code="usp.fea.ead",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertEqual((out2.person_id, out2.match_method), (p_ead, "exact_name_context"))

                # Ambiguous homonym without department stays unresolved when allow_create=False
                out3 = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="capes",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertIsNone(out3.person_id)

                # Assigning external ID + merge_persons consolidates cleanly
                assign_person_external_id(
                    conn,
                    person_id=p_eae,
                    provider_code="openalex_author",
                    raw_value="A5050",
                    source_system="manual",
                    now_iso=now,
                )
                dup_id = resolver.resolve_person(
                    conn,
                    raw_name="Duplicate Profile",
                    source_system="fea_portal",
                    now_iso=now,
                ).person_id
                assert dup_id is not None
                merge_persons(conn, dup_id, p_eae, now_iso=now)
                self.assertIsNone(conn.execute("SELECT person_id FROM persons WHERE person_id = ?", (dup_id,)).fetchone())

    def test_fan_out_free_cte_aggregation_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cte.sqlite"
            ensure_schema(db_path)
            now = "2026-01-01T00:00:00Z"
            resolver = PersonResolver()
            with open_sqlite(db_path) as conn:
                pid = resolver.resolve_person(
                    conn,
                    raw_name="Ana Costa",
                    source_system="fea_portal",
                    department_code="usp.fea.eae",
                    now_iso=now,
                ).person_id
                assert pid is not None
                # 2 faculty works (1 OA)
                for i, oa in enumerate(("gold", "closed"), start=1):
                    cur_w = conn.execute(
                        "INSERT INTO works (title, normalized_title, work_type, publication_year, publication_date, oa_status, cited_by_count, discovery_source, is_faculty_work, created_at, updated_at) VALUES (?, ?, 'journal_article', 2022, '2022-01-01', ?, ?, 'openalex', 1, ?, ?)",
                        (f"Paper {i}", f"paper {i}", oa, 10 * i, now, now),
                    )
                    wid = int(cur_w.lastrowid or 0)
                    conn.execute(
                        """
                        INSERT INTO work_contributions (
                            work_id, person_id, role, position, raw_person_name,
                            normalized_person_name, match_method, match_confidence, source_system
                        ) VALUES (?, ?, 'author', 1, 'Ana Costa', 'ana costa', 'exact_name_context', 0.95, 'openalex')
                        """,
                        (wid, pid),
                    )
                # 3 distinct courses taught across offerings
                for ccode in ("EAE0101", "EAE0102", "EAE0103"):
                    conn.execute(
                        "INSERT INTO courses (course_code, version_number, course_level, department_code, title, source_system, source_url) VALUES (?, 1, 'undergraduate', 'usp.fea.eae', 'Intro', 'jupiterweb', 'https://uspdigital.usp.br/jupiterweb')",
                        (ccode,),
                    )
                    conn.execute(
                        "INSERT INTO course_offerings (course_code, offering_code, course_level, year, start_date, end_date, source_system, source_url) VALUES (?, '2024101', 'undergraduate', 2024, '2024-02-01', '2024-06-30', 'jupiterweb', 'https://uspdigital.usp.br/jupiterweb')",
                        (ccode,),
                    )
                    conn.execute(
                        "INSERT INTO course_instructors (person_id, course_code, offering_code, role, source_system) VALUES (?, ?, '2024101', 'offering_instructor', 'jupiterweb')",
                        (pid, ccode),
                    )
                # 4 advised theses
                for t in range(4):
                    cur_t = conn.execute(
                        "INSERT INTO works (title, normalized_title, work_type, publication_year, publication_date, degree_level, defense_date, discovery_source, created_at, updated_at) VALUES (?, ?, 'thesis', 2023, '2023-01-01', 'masters', '2023-05-01', 'capes', ?, ?)",
                        (f"Thesis {t}", f"thesis {t}", now, now),
                    )
                    twid = int(cur_t.lastrowid or 0)
                    conn.execute(
                        "INSERT INTO work_contributions (work_id, person_id, role, raw_person_name, normalized_person_name, match_method, match_confidence, source_system) VALUES (?, ?, 'advisor', 'Ana Costa', 'ana costa', 'exact_name_context', 0.95, 'capes')",
                        (twid, pid),
                    )

                summary = query_department_faculty_summary(conn, department_code="usp.fea.eae", start_year=2015, end_year=2024)
                view_summary = conn.execute("SELECT * FROM v_faculty_summary WHERE person_id = ?", (pid,)).fetchone()

            self.assertEqual(len(summary), 1)
            row = summary[0]
            self.assertEqual(row["work_count"], 2)
            self.assertEqual(row["open_access_work_count"], 1)
            self.assertEqual(row["course_count"], 3)
            self.assertEqual(row["masters_advised_count"], 4)
            assert view_summary is not None
            self.assertEqual((view_summary["work_count"], view_summary["course_count"], view_summary["masters_advised_count"]), (2, 3, 4))


class TestQuotaTrackingAndCapesCatalog(unittest.TestCase):
    def test_quota_guard_trips_without_sleeping_and_tracker_emits_warnings(self) -> None:
        guard = ServiceQuotaGuard(default_delay_seconds=0.0, safety_reserve_remaining=5, max_requests_per_source=0)
        with self.assertRaises(QuotaExhaustedError) as ctx_429:
            guard.observe_response("openalex", "https://api.openalex.org/works", 429, {})
        self.assertEqual(ctx_429.exception.reason_code, "http_429")
        self.assertEqual(guard.is_exhausted("openalex"), "http_429")

        with self.assertRaises(QuotaExhaustedError) as ctx_res:
            guard.observe_response("orcid", "https://pub.orcid.org/v3.0/search", 200, {"X-RateLimit-Remaining": "3"})
        self.assertEqual(ctx_res.exception.reason_code, "rate_limit_preventive")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "track.sqlite"
            ensure_schema(db_path)
            tracker = CollectionRunTracker(db_path, "faculty")
            tracker.start()
            n = tracker.mark_remaining_not_collected(
                source_system_code="openalex",
                task_type_code="openalex_works",
                targets=[(None, "k1", "Ana Costa"), (None, "k2", "Bruno Lima")],
                reason_code="rate_limit_preventive",
            )
            tracker.finish()
            warnings = tracker.build_end_of_run_warnings()
        self.assertEqual(n, 2)
        self.assertEqual(warnings["total_not_collected"], 2)
        self.assertTrue(warnings["messages"])

    def test_capes_package_filter_uuid_safe_year_and_dual_schema(self) -> None:
        self.assertTrue(
            is_capes_thesis_catalog_package({"name": "catalogo-de-teses-e-dissertacoes-1987-a-2012", "title": "Catálogo de Teses e Dissertações"})
        )
        self.assertFalse(
            is_capes_thesis_catalog_package({"name": "programas-de-pos-graduacao-stricto-sensu-no-brasil", "title": "Programas de Pós-Graduação"})
        )
        # UUID contains digits 2010 and 2052 that previously broke naive regexes
        self.assertEqual(
            extract_capes_resource_year("Arquivo CSV", "https://dadosabertos.capes.gov.br/dataset/1234/resource/b2010abc-2052-4111-9999-abcdef123456/download/dados_1991.csv"),
            1991,
        )
        with tempfile.TemporaryDirectory() as tmp:
            capes_dir = Path(tmp)
            wrong = capes_dir / "capes_2052.csv"
            wrong.write_text(
                "AnoBase;NomeIes;Programa;TituloTese;Autor;Orientador_1;Nivel\n"
                "1991;Universidade de Sao Paulo;Economia;Crescimento Economico;Joao Silva;Ana Costa;Mestrado\n",
                encoding="utf-8",
            )
            renamed = sanitize_local_capes_csv_files(capes_dir)
            self.assertEqual(renamed, {"capes_2052.csv": "capes_1991.csv"})
            self.assertTrue((capes_dir / "capes_1991.csv").exists())

            recs_legacy = list(iter_capes_csv_text(
                "AnoBase;NomeIes;Programa;TituloTese;Autor;Orientador_1;Nivel\n"
                "1991;Universidade de Sao Paulo;Economia;Crescimento Economico;Joao Silva;Ana Costa;Mestrado\n"
            ))
            recs_modern = list(iter_capes_csv_text(
                "AN_BASE;NM_ENTIDADE_ENSINO;NM_PROGRAMA;NM_PRODUCAO;NM_DISCENTE;NM_ORIENTADOR;NM_COORIENTADOR;NM_GRAU_ACADEMICO\n"
                "2023;UNIVERSIDADE DE SAO PAULO;ECONOMIA;Politica Monetaria;Maria Souza;Bruno Lima;Carla Dias;Doutorado\n"
            ))
            self.assertEqual((len(recs_legacy), recs_legacy[0].advisors), (1, ["Ana Costa"]))
            self.assertEqual((len(recs_modern), recs_modern[0].advisors, recs_modern[0].co_advisors), (1, ["Bruno Lima"], ["Carla Dias"]))


class TestDomainMappingsAndUnitOfWork(unittest.TestCase):
    def test_domain_mappings_normalize_work_types_degrees_sources_roles_and_orgs(self) -> None:
        from academic_core.domain_mappings import (
            AFFILIATION_ROLE_TO_CATEGORY,
            map_category_to_affiliation_role,
            map_category_to_work_type,
            normalize_degree_level_code,
            normalize_not_collected_reason,
            normalize_source_system_code,
            resolve_fea_organization_code,
        )

        self.assertEqual(map_category_to_work_type("journal-article"), "journal_article")
        self.assertEqual(map_category_to_work_type("journal_article"), "journal_article")
        self.assertEqual(map_category_to_work_type("working-paper"), "working_paper")
        self.assertEqual(map_category_to_work_type("repository-paper"), "working_paper")
        self.assertEqual(map_category_to_work_type("thesis-dissertation"), "thesis")
        self.assertEqual(map_category_to_work_type("thesis"), "thesis")
        self.assertEqual(map_category_to_work_type("white-paper"), "report")
        self.assertEqual(map_category_to_work_type("report"), "report")
        self.assertEqual(map_category_to_work_type("unknown-xyz"), "other")

        self.assertEqual(normalize_degree_level_code("graduacao_tcc"), "undergraduate_capstone")
        self.assertEqual(
            normalize_degree_level_code("Trabalho de Conclusão de Curso / Graduação"),
            "undergraduate_capstone",
        )
        self.assertEqual(normalize_degree_level_code("mestrado"), "masters")
        self.assertEqual(normalize_degree_level_code("mestrado_profissional"), "professional_masters")
        self.assertEqual(normalize_degree_level_code("Mestrado Profissional"), "professional_masters")
        self.assertEqual(normalize_degree_level_code("doutorado"), "doctorate")
        self.assertEqual(normalize_degree_level_code("Doutorado em Economia"), "doctorate")
        self.assertEqual(normalize_degree_level_code("livre_docencia"), "habilitation")

        self.assertEqual(normalize_source_system_code("fea"), "fea_portal")
        self.assertEqual(normalize_source_system_code("fea_portal:chefes"), "fea_portal")
        self.assertEqual(normalize_source_system_code("capes_catalog"), "capes")
        self.assertEqual(normalize_source_system_code("orcid:educations"), "orcid")
        self.assertEqual(normalize_source_system_code("api", fallback="crossref"), "crossref")
        self.assertEqual(normalize_source_system_code("unknown_src", fallback="legacy_sqlite"), "legacy_sqlite")

        self.assertEqual(normalize_not_collected_reason("timeout"), "read_timeout")
        self.assertEqual(normalize_not_collected_reason("unmapped", fallback="http_error"), "http_error")

        self.assertEqual(
            map_category_to_affiliation_role("Docente", is_student_representative=True),
            "student_representative",
        )
        for role, cat in AFFILIATION_ROLE_TO_CATEGORY.items():
            if role == "student_representative":
                self.assertEqual(
                    map_category_to_affiliation_role(cat, is_student_representative=True),
                    role,
                )
            else:
                self.assertEqual(map_category_to_affiliation_role(cat), role)

        self.assertEqual(resolve_fea_organization_code("Economia"), "usp.fea.eae")
        self.assertEqual(resolve_fea_organization_code("IPE-USP"), "usp.fea.eae")
        self.assertEqual(resolve_fea_organization_code("Administração"), "usp.fea.ead")
        self.assertEqual(resolve_fea_organization_code("Contabilidade e Atuária"), "usp.fea.eac")
        self.assertEqual(resolve_fea_organization_code(None), "usp.fea")

    def test_sqlite_unit_of_work_reuses_connection_supports_savepoint_and_checkpoints_wal(self) -> None:
        from academic_core.db import (
            checkpoint_wal,
            get_sqlite_metrics,
            reset_sqlite_metrics,
            sqlite_unit_of_work,
        )

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "uow.sqlite"
            ensure_schema(db_path)
            reset_sqlite_metrics()
            resolver = PersonResolver()

            with sqlite_unit_of_work(db_path) as conn:
                p1 = resolver.resolve_person(conn, raw_name="Ana Costa", source_system="fea_portal").person_id
                with sqlite_unit_of_work(db_path) as nested_conn:
                    self.assertIs(nested_conn, conn)
                    p2 = resolver.resolve_person(nested_conn, raw_name="Bruno Lima", source_system="fea_portal").person_id

                with self.assertRaises(RuntimeError), sqlite_unit_of_work(conn, use_savepoint=True) as sp_conn:
                    resolver.resolve_person(sp_conn, raw_name="Temp Person", source_system="fea_portal")
                    raise RuntimeError("abort savepoint")

            metrics = get_sqlite_metrics()
            self.assertEqual(metrics.connections_opened, 1)
            self.assertEqual(metrics.transactions_committed, 1)

            with open_sqlite(db_path) as conn:
                names = {r[0] for r in conn.execute("SELECT full_name FROM persons").fetchall()}
            self.assertIn("Ana Costa", names)
            self.assertIn("Bruno Lima", names)
            self.assertNotIn("Temp Person", names)
            self.assertNotEqual(p1, p2)

            checkpoint_wal(db_path)
            wal_path = Path(f"{db_path}-wal")
            self.assertTrue(not wal_path.exists() or wal_path.stat().st_size == 0)

    def test_collection_tracker_record_tasks_batch_uses_existing_uow(self) -> None:
        from academic_core.collection_tracking import TaskOutcome
        from academic_core.db import get_sqlite_metrics, reset_sqlite_metrics, sqlite_unit_of_work

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tracker_batch.sqlite"
            ensure_schema(db_path)
            tracker = CollectionRunTracker(db_path, "publications")
            reset_sqlite_metrics()

            with sqlite_unit_of_work(db_path) as conn:
                n = tracker.record_tasks_batch(
                    [
                        TaskOutcome(
                            source_system_code="openalex",
                            task_type_code="work_fulltext",
                            status="not_collected",
                            target_key="w1",
                            reason_code="http_429",
                            label="Paper 1",
                        ),
                        TaskOutcome(
                            source_system_code="crossref",
                            task_type_code="work_fulltext",
                            status="no_data",
                            target_key="w2",
                            label="Paper 2",
                        ),
                    ],
                    conn=conn,
                )
            self.assertEqual(n, 2)
            metrics = get_sqlite_metrics()
            self.assertEqual(metrics.connections_opened, 1)
            self.assertEqual(metrics.transactions_committed, 1)
            warnings = tracker.build_end_of_run_warnings()
            self.assertEqual(warnings["total_not_collected"], 1)

    def test_person_resolver_session_cache_matches_uncached_and_isolates_rollback(self) -> None:
        from academic_core.db import sqlite_unit_of_work

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "er_cache.sqlite"
            ensure_schema(db_path)
            now = "2026-01-01T00:00:00Z"
            resolver = PersonResolver(fuzzy_threshold=0.85, runner_up_margin=0.10, year_window=10)

            with sqlite_unit_of_work(db_path) as conn:
                p_eae = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="fea_portal",
                    orcid="0000-0001-2345-6789",
                    department_code="usp.fea.eae",
                    now_iso=now,
                ).person_id
                p_ead = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="fea_portal",
                    department_code="usp.fea.ead",
                    now_iso=now,
                ).person_id

            with sqlite_unit_of_work(db_path) as conn, resolver.session(conn) as er_cache:
                self.assertIsInstance(er_cache, PersonResolutionCache)
                out1 = resolver.resolve_person(
                    conn,
                    raw_name="C. Silva",
                    source_system="orcid",
                    orcid="0000-0001-2345-6789",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertEqual((out1.person_id, out1.match_method), (p_eae, "exact_external_id"))

                out2 = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="fea_portal",
                    department_code="usp.fea.ead",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertEqual((out2.person_id, out2.match_method), (p_ead, "exact_name_context"))

                # Authoritative creation writes through to session cache
                out_new = resolver.resolve_person(
                    conn,
                    raw_name="Maria Fernanda Souza",
                    source_system="fea_portal",
                    openalex_id="A77777",
                    department_code="usp.fea.eae",
                    allow_create=True,
                    now_iso=now,
                )
                self.assertTrue(out_new.created_new)
                out_repeat = resolver.resolve_person(
                    conn,
                    raw_name="M. F. Souza",
                    source_system="openalex",
                    openalex_id="A77777",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertEqual(out_repeat.person_id, out_new.person_id)

                # Ambiguous homonym without department stays unresolved
                out_ambig = resolver.resolve_person(
                    conn,
                    raw_name="Carlos Silva",
                    source_system="capes",
                    allow_create=False,
                    now_iso=now,
                )
                self.assertIsNone(out_ambig.person_id)

            # Exception inside session detaches cache and rolls back transaction cleanly
            with self.assertRaises(RuntimeError), sqlite_unit_of_work(db_path) as conn, resolver.session(conn):
                resolver.resolve_person(
                    conn,
                    raw_name="Rolled Back Author",
                    source_system="fea_portal",
                    allow_create=True,
                    now_iso=now,
                )
                raise RuntimeError("rollback test")

            with sqlite_unit_of_work(db_path) as conn:
                self.assertIsNone(
                    conn.execute("SELECT person_id FROM person_aliases WHERE normalized_name = 'rolled back author'").fetchone()
                )

    def test_quota_guard_atomic_slot_reservation_and_per_service_isolation(self) -> None:
        guard = ServiceQuotaGuard(
            default_delay_seconds=0.05,
            safety_reserve_remaining=5,
            max_requests_per_source=10,
        )
        # Seed known remaining quota = 8 so at most 3 concurrent acquires fit before safety_reserve=5
        guard.observe_response("svc_a", "https://example.org/a", 200, {"X-RateLimit-Remaining": "8"})

        barrier = threading.Barrier(8)
        acquired = 0
        tripped = 0
        lock = threading.Lock()

        def _worker() -> None:
            nonlocal acquired, tripped
            barrier.wait(timeout=5.0)
            try:
                guard.acquire("svc_a", "https://example.org/a")
                with lock:
                    acquired += 1
            except QuotaExhaustedError:
                with lock:
                    tripped += 1

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: _worker(), range(8)))

        self.assertEqual(acquired, 3)
        self.assertEqual(tripped, 5)
        self.assertEqual(guard.is_exhausted("svc_a"), "rate_limit_preventive")
        # Independent service is neither blocked nor exhausted by svc_a
        self.assertIsNone(guard.is_exhausted("svc_b"))
        t0 = time.monotonic()
        guard.acquire("svc_b", "https://example.org/b")
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.04)

    def test_http_cache_persistent_conn_compression_compact_and_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "http_cache.sqlite"
            cache = HttpCache(cache_path, ttl_hours=24)
            small_body = "small payload"
            large_body = ("Faculty research summary entry; " * 200).strip()
            cache.set("GET", "https://example.org/small", 200, small_body, content_type="text/plain")
            cache.set("GET", "https://example.org/large", 200, large_body, content_type="application/json")

            # Thread-safe concurrent reads on persistent connection
            def _read_large(_: int) -> str:
                entry = cache.get("GET", "https://example.org/large")
                return str(entry["body"]) if entry else ""

            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(_read_large, range(6)))
            self.assertTrue(all(r == large_body for r in results))
            self.assertEqual((cache.get("GET", "https://example.org/small") or {}).get("body"), small_body)

            # Verify large row stored compressed while small row stays inline
            with sqlite3.connect(cache_path) as raw_conn:
                raw_conn.row_factory = sqlite3.Row
                large_row = raw_conn.execute(
                    "SELECT compression, body, length(body_blob) AS blob_len FROM http_cache WHERE url = ?",
                    ("https://example.org/large",),
                ).fetchone()
                self.assertEqual(large_row["compression"], "zlib")
                self.assertEqual(large_row["body"], "")
                self.assertGreater(int(large_row["blob_len"] or 0), 0)
                self.assertLess(int(large_row["blob_len"]), len(large_body.encode("utf-8")) // 2)

                # Simulate pre-refactor legacy uncompressed large row then compact()
                legacy_body = ("Legacy uncompressed cache body; " * 300).strip()
                raw_conn.execute(
                    """
                    INSERT INTO http_cache (
                        cache_key, method, url, final_url, params_json,
                        status_code, content_type, body, fetched_at, fetched_iso, compression, body_blob
                    ) VALUES (?, 'GET', ?, ?, '{}', 200, 'text/plain', ?, ?, '2026-01-01T00:00:00Z', NULL, NULL)
                    """,
                    (
                        HttpCache.make_key("GET", "https://example.org/legacy"),
                        "https://example.org/legacy",
                        "https://example.org/legacy",
                        legacy_body,
                        time.time(),
                    ),
                )
                raw_conn.commit()

            before_stats = cache.stats()
            compacted = cache.compact()
            after_stats = cache.stats()
            self.assertGreaterEqual(compacted, 1)
            self.assertEqual(before_stats, after_stats)
            self.assertEqual((cache.get("GET", "https://example.org/legacy") or {}).get("body"), legacy_body)

            cache.close()
            wal_path = Path(f"{cache_path}-wal")
            if wal_path.exists():
                self.assertEqual(wal_path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
