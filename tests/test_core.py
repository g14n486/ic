"""Tests for academic_core primitives: text, config, SQLite schema, and HTTP cache/breaker."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from academic_core.audit import run_database_audit
from academic_core.config import load_base_config, load_faculty_overrides
from academic_core.db import ALL_TABLES, count_tables, ensure_schema, open_sqlite
from academic_core.http import CachedHttpClient, HostCircuitBreaker, HttpCache
from academic_core.scoring import (
    clamp_score,
    compute_faculty_consistency_score,
    compute_mentorship_consistency_score,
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
    extract_years,
    generate_search_name_variants,
    merge_nested_dicts,
    merge_semicolon_names,
    names_match_compatible,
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


class TestDatabaseSchema(unittest.TestCase):
    def test_ensure_schema_creates_only_active_tables_without_triggers_or_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite"
            ensure_schema(db_path)

            with open_sqlite(db_path) as conn:
                tables = {
                    row["name"]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                triggers = conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
                views = conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
                faculty_cols = {row["name"] for row in conn.execute("PRAGMA table_info(faculty)").fetchall()}
                hist_cols = {row["name"] for row in conn.execute("PRAGMA table_info(historical_records)").fetchall()}
                disc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(disciplines)").fetchall()}
                pub_cols = {row["name"] for row in conn.execute("PRAGMA table_info(publications)").fetchall()}
                ml_cols = {row["name"] for row in conn.execute("PRAGMA table_info(mentorship_links)").fetchall()}

            self.assertEqual(
                tables,
                {"faculty", "historical_records", "disciplines", "publications", "mentorship_links"},
            )
            self.assertEqual(set(ALL_TABLES), tables)
            self.assertEqual(triggers, [])
            self.assertEqual(views, [])
            self.assertTrue({"awards_count", "website_url", "display_name_alternatives", "primary_topic", "primary_field", "primary_domain", "topics_summary", "consistency_score", "match_notes"}.issubset(faculty_cols))
            self.assertTrue({"date", "faculty_normalized_name", "works_count", "oa_works_count", "cited_by_count"}.issubset(hist_cols))
            self.assertIn("level", disc_cols)
            self.assertTrue(
                {
                    "fea_authors_normalized",
                    "volume",
                    "issue",
                    "first_page",
                    "last_page",
                    "metadata_sources",
                    "consistency_score",
                    "quality_flags",
                    "discovery_source",
                    "is_faculty_work",
                    "keywords",
                }.issubset(pub_cols)
            )
            self.assertTrue(
                {
                    "publication_id",
                    "mentor_faculty_id",
                    "mentor_name",
                    "mentor_role",
                    "student_name",
                    "student_normalized_name",
                    "student_faculty_id",
                    "student_openalex_id",
                    "student_department",
                    "student_program",
                    "degree_level",
                    "defense_year",
                    "relation_type",
                    "is_mentor_coauthored",
                    "consistency_score",
                }.issubset(ml_cols)
            )
            self.assertNotIn("start_date", hist_cols)
            self.assertNotIn("end_date", hist_cols)
            self.assertFalse({"openalex_works_api_url", "openalex_search_fallback_url", "openalex_url", "lattes_id", "links_json", "topics", "match_confidence"} & faculty_cols)
            self.assertFalse({"page_count", "word_count", "char_count", "biblio_json", "metadata_sources_json", "match_confidence", "corpus_role", "mentor_faculty_id", "student_name"} & pub_cols)
            self.assertEqual(count_tables(db_path)["publications"], 0)

    def test_ensure_schema_drops_legacy_tables_triggers_and_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite"
            ensure_schema(db_path)
            with open_sqlite(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE download_attempts (id INTEGER PRIMARY KEY);
                    CREATE TABLE faculty_disciplines (faculty_id INTEGER, discipline_id INTEGER);
                    CREATE TABLE portal_transparencia_servidores (id INTEGER PRIMARY KEY);
                    CREATE TABLE portal_transparencia_catalog (catalog_type TEXT, value TEXT, label TEXT);
                    CREATE TRIGGER trg_publications_classify_insert AFTER INSERT ON publications BEGIN SELECT 1; END;
                    CREATE TRIGGER trg_publications_classify_update AFTER UPDATE ON publications BEGIN SELECT 1; END;
                    CREATE VIEW v_publications_search AS SELECT id FROM publications;
                    """
                )

            ensure_schema(db_path)

            with open_sqlite(db_path) as conn:
                objects = {
                    (row["type"], row["name"])
                    for row in conn.execute(
                        "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'trigger', 'view')"
                    ).fetchall()
                }

            self.assertNotIn(("table", "download_attempts"), objects)
            self.assertNotIn(("table", "faculty_disciplines"), objects)
            self.assertNotIn(("table", "portal_transparencia_servidores"), objects)
            self.assertNotIn(("table", "portal_transparencia_catalog"), objects)
            self.assertNotIn(("trigger", "trg_publications_classify_insert"), objects)
            self.assertNotIn(("trigger", "trg_publications_classify_update"), objects)
            self.assertNotIn(("view", "v_publications_search"), objects)

    def test_ensure_schema_consolidates_json_columns_into_flat_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_json.sqlite"
            with open_sqlite(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE faculty (
                        id INTEGER PRIMARY KEY,
                        normalized_name TEXT NOT NULL UNIQUE,
                        full_name TEXT NOT NULL,
                        departamento TEXT,
                        links_json TEXT,
                        display_name_alternatives TEXT,
                        topics TEXT,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO faculty (id, normalized_name, full_name, departamento, links_json, display_name_alternatives, topics, updated_at)
                    VALUES (
                        1,
                        'ana costa',
                        'Ana Costa',
                        'Economia',
                        '[{"type":"profile_external","url":"https://anacosta.org"},{"type":"orcid","url":"https://orcid.org/0000-0001"}]',
                        '["A. Costa","Ana M. Costa"]',
                        '[{"display_name":"Econometrics","count":9,"field":{"display_name":"Economics"},"domain":{"display_name":"Social Sciences"}}]',
                        '2026-01-01T00:00:00Z'
                    );
                    CREATE TABLE publications (
                        id INTEGER PRIMARY KEY,
                        dedup_key TEXT NOT NULL UNIQUE,
                        faculty_id INTEGER,
                        fea_authors TEXT,
                        doi TEXT,
                        title TEXT NOT NULL,
                        publication_date TEXT,
                        work_type TEXT,
                        venue TEXT,
                        download_status TEXT DEFAULT 'pending',
                        download_method TEXT,
                        download_source TEXT,
                        biblio_json TEXT,
                        metadata_sources_json TEXT,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO publications (id, dedup_key, faculty_id, title, biblio_json, metadata_sources_json, updated_at)
                    VALUES (
                        1, 'k1', 1, 'Paper A',
                        '{"volume":"12","issue":"3","first_page":"10","last_page":"25"}',
                        '{"abstract":"openalex","sources_hit":["openalex","unpaywall"]}',
                        '2026-01-01T00:00:00Z'
                    );
                    """
                )

            ensure_schema(db_path)

            with open_sqlite(db_path) as conn:
                fac = conn.execute("SELECT * FROM faculty WHERE id = 1").fetchone()
                pub = conn.execute("SELECT * FROM publications WHERE id = 1").fetchone()
                fac_cols = {row["name"] for row in conn.execute("PRAGMA table_info(faculty)").fetchall()}
                pub_cols = {row["name"] for row in conn.execute("PRAGMA table_info(publications)").fetchall()}

            self.assertEqual(fac["website_url"], "https://anacosta.org")
            self.assertEqual(fac["orcid_url"], "https://orcid.org/0000-0001")
            self.assertEqual(fac["display_name_alternatives"], "A. Costa; Ana M. Costa")
            self.assertEqual(fac["primary_topic"], "Econometrics")
            self.assertEqual(fac["primary_field"], "Economics")
            self.assertEqual(fac["primary_domain"], "Social Sciences")
            self.assertEqual(fac["topics_summary"], "Econometrics (9)")
            self.assertNotIn("links_json", fac_cols)
            self.assertNotIn("topics", fac_cols)

            self.assertEqual((pub["volume"], pub["issue"], pub["first_page"], pub["last_page"]), ("12", "3", "10", "25"))
            self.assertEqual(pub["metadata_sources"], "abstract=openalex; sources_hit=openalex,unpaywall")
            self.assertNotIn("biblio_json", pub_cols)
            self.assertNotIn("metadata_sources_json", pub_cols)

    def test_ensure_schema_migrates_legacy_historical_records_to_long_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_hist.sqlite"
            with open_sqlite(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE faculty (
                        id INTEGER PRIMARY KEY,
                        normalized_name TEXT NOT NULL UNIQUE,
                        full_name TEXT NOT NULL,
                        departamento TEXT,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO faculty (id, normalized_name, full_name, updated_at)
                    VALUES (1, 'ana costa', 'Ana Costa', '2026-01-01T00:00:00Z');

                    CREATE TABLE historical_records (
                        id INTEGER PRIMARY KEY,
                        faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
                        faculty_name TEXT NOT NULL,
                        source_name TEXT NOT NULL,
                        source_url TEXT NOT NULL,
                        record_type TEXT NOT NULL,
                        role_or_title TEXT,
                        start_date TEXT,
                        end_date TEXT,
                        UNIQUE(faculty_id, source_name, record_type, source_url, start_date, end_date)
                    );
                    INSERT INTO historical_records (
                        faculty_id, faculty_name, source_name, source_url, record_type, role_or_title, start_date, end_date
                    ) VALUES
                        (1, 'Ana Costa', 'fea_portal:chefes_historicos', 'https://fea.usp.br/chefes', 'Chefe', 'Chefe', '1998', '2000'),
                        (1, 'Ana Costa', 'wayback', 'https://web.archive.org/1', 'Snapshot', 'Docente', '2012-05-01', '2012'),
                        (1, 'Ana Costa', 'fea_portal:corpo_docente', 'https://fea.usp.br/doc', 'Docente Ativo', 'Prof', '', '');
                    """
                )

            ensure_schema(db_path)

            with open_sqlite(db_path) as conn:
                hist_cols = {row["name"] for row in conn.execute("PRAGMA table_info(historical_records)").fetchall()}
                rows = conn.execute(
                    "SELECT source_name, faculty_normalized_name, date FROM historical_records ORDER BY source_name, date"
                ).fetchall()

            self.assertNotIn("start_date", hist_cols)
            self.assertNotIn("end_date", hist_cols)
            self.assertIn("date", hist_cols)
            self.assertIn("faculty_normalized_name", hist_cols)
            self.assertEqual(
                [(r["source_name"], r["faculty_normalized_name"], r["date"]) for r in rows],
                [
                    ("fea_portal:chefes_historicos", "ana costa", "1998"),
                    ("fea_portal:chefes_historicos", "ana costa", "1999"),
                    ("fea_portal:chefes_historicos", "ana costa", "2000"),
                    ("fea_portal:corpo_docente", "ana costa", ""),
                    ("wayback", "ana costa", "2012-05-01"),
                ],
            )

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
            with open_sqlite(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO faculty (normalized_name, full_name, openalex_id, primary_topic, primary_field, updated_at)
                    VALUES ('homonym person', 'Homonym Person', 'A999', 'Soft Robotics', 'Engineering', '2026-01-01T00:00:00Z')
                    """
                )
                conn.execute(
                    """
                    INSERT INTO publications (dedup_key, faculty_id, title, updated_at)
                    VALUES ('k1', 1, 'Working Paper Without DOI', '2026-01-01T00:00:00Z')
                    """
                )
            ensure_schema(db_path)
            report = run_database_audit(db_path)
            self.assertEqual(report["integrity_check"], "ok")
            self.assertEqual(len(report["review_recommended_faculty"]), 1)
            self.assertLess(report["review_recommended_faculty"][0]["consistency_score"], 0.0)
            self.assertEqual(report["review_recommended_faculty"][0]["match_notes"], "non_economics_topics_detected")
            self.assertEqual(report["publications_without_doi"], 1)
            self.assertGreaterEqual(report["publications_by_consistency_band"].get("inconsistent_<0.0", 0), 1)

    def test_ensure_schema_migrates_legacy_match_confidence_to_consistency_score(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_conf.sqlite"
            with open_sqlite(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE faculty (
                        id INTEGER PRIMARY KEY,
                        normalized_name TEXT NOT NULL UNIQUE,
                        full_name TEXT NOT NULL,
                        departamento TEXT,
                        match_confidence TEXT,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO faculty (id, normalized_name, full_name, departamento, match_confidence, updated_at)
                    VALUES (1, 'ana costa', 'Ana Costa', 'Economia', 'deterministic_id', '2026-01-01T00:00:00Z');
                    CREATE TABLE publications (
                        id INTEGER PRIMARY KEY,
                        dedup_key TEXT NOT NULL UNIQUE,
                        faculty_id INTEGER,
                        fea_authors TEXT,
                        doi TEXT,
                        title TEXT NOT NULL,
                        publication_date TEXT,
                        work_type TEXT,
                        venue TEXT,
                        download_status TEXT DEFAULT 'pending',
                        match_confidence TEXT,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO publications (id, dedup_key, faculty_id, title, match_confidence, updated_at)
                    VALUES (1, 'k1', 1, 'Paper A', 'medium', '2026-01-01T00:00:00Z');
                    """
                )
            ensure_schema(db_path)
            with open_sqlite(db_path) as conn:
                fac = conn.execute("SELECT consistency_score FROM faculty WHERE id = 1").fetchone()
                pub = conn.execute("SELECT consistency_score, is_faculty_work FROM publications WHERE id = 1").fetchone()
                fac_cols = {row["name"] for row in conn.execute("PRAGMA table_info(faculty)").fetchall()}
                pub_cols = {row["name"] for row in conn.execute("PRAGMA table_info(publications)").fetchall()}
            self.assertAlmostEqual(fac["consistency_score"], 0.95)
            self.assertAlmostEqual(pub["consistency_score"], 0.45)
            self.assertEqual(pub["is_faculty_work"], 1)
            self.assertNotIn("match_confidence", fac_cols)
            self.assertNotIn("match_confidence", pub_cols)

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
            self.assertIsNotNone(hit)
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
            client.session.request = MagicMock(side_effect=AssertionError("should not call network"))
            resp = client.get("https://cached.example/page")
            self.assertIsNotNone(resp)
            self.assertTrue(resp.from_cache)
            self.assertEqual(resp.text, "<html>ok</html>")
            client.close()


if __name__ == "__main__":
    unittest.main()
