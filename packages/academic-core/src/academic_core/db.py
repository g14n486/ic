"""Unified SQLite connection management, schema initialization, and migrations."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .scoring import (
    compute_faculty_consistency_score,
    compute_publication_consistency_score,
    legacy_confidence_to_score,
)
from .text import (
    classify_publication_category,
    clean_text,
    expand_date_range,
    has_relevant_academic_domain,
    normalize_name,
    normalize_semicolon_names,
    parse_semicolon_or_json_list,
    summarize_openalex_topics,
)

ALL_TABLES: tuple[str, ...] = (
    "faculty",
    "historical_records",
    "disciplines",
    "publications",
    "mentorship_links",
)

_CORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS faculty (
    id INTEGER PRIMARY KEY,
    normalized_name TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    unidade TEXT,
    departamento TEXT,
    titulacao TEXT,
    categoria_principal TEXT,
    email TEXT,
    telefone TEXT,
    bio TEXT,
    foto_url TEXT,
    profile_url TEXT,
    website_url TEXT,
    lattes_url TEXT,
    orcid_url TEXT,
    openalex_id TEXT,
    google_scholar_url TEXT,
    repec_url TEXT,
    works_count_openalex INTEGER,
    cited_by_count_openalex INTEGER,
    awards_count INTEGER,
    display_name_alternatives TEXT,
    primary_topic TEXT,
    primary_field TEXT,
    primary_domain TEXT,
    topics_summary TEXT,
    consistency_score REAL,
    match_notes TEXT,
    first_seen_year INTEGER,
    last_seen_year INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS historical_records (
    id INTEGER PRIMARY KEY,
    faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
    faculty_name TEXT NOT NULL,
    faculty_normalized_name TEXT,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    record_type TEXT NOT NULL,
    role_or_title TEXT,
    date TEXT NOT NULL DEFAULT '',
    works_count INTEGER,
    oa_works_count INTEGER,
    cited_by_count INTEGER,
    UNIQUE(faculty_id, source_name, record_type, source_url, date)
);

CREATE TABLE IF NOT EXISTS disciplines (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT 'graduacao',
    name TEXT,
    name_en TEXT,
    credits_lecture INTEGER,
    credits_work INTEGER,
    total_hours INTEGER,
    discipline_type TEXT,
    activated_date TEXT,
    deactivated_date TEXT,
    objectives TEXT,
    summary_program TEXT,
    program TEXT,
    evaluation TEXT,
    bibliography TEXT,
    source_url TEXT NOT NULL,
    UNIQUE(code, version)
);

CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY,
    dedup_key TEXT NOT NULL UNIQUE,
    faculty_id INTEGER REFERENCES faculty(id) ON DELETE SET NULL,
    fea_authors TEXT,
    fea_authors_normalized TEXT,
    authors TEXT,
    openalex_work_id TEXT,
    doi TEXT,
    title TEXT NOT NULL,
    title_extracted TEXT,
    publication_date TEXT,
    work_type TEXT,
    publication_category TEXT,
    venue TEXT,
    language TEXT NOT NULL DEFAULT 'pt',
    cited_by_count INTEGER,
    is_oa INTEGER,
    oa_status TEXT,
    abstract TEXT,
    abstract_source TEXT,
    volume TEXT,
    issue TEXT,
    first_page TEXT,
    last_page TEXT,
    metadata_sources TEXT,
    source_url TEXT,
    final_url TEXT,
    download_status TEXT NOT NULL DEFAULT 'pending',
    download_method TEXT,
    download_source TEXT,
    detected_format TEXT,
    http_status INTEGER,
    content_type TEXT,
    error_message TEXT,
    raw_file_path TEXT,
    sha256 TEXT,
    file_size_bytes INTEGER DEFAULT 0,
    consistency_score REAL,
    quality_flags TEXT,
    discovery_source TEXT,
    is_faculty_work INTEGER NOT NULL DEFAULT 0,
    keywords TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mentorship_links (
    id INTEGER PRIMARY KEY,
    publication_id INTEGER NOT NULL REFERENCES publications(id) ON DELETE CASCADE,
    mentor_faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
    mentor_name TEXT NOT NULL,
    mentor_role TEXT NOT NULL DEFAULT 'orientador',
    student_name TEXT NOT NULL,
    student_normalized_name TEXT NOT NULL,
    student_faculty_id INTEGER REFERENCES faculty(id) ON DELETE SET NULL,
    student_openalex_id TEXT,
    student_department TEXT,
    student_program TEXT,
    degree_level TEXT NOT NULL DEFAULT '',
    defense_year INTEGER,
    relation_type TEXT NOT NULL DEFAULT 'student_thesis',
    is_mentor_coauthored INTEGER NOT NULL DEFAULT 0,
    consistency_score REAL,
    discovery_source TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(publication_id, mentor_faculty_id, student_normalized_name, degree_level, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_faculty_dept ON faculty(departamento);
CREATE INDEX IF NOT EXISTS idx_hist_faculty ON historical_records(faculty_id);
CREATE INDEX IF NOT EXISTS idx_disc_code ON disciplines(code);
CREATE INDEX IF NOT EXISTS idx_pub_date ON publications(publication_date);
CREATE INDEX IF NOT EXISTS idx_pub_doi ON publications(doi);
CREATE INDEX IF NOT EXISTS idx_pub_status ON publications(download_status);
CREATE INDEX IF NOT EXISTS idx_pub_fac ON publications(faculty_id);
CREATE INDEX IF NOT EXISTS idx_pub_work_type ON publications(work_type);
CREATE INDEX IF NOT EXISTS idx_ml_pub ON mentorship_links(publication_id);
CREATE INDEX IF NOT EXISTS idx_ml_mentor ON mentorship_links(mentor_faculty_id);
CREATE INDEX IF NOT EXISTS idx_ml_student_norm ON mentorship_links(student_normalized_name);
CREATE INDEX IF NOT EXISTS idx_ml_student_fac ON mentorship_links(student_faculty_id);
CREATE INDEX IF NOT EXISTS idx_ml_degree ON mentorship_links(degree_level);
CREATE INDEX IF NOT EXISTS idx_ml_dept ON mentorship_links(student_department);
CREATE INDEX IF NOT EXISTS idx_ml_rel_type ON mentorship_links(relation_type);
"""

