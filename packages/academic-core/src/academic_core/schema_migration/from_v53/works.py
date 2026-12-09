"""v53 migration of works, authorships and files."""

from __future__ import annotations

import sqlite3
from collections import defaultdict

from ...provenance import (
    merge_consolidated_terms,
    normalize_openalex_work_ref,
)
from ...text import (
    clean_text,
    extract_publication_year,
    normalize_ascii,
)
from ._shared import split_primary_and_extras


def migrate_works(src: sqlite3.Connection, dst: sqlite3.Connection) -> int:
    ext_by_work: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT entity_id, provider_code, external_id, source_system_code
        FROM external_ids
        WHERE entity_type_code = 'work'
        ORDER BY is_verified DESC, match_confidence_bps DESC, first_seen_at ASC, external_id ASC
        """
    ).fetchall():
        ext_by_work[int(row["entity_id"])].append(row)

    canon_by_work: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        """
        SELECT nv.entity_id, nv.raw_name, nv.normalized_name
        FROM name_variants nv
        JOIN works w ON w.work_id = nv.entity_id
        WHERE nv.is_canonical = 1
        """
    ).fetchall():
        canon_by_work[int(row["entity_id"])] = row

    kw_by_work: dict[int, list[str]] = defaultdict(list)
    kw_src_by_work: dict[int, str] = {}
    for row in src.execute("SELECT work_id, raw_keyword, source_system_code FROM work_keywords ORDER BY rowid").fetchall():
        wid = int(row["work_id"])
        kw_by_work[wid].append(str(row["raw_keyword"]))
        kw_src_by_work.setdefault(wid, str(row["source_system_code"]))

    jel_by_work: dict[int, list[str]] = defaultdict(list)
    jel_src_by_work: dict[int, str] = {}
    for row in src.execute("SELECT work_id, jel_code, source_system_code FROM work_jel_codes ORDER BY jel_code").fetchall():
        wid = int(row["work_id"])
        jel_by_work[wid].append(str(row["jel_code"]))
        jel_src_by_work.setdefault(wid, str(row["source_system_code"]))

    topics_by_work: dict[int, list[str]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT wrt.work_id, rt.display_name
        FROM work_research_topics wrt
        JOIN research_topics rt ON rt.research_topic_id = wrt.research_topic_id
        ORDER BY wrt.is_primary DESC, wrt.score_bps DESC
        """
    ).fetchall():
        topics_by_work[int(row["work_id"])].append(str(row["display_name"]))

    sdgs_by_work: dict[int, list[str]] = defaultdict(list)
    for row in src.execute("SELECT work_id, sdg_label FROM work_sdgs ORDER BY sdg_label").fetchall():
        sdgs_by_work[int(row["work_id"])].append(str(row["sdg_label"]))

    grants_by_work: dict[int, list[str]] = defaultdict(list)
    for row in src.execute("SELECT work_id, raw_funder_name, award_number FROM work_grants ORDER BY work_grant_id").fetchall():
        label = f"{row['raw_funder_name']} ({row['award_number']})" if row["award_number"] else str(row["raw_funder_name"])
        grants_by_work[int(row["work_id"])].append(label)

    refs_by_work: dict[int, list[str]] = defaultdict(list)
    for row in src.execute("SELECT citing_work_id, cited_external_id FROM work_references ORDER BY rowid").fetchall():
        refs_by_work[int(row["citing_work_id"])].append(str(row["cited_external_id"]))

    metrics_by_work: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        "SELECT work_id, cited_by_count, reference_count, fwci_milli FROM work_metric_snapshots ORDER BY observed_date DESC"
    ).fetchall():
        metrics_by_work.setdefault(int(row["work_id"]), row)

    theses_by_work: dict[int, sqlite3.Row] = {
        int(row["work_id"]): row
        for row in src.execute("SELECT * FROM theses").fetchall()
    }
    status_by_work: dict[int, str] = {
        int(row["work_id"]): str(row["retrieval_status"])
        for row in src.execute("SELECT work_id, retrieval_status FROM v_work_retrieval_status").fetchall()
    }

    works = src.execute(
        """
        SELECT w.*, pdn.display_name AS publisher_name
        FROM works w
        LEFT JOIN v_entity_display_names pdn ON pdn.entity_id = w.publisher_organization_id
        ORDER BY w.work_id
        """
    ).fetchall()

    used_doi: set[str] = set()
    used_oa: set[str] = set()
    for w in works:
        wid = int(w["work_id"])
        canon = canon_by_work.get(wid)
        title = str(canon["raw_name"]) if canon else f"Work {wid}"
        norm_title = str(canon["normalized_name"]) if canon else normalize_ascii(title)

        primary, extras, ext_sources = split_primary_and_extras(
            ext_by_work.get(wid, []),
            {
                "doi": "dois",
                "openalex_work": "openalex_ids",
                "isbn": "isbns",
                "pmcid": "pmcids",
                "arxiv": "arxiv_ids",
                "usp_handle": "usp_handles",
            },
        )
        doi = primary.get("doi")
        if doi and doi in used_doi:
            extras.setdefault("dois", []).append(doi)
            doi = None
        elif doi:
            used_doi.add(doi)

        oa_id = primary.get("openalex_work")
        if oa_id and oa_id in used_oa:
            extras.setdefault("openalex_ids", []).append(oa_id)
            oa_id = None
        elif oa_id:
            used_oa.add(oa_id)

        if primary.get("arxiv"):
            extras.setdefault("arxiv_ids", []).insert(0, primary["arxiv"])
        if primary.get("usp_handle"):
            extras.setdefault("usp_handles", []).insert(0, primary["usp_handle"])

        th = theses_by_work.get(wid)
        met = metrics_by_work.get(wid)
        pub_year = extract_publication_year(w["publication_date"])
        abstract_source = (
            str(w["abstract_source_system_code"])
            if (w["abstract"] and w["abstract_source_system_code"])
            else None
        )
        work_topics = topics_by_work.get(wid, [])
        work_primary_topic = clean_text(work_topics[0]) or None if work_topics else None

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
                wid,
                title,
                norm_title,
                w["work_type_code"],
                pub_year,
                w["publication_date"],
                w["language_code"],
                w["venue_id"],
                w["publisher_name"],
                w["volume"],
                w["issue"],
                w["first_page"],
                w["last_page"],
                doi,
                oa_id,
                primary.get("isbn"),
                primary.get("pmcid"),
                primary.get("arxiv"),
                w["source_url"],
                w["abstract"],
                abstract_source,
                w["tldr"],
                merge_consolidated_terms(None, kw_by_work.get(wid, [])),
                merge_consolidated_terms(None, jel_by_work.get(wid, [])),
                work_primary_topic,
                merge_consolidated_terms(None, work_topics),
                merge_consolidated_terms(None, sdgs_by_work.get(wid, [])),
                merge_consolidated_terms(None, grants_by_work.get(wid, [])),
                merge_consolidated_terms(
                    None,
                    [normalize_openalex_work_ref(ref) for ref in refs_by_work.get(wid, [])],
                ),
                th["degree_level_code"] if th else None,
                th["raw_program_name"] if th else None,
                th["defense_date"] if th else None,
                th["page_count"] if th else None,
                w["oa_status"],
                w["oa_version"],
                w["license_url"],
                int(met["cited_by_count"]) if met else 0,
                met["reference_count"] if met else None,
                round(int(met["fwci_milli"]) / 1000.0, 3) if (met and met["fwci_milli"] is not None) else None,
                status_by_work.get(wid, "pending"),
                int(w["is_faculty_attributed"]),
                int(w["has_doi_resolved_by_title"]),
                int(w["has_title_match_only"]),
                round(max(-1.0, min(1.0, int(w["consistency_score_bps"]) / 10000.0)), 4),
                w["discovery_source_system_code"],
                w["created_at"],
                w["updated_at"],
            ),
        )

    for row in src.execute(
        """
        SELECT authorship_id, work_id, person_id, author_position, is_corresponding,
               raw_author_name, normalized_author_name, raw_affiliation,
               match_method, match_confidence_bps, source_system_code
        FROM work_authorships
        ORDER BY authorship_id
        """
    ).fetchall():
        conf = (
            round(max(-1.0, min(1.0, int(row["match_confidence_bps"]) / 10000.0)), 4)
            if row["match_confidence_bps"] is not None
            else None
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
                conf,
                row["source_system_code"],
            ),
        )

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
                round(max(-1.0, min(1.0, int(row["match_confidence_bps"]) / 10000.0)), 4),
                row["source_system_code"],
            ),
        )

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
    return len(works)
