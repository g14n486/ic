"""v53 migration of works, authorships and files."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ...provenance import (
    merge_consolidated_terms,
    normalize_openalex_work_ref,
)
from ...text import (
    clean_text,
    extract_publication_year,
    normalize_ascii,
)
from ._shared import bps_to_score, claim_unique_id, first_id_per_provider, group_rows_by


@dataclass(frozen=True)
class _WorkLookups:
    external_ids: dict[int, list[sqlite3.Row]]
    canonical_titles: dict[int, sqlite3.Row]
    keywords: dict[int, list[str]]
    jel_codes: dict[int, list[str]]
    topics: dict[int, list[str]]
    sdgs: dict[int, list[str]]
    grants: dict[int, list[str]]
    references: dict[int, list[str]]
    latest_metrics: dict[int, sqlite3.Row]
    theses: dict[int, sqlite3.Row]
    retrieval_status: dict[int, str]


@dataclass(frozen=True)
class _ClaimedWorkIds:
    dois: set[str]
    openalex_ids: set[str]


def _load_values_by_work(src: sqlite3.Connection, sql: str, work_column: str, value_column: str) -> dict[int, list[str]]:
    values: dict[int, list[str]] = defaultdict(list)
    for row in src.execute(sql).fetchall():
        values[int(row[work_column])].append(str(row[value_column]))
    return values


def _load_external_ids(src: sqlite3.Connection) -> dict[int, list[sqlite3.Row]]:
    return group_rows_by(
        src.execute(
            """
            SELECT entity_id, provider_code, external_id, source_system_code
            FROM external_ids
            WHERE entity_type_code = 'work'
            ORDER BY is_verified DESC, match_confidence_bps DESC, first_seen_at ASC, external_id ASC
            """
        ).fetchall(),
        "entity_id",
    )


def _load_canonical_titles(src: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {
        int(row["entity_id"]): row
        for row in src.execute(
            """
            SELECT nv.entity_id, nv.raw_name, nv.normalized_name
            FROM name_variants nv
            JOIN works w ON w.work_id = nv.entity_id
            WHERE nv.is_canonical = 1
            """
        ).fetchall()
    }


def _load_grants(src: sqlite3.Connection) -> dict[int, list[str]]:
    grants: dict[int, list[str]] = defaultdict(list)
    for row in src.execute("SELECT work_id, raw_funder_name, award_number FROM work_grants ORDER BY work_grant_id").fetchall():
        label = f"{row['raw_funder_name']} ({row['award_number']})" if row["award_number"] else str(row["raw_funder_name"])
        grants[int(row["work_id"])].append(label)
    return grants


def _load_latest_metrics(src: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    latest: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        "SELECT work_id, cited_by_count, reference_count, fwci_milli FROM work_metric_snapshots ORDER BY observed_date DESC"
    ).fetchall():
        latest.setdefault(int(row["work_id"]), row)
    return latest


def _load_work_lookups(src: sqlite3.Connection) -> _WorkLookups:
    return _WorkLookups(
        external_ids=_load_external_ids(src),
        canonical_titles=_load_canonical_titles(src),
        keywords=_load_values_by_work(
            src, "SELECT work_id, raw_keyword FROM work_keywords ORDER BY rowid", "work_id", "raw_keyword"
        ),
        jel_codes=_load_values_by_work(
            src, "SELECT work_id, jel_code FROM work_jel_codes ORDER BY jel_code", "work_id", "jel_code"
        ),
        topics=_load_values_by_work(
            src,
            """
            SELECT wrt.work_id, rt.display_name
            FROM work_research_topics wrt
            JOIN research_topics rt ON rt.research_topic_id = wrt.research_topic_id
            ORDER BY wrt.is_primary DESC, wrt.score_bps DESC
            """,
            "work_id",
            "display_name",
        ),
        sdgs=_load_values_by_work(
            src, "SELECT work_id, sdg_label FROM work_sdgs ORDER BY sdg_label", "work_id", "sdg_label"
        ),
        grants=_load_grants(src),
        references=_load_values_by_work(
            src,
            "SELECT citing_work_id, cited_external_id FROM work_references ORDER BY rowid",
            "citing_work_id",
            "cited_external_id",
        ),
        latest_metrics=_load_latest_metrics(src),
        theses={int(row["work_id"]): row for row in src.execute("SELECT * FROM theses").fetchall()},
        retrieval_status={
            int(row["work_id"]): str(row["retrieval_status"])
            for row in src.execute("SELECT work_id, retrieval_status FROM v_work_retrieval_status").fetchall()
        },
    )


def _thesis_columns(thesis: sqlite3.Row | None) -> tuple[Any, ...]:
    if thesis is None:
        return (None,) * 4
    return (
        thesis["degree_level_code"],
        thesis["raw_program_name"],
        thesis["defense_date"],
        thesis["page_count"],
    )


def _metric_columns(metrics: sqlite3.Row | None) -> tuple[Any, ...]:
    if metrics is None:
        return (0, None, None)
    fwci_milli = metrics["fwci_milli"]
    return (
        int(metrics["cited_by_count"]),
        metrics["reference_count"],
        round(int(fwci_milli) / 1000.0, 3) if fwci_milli is not None else None,
    )


def _insert_work(
    dst: sqlite3.Connection,
    work: sqlite3.Row,
    lookups: _WorkLookups,
    claimed: _ClaimedWorkIds,
) -> None:
    work_id = int(work["work_id"])
    canonical = lookups.canonical_titles.get(work_id)
    title = str(canonical["raw_name"]) if canonical else f"Work {work_id}"
    normalized_title = str(canonical["normalized_name"]) if canonical else normalize_ascii(title)

    first_ids = first_id_per_provider(lookups.external_ids.get(work_id, []))
    doi = claim_unique_id(first_ids.get("doi"), claimed.dois)
    openalex_id = claim_unique_id(first_ids.get("openalex_work"), claimed.openalex_ids)

    abstract_source = (
        str(work["abstract_source_system_code"])
        if (work["abstract"] and work["abstract_source_system_code"])
        else None
    )
    topics = lookups.topics.get(work_id, [])
    primary_topic = clean_text(topics[0]) or None if topics else None
    references = [normalize_openalex_work_ref(ref) for ref in lookups.references.get(work_id, [])]

    dst.execute(
        """
        INSERT INTO works (
            work_id, title, normalized_title, work_type, publication_year, publication_date,
            language, venue_id, publisher_name, volume, issue, first_page, last_page,
            doi, openalex_id, isbn, pmcid, arxiv_id, source_url,
            abstract, abstract_source, tldr, keywords, jel_codes, primary_topic, topics,
            sdgs, grants, referenced_works, degree_level, program_name, defense_date, page_count,
            oa_status, oa_version, license_url, cited_by_count, reference_count, fwci,
            retrieval_status, is_faculty_work, has_doi_resolved_by_title, has_title_match_only,
            consistency_score, discovery_source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            work_id,
            title,
            normalized_title,
            work["work_type_code"],
            extract_publication_year(work["publication_date"]),
            work["publication_date"],
            work["language_code"],
            work["venue_id"],
            work["publisher_name"],
            work["volume"],
            work["issue"],
            work["first_page"],
            work["last_page"],
            doi,
            openalex_id,
            first_ids.get("isbn"),
            first_ids.get("pmcid"),
            first_ids.get("arxiv"),
            work["source_url"],
            work["abstract"],
            abstract_source,
            work["tldr"],
            merge_consolidated_terms(None, lookups.keywords.get(work_id, [])),
            merge_consolidated_terms(None, lookups.jel_codes.get(work_id, [])),
            primary_topic,
            merge_consolidated_terms(None, topics),
            merge_consolidated_terms(None, lookups.sdgs.get(work_id, [])),
            merge_consolidated_terms(None, lookups.grants.get(work_id, [])),
            merge_consolidated_terms(None, references),
            *_thesis_columns(lookups.theses.get(work_id)),
            work["oa_status"],
            work["oa_version"],
            work["license_url"],
            *_metric_columns(lookups.latest_metrics.get(work_id)),
            lookups.retrieval_status.get(work_id, "pending"),
            int(work["is_faculty_attributed"]),
            int(work["has_doi_resolved_by_title"]),
            int(work["has_title_match_only"]),
            bps_to_score(int(work["consistency_score_bps"])),
            work["discovery_source_system_code"],
            work["created_at"],
            work["updated_at"],
        ),
    )