_LEGACY_CLEANUP_SQL = """
DROP INDEX IF EXISTS idx_faculty_match_conf;
DROP INDEX IF EXISTS idx_pub_match_conf;
DROP INDEX IF EXISTS idx_pub_corpus_role;
DROP INDEX IF EXISTS idx_pub_mentor;
DROP INDEX IF EXISTS idx_pub_degree;
DROP INDEX IF EXISTS idx_pub_student_dept;
DROP TRIGGER IF EXISTS trg_publications_classify_insert;
DROP TRIGGER IF EXISTS trg_publications_classify_update;
DROP VIEW IF EXISTS v_publications_search;
DROP TABLE IF EXISTS download_attempts;
DROP TABLE IF EXISTS faculty_disciplines;
DROP TABLE IF EXISTS portal_transparencia_servidores;
DROP TABLE IF EXISTS portal_transparencia_catalog;
"""

_FACULTY_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("website_url", "TEXT"),
    ("orcid_url", "TEXT"),
    ("openalex_id", "TEXT"),
    ("awards_count", "INTEGER"),
    ("display_name_alternatives", "TEXT"),
    ("primary_topic", "TEXT"),
    ("primary_field", "TEXT"),
    ("primary_domain", "TEXT"),
    ("topics_summary", "TEXT"),
    ("consistency_score", "REAL"),
    ("match_notes", "TEXT"),
)

_HISTORICAL_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("faculty_normalized_name", "TEXT"),
    ("works_count", "INTEGER"),
    ("oa_works_count", "INTEGER"),
    ("cited_by_count", "INTEGER"),
)

_DISCIPLINE_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("level", "TEXT DEFAULT 'graduacao'"),
    ("name_en", "TEXT"),
    ("credits_lecture", "INTEGER"),
    ("credits_work", "INTEGER"),
    ("total_hours", "INTEGER"),
    ("discipline_type", "TEXT"),
    ("objectives", "TEXT"),
    ("summary_program", "TEXT"),
    ("program", "TEXT"),
    ("evaluation", "TEXT"),
    ("bibliography", "TEXT"),
)

_PUBLICATION_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("fea_authors_normalized", "TEXT"),
    ("publication_category", "TEXT"),
    ("volume", "TEXT"),
    ("issue", "TEXT"),
    ("first_page", "TEXT"),
    ("last_page", "TEXT"),
    ("download_method", "TEXT"),
    ("abstract_source", "TEXT"),
    ("download_source", "TEXT"),
    ("metadata_sources", "TEXT"),
    ("consistency_score", "REAL"),
    ("quality_flags", "TEXT"),
    ("discovery_source", "TEXT"),
    ("is_faculty_work", "INTEGER DEFAULT 0"),
    ("keywords", "TEXT"),
)


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def open_sqlite(db_path: Path, *, timeout: float = 15.0) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with foreign keys + busy timeout, committing and closing cleanly."""
    conn = sqlite3.connect(db_path, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _ensure_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: Sequence[tuple[str, str]],
) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col_name, col_type in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")


def _drop_columns(conn: sqlite3.Connection, table: str, columns: Sequence[str]) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col_name in columns:
        if col_name in existing:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {col_name}")


def _migrate_historical_records_to_long(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(historical_records)").fetchall()}
    if "start_date" in cols:
        legacy_rows = conn.execute(
            """
            SELECT faculty_id, faculty_name, source_name, source_url,
                   record_type, role_or_title, start_date, end_date
            FROM historical_records
            """
        ).fetchall()
        conn.executescript(
            """
            DROP TABLE historical_records;
            CREATE TABLE historical_records (
                id INTEGER PRIMARY KEY,
                faculty_id INTEGER NOT NULL REFERENCES faculty(id) ON DELETE CASCADE,
                faculty_name TEXT NOT NULL,
                faculty_normalized_name TEXT,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                record_type TEXT NOT NULL,
                role_or_title TEXT,
                date TEXT NOT NULL DEFAULT '',
                works_count INTEGER,
                oa_works_count INTEGER,
                cited_by_count INTEGER,
                UNIQUE(faculty_id, source_name, record_type, source_url, date)
            );
            CREATE INDEX IF NOT EXISTS idx_hist_faculty ON historical_records(faculty_id);
            """
        )
        current_year = date.today().year
        expanded_rows: list[tuple[Any, ...]] = []
        for row in legacy_rows:
            start_val = (row["start_date"] or "").strip()
            end_val = (row["end_date"] or "").strip()
            if (
                row["source_name"] == "jupiterweb"
                and start_val
                and not end_val
                and len(start_val) >= 4
                and start_val[:4].isdigit()
                and int(start_val[:4]) <= current_year
            ):
                end_val = str(current_year)
            for dt in expand_date_range(start_val, end_val):
                expanded_rows.append(
                    (
                        row["faculty_id"],
                        row["faculty_name"],
                        row["source_name"],
                        row["source_url"],
                        row["record_type"],
                        row["role_or_title"],
                        dt,
                    )
                )
        if expanded_rows:
            conn.executemany(
                """
                INSERT OR IGNORE INTO historical_records (
                    faculty_id, faculty_name, source_name, source_url,
                    record_type, role_or_title, date
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                expanded_rows,
            )
    else:
        _ensure_columns(conn, "historical_records", _HISTORICAL_EXTRA_COLUMNS)

    conn.execute("CREATE INDEX IF NOT EXISTS idx_hist_date ON historical_records(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_hist_faculty_norm ON historical_records(faculty_normalized_name)")