def _copy_authorships(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    for row in src.execute(
        """
        SELECT authorship_id, work_id, person_id, author_position, is_corresponding,
               raw_author_name, normalized_author_name, raw_affiliation,
               match_method, match_confidence_bps, source_system_code
        FROM work_authorships
        ORDER BY authorship_id
        """
    ).fetchall():
        match_confidence = (
            bps_to_score(int(row["match_confidence_bps"])) if row["match_confidence_bps"] is not None else None
        )
        dst.execute(
            """
            INSERT OR IGNORE INTO work_contributions (
                work_id, person_id, role, position, is_corresponding,
                raw_person_name, normalized_person_name, raw_affiliation,
                match_method, match_confidence, source_system
            ) VALUES (?, ?, 'author', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["work_id"]),
                row["person_id"],
                row["author_position"],
                int(row["is_corresponding"]),
                row["raw_author_name"],
                row["normalized_author_name"],
                row["raw_affiliation"],
                row["match_method"],
                match_confidence,
                row["source_system_code"],
            ),
        )


def _copy_thesis_advisors(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    for row in src.execute(
        """
        SELECT ta.work_id, ta.person_id, ta.advisor_role, ta.match_method, ta.match_confidence_bps,
               ta.source_system_code, dn.display_name, dn.normalized_name
        FROM thesis_advisors ta
        JOIN v_entity_display_names dn ON dn.entity_id = ta.person_id
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO work_contributions (
                work_id, person_id, role, raw_person_name, normalized_person_name,
                match_method, match_confidence, source_system
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["work_id"]),
                int(row["person_id"]),
                row["advisor_role"],
                row["display_name"],
                row["normalized_name"],
                row["match_method"],
                bps_to_score(int(row["match_confidence_bps"])),
                row["source_system_code"],
            ),
        )