def _backfill_standardized_faculty_names(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE historical_records
        SET faculty_name = COALESCE((SELECT full_name FROM faculty f WHERE f.id = historical_records.faculty_id), faculty_name),
            faculty_normalized_name = (SELECT normalized_name FROM faculty f WHERE f.id = historical_records.faculty_id)
        WHERE faculty_normalized_name IS NULL
           OR faculty_name != COALESCE((SELECT full_name FROM faculty f WHERE f.id = historical_records.faculty_id), faculty_name)
           OR faculty_normalized_name != COALESCE((SELECT normalized_name FROM faculty f WHERE f.id = historical_records.faculty_id), '')
        """
    )
    conn.execute(
        """
        DELETE FROM historical_records
        WHERE source_name = 'openalex'
          AND record_type = 'Produção Científica (OpenAlex)'
          AND works_count IS NULL
          AND faculty_id IN (
              SELECT DISTINCT faculty_id
              FROM historical_records
              WHERE source_name = 'openalex'
                AND record_type = 'Produção Científica Anual (OpenAlex)'
          )
        """
    )
    conn.execute(
        """
        DELETE FROM historical_records
        WHERE source_name IN ('fea_portal:pessoas_geral', 'fea_portal:fea_seniors')
        """
    )
    conn.execute(
        """
        UPDATE publications
        SET fea_authors = (SELECT full_name FROM faculty f WHERE f.id = publications.faculty_id)
        WHERE faculty_id IS NOT NULL
          AND (fea_authors IS NULL OR TRIM(fea_authors) = '')
        """
    )
    rows = conn.execute(
        """
        SELECT id, fea_authors
        FROM publications
        WHERE fea_authors IS NOT NULL
          AND TRIM(fea_authors) != ''
          AND (fea_authors_normalized IS NULL OR TRIM(fea_authors_normalized) = '')
        """
    ).fetchall()
    if rows:
        conn.executemany(
            "UPDATE publications SET fea_authors_normalized = ? WHERE id = ?",
            [(normalize_semicolon_names(row["fea_authors"]), row["id"]) for row in rows],
        )


def _backfill_publication_categories(conn: sqlite3.Connection) -> None:
    missing = conn.execute(
        """
        SELECT id, work_type, venue, title
        FROM publications
        WHERE publication_category IS NULL OR TRIM(publication_category) = ''
        """
    ).fetchall()
    if not missing:
        return
    conn.executemany(
        "UPDATE publications SET publication_category = ? WHERE id = ?",
        [
            (classify_publication_category(row["work_type"], row["venue"], row["title"]), row["id"])
            for row in missing
        ],
    )


_LEGACY_LINK_TYPE_TO_COLUMN: dict[str, str] = {
    "fea_profile": "profile_url",
    "photo": "foto_url",
    "lattes": "lattes_url",
    "orcid": "orcid_url",
    "google_scholar": "google_scholar_url",
    "repec": "repec_url",
    "profile_external": "website_url",
    "external": "website_url",
}


def _migrate_json_columns_to_flat(conn: sqlite3.Connection) -> None:
    fac_cols = {row[1] for row in conn.execute("PRAGMA table_info(faculty)").fetchall()}
    if "links_json" in fac_cols:
        rows = conn.execute(
            "SELECT id, links_json FROM faculty WHERE links_json IS NOT NULL AND TRIM(links_json) != ''"
        ).fetchall()
        for row in rows:
            try:
                items = json.loads(row["links_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(items, list):
                continue
            extracted: dict[str, str] = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                col = _LEGACY_LINK_TYPE_TO_COLUMN.get(str(item.get("type") or ""))
                url = clean_text(item.get("url"))
                if col and col in fac_cols and url and col not in extracted:
                    extracted[col] = url
            if extracted:
                assignments = ", ".join(f"{col} = COALESCE(NULLIF({col}, ''), ?)" for col in extracted)
                conn.execute(f"UPDATE faculty SET {assignments} WHERE id = ?", (*extracted.values(), row["id"]))

    if "topics" in fac_cols:
        topic_rows = conn.execute(
            "SELECT id, topics FROM faculty WHERE topics IS NOT NULL AND TRIM(topics) != ''"
        ).fetchall()
        topic_updates: list[tuple[str | None, str | None, str | None, str | None, int]] = []
        for row in topic_rows:
            pt, pf, pd, summary = summarize_openalex_topics(row["topics"])
            if any((pt, pf, pd, summary)):
                topic_updates.append((pt, pf, pd, summary, row["id"]))
        if topic_updates:
            conn.executemany(
                """
                UPDATE faculty SET
                    primary_topic = COALESCE(NULLIF(primary_topic, ''), ?),
                    primary_field = COALESCE(NULLIF(primary_field, ''), ?),
                    primary_domain = COALESCE(NULLIF(primary_domain, ''), ?),
                    topics_summary = COALESCE(NULLIF(topics_summary, ''), ?)
                WHERE id = ?
                """,
                topic_updates,
            )

    if "display_name_alternatives" in fac_cols:
        alt_rows = conn.execute(
            "SELECT id, display_name_alternatives FROM faculty WHERE display_name_alternatives LIKE '[%'"
        ).fetchall()
        if alt_rows:
            conn.executemany(
                "UPDATE faculty SET display_name_alternatives = ? WHERE id = ?",
                [
                    ("; ".join(items) if (items := parse_semicolon_or_json_list(r["display_name_alternatives"])) else None, r["id"])
                    for r in alt_rows
                ],
            )

    pub_cols = {row[1] for row in conn.execute("PRAGMA table_info(publications)").fetchall()}
    if "biblio_json" in pub_cols:
        bib_rows = conn.execute(
            "SELECT id, biblio_json FROM publications WHERE biblio_json IS NOT NULL AND TRIM(biblio_json) != ''"
        ).fetchall()
        bib_updates: list[tuple[str | None, str | None, str | None, str | None, int]] = []
        for row in bib_rows:
            try:
                bib = json.loads(row["biblio_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(bib, dict):
                continue
            vol = clean_text(bib.get("volume")) or None
            iss = clean_text(bib.get("issue")) or None
            fp = clean_text(bib.get("first_page")) or None
            lp = clean_text(bib.get("last_page")) or None
            if any((vol, iss, fp, lp)):
                bib_updates.append((vol, iss, fp, lp, row["id"]))
        if bib_updates:
            conn.executemany(
                """
                UPDATE publications SET
                    volume = COALESCE(NULLIF(volume, ''), ?),
                    issue = COALESCE(NULLIF(issue, ''), ?),
                    first_page = COALESCE(NULLIF(first_page, ''), ?),
                    last_page = COALESCE(NULLIF(last_page, ''), ?)
                WHERE id = ?
                """,
                bib_updates,
            )

    if "metadata_sources_json" in pub_cols:
        src_rows = conn.execute(
            "SELECT id, metadata_sources_json FROM publications WHERE metadata_sources_json IS NOT NULL AND TRIM(metadata_sources_json) != ''"
        ).fetchall()
        src_updates: list[tuple[str, int]] = []
        for row in src_rows:
            try:
                prov = json.loads(row["metadata_sources_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(prov, dict) or not prov:
                continue
            parts = [
                f"{k}={','.join(str(x) for x in v) if isinstance(v, list) else v}"
                for k, v in sorted(prov.items())
                if v
            ]
            if parts:
                src_updates.append(("; ".join(parts), row["id"]))
        if src_updates:
            conn.executemany(
                "UPDATE publications SET metadata_sources = COALESCE(NULLIF(metadata_sources, ''), ?) WHERE id = ?",
                src_updates,
            )


def _migrate_and_backfill_consistency_scores(conn: sqlite3.Connection) -> None:
    fac_cols = {row[1] for row in conn.execute("PRAGMA table_info(faculty)").fetchall()}
    if "match_confidence" in fac_cols:
        legacy_fac = conn.execute(
            "SELECT id, match_confidence FROM faculty WHERE consistency_score IS NULL AND match_confidence IS NOT NULL"
        ).fetchall()
        legacy_fac_updates: list[tuple[float, int]] = []
        for row in legacy_fac:
            converted = legacy_confidence_to_score(row["match_confidence"])
            if converted is not None:
                legacy_fac_updates.append((converted, int(row["id"])))
        if legacy_fac_updates:
            conn.executemany("UPDATE faculty SET consistency_score = ? WHERE id = ?", legacy_fac_updates)

    faculty_rows = conn.execute(
        """
        SELECT id, openalex_id, orcid_url, primary_topic, primary_field, primary_domain, topics_summary, consistency_score
        FROM faculty
        WHERE consistency_score IS NULL
        """
    ).fetchall()
    fac_updates: list[tuple[float, str | None, int]] = []
    for row in faculty_rows:
        if not row["openalex_id"]:
            fac_updates.append((0.0, None, row["id"]))
            continue
        domain_ok = has_relevant_academic_domain(
            row["primary_topic"],
            field=row["primary_field"],
            domain=row["primary_domain"],
            summary=row["topics_summary"],
        )
        if domain_ok is False:
            score = compute_faculty_consistency_score(
                identity_source="orcid" if row["orcid_url"] else "name_exact",
                domain_relevant=False,
            )
            fac_updates.append((score, "non_economics_topics_detected", row["id"]))
        elif row["orcid_url"]:
            score = compute_faculty_consistency_score(
                identity_source="orcid",
                domain_relevant=domain_ok,
            )
            fac_updates.append((score, "orcid_and_domain_verified", row["id"]))
        else:
            score = compute_faculty_consistency_score(
                identity_source="name_exact",
                domain_relevant=domain_ok,
            )
            fac_updates.append((score, "name_matched_without_orcid", row["id"]))
    if fac_updates:
        conn.executemany(
            "UPDATE faculty SET consistency_score = ?, match_notes = COALESCE(match_notes, ?) WHERE id = ?",
            fac_updates,
        )

    pub_cols = {row[1] for row in conn.execute("PRAGMA table_info(publications)").fetchall()}
    if "match_confidence" in pub_cols:
        legacy_pub = conn.execute(
            "SELECT id, match_confidence FROM publications WHERE consistency_score IS NULL AND match_confidence IS NOT NULL"
        ).fetchall()
        legacy_pub_updates: list[tuple[float, int]] = []
        for row in legacy_pub:
            converted = legacy_confidence_to_score(row["match_confidence"])
            if converted is not None:
                legacy_pub_updates.append((converted, int(row["id"])))
        if legacy_pub_updates:
            conn.executemany("UPDATE publications SET consistency_score = ? WHERE id = ?", legacy_pub_updates)

    fac_scores = {
        int(r["id"]): float(r["consistency_score"])
        for r in conn.execute("SELECT id, consistency_score FROM faculty WHERE consistency_score IS NOT NULL").fetchall()
    }
    pub_rows = conn.execute(
        "SELECT * FROM publications WHERE consistency_score IS NULL"
    ).fetchall()
    pub_updates: list[tuple[float, str | None, int]] = []
    for raw_row in pub_rows:
        row = dict(raw_row)
        flags: list[str] = [f for f in (row.get("quality_flags") or "").split(";") if f]
        doi_val = row.get("doi") or ""
        has_doi = bool(doi_val and "/" in doi_val)
        if not has_doi and "no_doi" not in flags:
            flags.append("no_doi")
        method = (row.get("download_method") or "").lower()
        source = (row.get("download_source") or "").lower()
        used_scraper = method in ("web_scraper", "web_scraper_curl_cffi", "playwright") or source == "web_scraper"
        if used_scraper and "fallback_scraper" not in flags:
            flags.append("fallback_scraper")
        fac_id = row.get("faculty_id")
        fac_score = fac_scores.get(int(fac_id)) if fac_id is not None else None
        if fac_score is not None and fac_score < 0.0 and "possible_false_positive_author" not in flags:
            flags.append("possible_false_positive_author")

        src_url = (row.get("source_url") or "").lower()
        score = compute_publication_consistency_score(
            has_doi=has_doi,
            has_institutional_handle=("usp.br" in src_url),
            faculty_consistency_score=fac_score,
            authoritative_source=not used_scraper,
            used_fallback_scraper=used_scraper,
            title_match_only=("title_match_only" in flags),
            missing_date=not bool((row.get("publication_date") or "").strip()),
        )
        pub_updates.append((score, "; ".join(flags) if flags else None, int(row["id"])))
    if pub_updates:
        conn.executemany(
            "UPDATE publications SET consistency_score = ?, quality_flags = ? WHERE id = ?",
            pub_updates,
        )


def _migrate_flat_mentorship_columns(conn: sqlite3.Connection) -> None:
    pub_cols = {row[1] for row in conn.execute("PRAGMA table_info(publications)").fetchall()}
    if "corpus_role" in pub_cols:
        conn.execute(
            """
            UPDATE publications
            SET is_faculty_work = 1
            WHERE corpus_role = 'faculty'
               OR (faculty_id IS NOT NULL AND COALESCE(corpus_role, '') != 'fea_student_thesis')
            """
        )
    else:
        conn.execute(
            """
            UPDATE publications
            SET is_faculty_work = 1
            WHERE faculty_id IS NOT NULL AND COALESCE(is_faculty_work, 0) = 0
            """
        )

    if "mentor_faculty_id" in pub_cols and "student_name" in pub_cols:
        fac_names = {
            int(r["id"]): str(r["full_name"])
            for r in conn.execute("SELECT id, full_name FROM faculty").fetchall()
        }
        rows = conn.execute(
            """
            SELECT * FROM publications
            WHERE mentor_faculty_id IS NOT NULL
              AND student_name IS NOT NULL
              AND TRIM(student_name) != ''
            """
        ).fetchall()
        for raw in rows:
            r = dict(raw)
            mentor_id = int(r["mentor_faculty_id"])
            if mentor_id not in fac_names:
                continue
            student_name = clean_text(r.get("student_name"))
            student_norm = clean_text(r.get("student_normalized_name")) or normalize_name(student_name)
            if not student_norm:
                continue
            student_fac_id = r.get("student_faculty_id")
            if student_fac_id is not None and int(student_fac_id) not in fac_names:
                student_fac_id = None
            rel_type = "student_paper" if r.get("corpus_role") == "fea_student_paper" else "student_thesis"
            conn.execute(
                """
                INSERT OR IGNORE INTO mentorship_links (
                    publication_id, mentor_faculty_id, mentor_name, mentor_role,
                    student_name, student_normalized_name, student_faculty_id,
                    student_openalex_id, student_department, student_program,
                    degree_level, defense_year, relation_type,
                    is_mentor_coauthored, consistency_score, discovery_source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(r["id"]),
                    mentor_id,
                    clean_text(r.get("mentor_name")) or fac_names[mentor_id],
                    clean_text(r.get("mentor_role")) or "orientador",
                    student_name,
                    student_norm,
                    student_fac_id,
                    clean_text(r.get("student_openalex_id")) or None,
                    clean_text(r.get("student_department")) or None,
                    clean_text(r.get("student_program")) or None,
                    clean_text(r.get("degree_level")) or "",
                    r.get("defense_year"),
                    rel_type,
                    int(r.get("is_mentor_coauthored") or 0),
                    r.get("consistency_score"),
                    clean_text(r.get("discovery_source")) or None,
                    clean_text(r.get("updated_at")) or utc_now_iso(),
                ),
            )
        # Clear faculty_id on pure student theses migrated from the old flat schema
        conn.execute(
            """
            UPDATE publications
            SET faculty_id = NULL
            WHERE COALESCE(is_faculty_work, 0) = 0
              AND faculty_id IS NOT NULL
            """
        )