def _copy_work_files(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    for row in src.execute("SELECT * FROM work_files ORDER BY work_file_id").fetchall():
        dst.execute(
            """
            INSERT INTO work_files (
                work_file_id, work_id, file_format, sha256, byte_size, storage_path,
                source_url, final_url, source_system, retrieval_method, http_status,
                content_type, retrieved_at, extracted_page_count, extracted_word_count, text_extracted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["work_file_id"]),
                int(row["work_id"]),
                row["file_format_code"],
                row["sha256"],
                int(row["byte_size"]),
                row["storage_path"],
                row["source_url"],
                row["final_url"],
                row["retrieval_source_system_code"],
                row["retrieval_method_code"],
                row["http_status"],
                row["content_type"],
                row["retrieved_at"],
                row["extracted_page_count"],
                row["extracted_word_count"],
                row["text_extracted_at"],
            ),
        )


def _copy_work_source_records(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
    for row in src.execute("SELECT * FROM work_source_records").fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO source_records (
                subject_type, subject_id, source_system, source_key, first_seen_at, last_seen_at
            ) VALUES ('work', ?, ?, ?, ?, ?)
            """,
            (
                int(row["work_id"]),
                row["source_system_code"],
                row["source_record_key"],
                row["first_seen_at"],
                row["last_seen_at"],
            ),
        )
    for row in src.execute(
        "SELECT entity_id, provider_code, external_id, source_system_code, first_seen_at FROM external_ids WHERE entity_type_code = 'work'"
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO source_records (
                subject_type, subject_id, source_system, source_key, id_provider, external_id, first_seen_at, last_seen_at
            ) VALUES ('work', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["entity_id"]),
                row["source_system_code"],
                f"{row['provider_code']}:{row['external_id']}",
                str(row["provider_code"]),
                str(row["external_id"]),
                row["first_seen_at"],
                row["first_seen_at"],
            ),
        )


def migrate_works(src: sqlite3.Connection, dst: sqlite3.Connection) -> int:
    lookups = _load_work_lookups(src)
    works = src.execute(
        """
        SELECT w.*, pdn.display_name AS publisher_name
        FROM works w
        LEFT JOIN v_entity_display_names pdn ON pdn.entity_id = w.publisher_organization_id
        ORDER BY w.work_id
        """
    ).fetchall()

    claimed = _ClaimedWorkIds(dois=set(), openalex_ids=set())
    for work in works:
        _insert_work(dst, work, lookups, claimed)

    _copy_authorships(src, dst)
    _copy_thesis_advisors(src, dst)
    _copy_work_files(src, dst)
    _copy_work_source_records(src, dst)
    return len(works)