def ensure_schema(db_path: Path) -> None:
    """Create or migrate the unified `fea_usp_docentes.sqlite` database schema."""
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with open_sqlite(db_path) as conn:
        conn.executescript(_CORE_SCHEMA_SQL)
        _ensure_columns(conn, "faculty", _FACULTY_EXTRA_COLUMNS)
        _migrate_historical_records_to_long(conn)
        _ensure_columns(conn, "disciplines", _DISCIPLINE_EXTRA_COLUMNS)
        conn.execute(
            "UPDATE disciplines SET level = 'graduacao' WHERE level IS NULL OR TRIM(level) = ''"
        )
        _ensure_columns(conn, "publications", _PUBLICATION_EXTRA_COLUMNS)
        _migrate_json_columns_to_flat(conn)
        conn.executescript(_LEGACY_CLEANUP_SQL)
        _migrate_and_backfill_consistency_scores(conn)
        _migrate_flat_mentorship_columns(conn)
        _drop_columns(
            conn,
            "faculty",
            (
                "openalex_works_api_url",
                "openalex_search_fallback_url",
                "openalex_url",
                "lattes_id",
                "links_json",
                "topics",
                "match_confidence",
            ),
        )
        _drop_columns(
            conn,
            "publications",
            (
                "page_count",
                "word_count",
                "char_count",
                "biblio_json",
                "metadata_sources_json",
                "match_confidence",
                "corpus_role",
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
                "is_mentor_coauthored",
            ),
        )
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_faculty_consistency ON faculty(consistency_score);
            CREATE INDEX IF NOT EXISTS idx_pub_category ON publications(publication_category);
            CREATE INDEX IF NOT EXISTS idx_pub_download_method ON publications(download_method);
            CREATE INDEX IF NOT EXISTS idx_pub_abstract_source ON publications(abstract_source);
            CREATE INDEX IF NOT EXISTS idx_pub_download_source ON publications(download_source);
            CREATE INDEX IF NOT EXISTS idx_pub_fea_authors_norm ON publications(fea_authors_normalized);
            CREATE INDEX IF NOT EXISTS idx_pub_consistency ON publications(consistency_score);
            CREATE INDEX IF NOT EXISTS idx_pub_is_faculty ON publications(is_faculty_work);
            """
        )
        _backfill_publication_categories(conn)
        _backfill_standardized_faculty_names(conn)


def count_tables(db_path: Path, tables: Sequence[str] = ALL_TABLES) -> dict[str, int]:
    with open_sqlite(db_path) as conn:
        return {name: int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in tables}
