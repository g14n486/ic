"""Migration from the 13-table schema with `*_json` columns to the JSON-free schema."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..provenance import (
    consolidate_person_links,
    format_career_item,
    format_offering_schedule,
    format_work_grant,
    merge_consolidated_terms,
    normalize_openalex_work_ref,
    record_source_evidence,
)
from ..text import (
    clean_text,
    normalize_issn,
    summarize_openalex_topics,
)


def _safe_json_load(raw: str | None, default: Any) -> Any:
    if not raw or not str(raw).strip():
        return default
    try:
        loaded = json.loads(str(raw))
        return loaded if isinstance(loaded, type(default)) else default
    except json.JSONDecodeError:
        return default


def _copy_table_verbatim(src_conn: sqlite3.Connection, dst_conn: sqlite3.Connection, table_name: str) -> int:
    rows = src_conn.execute(f"SELECT * FROM {table_name}").fetchall()
    if not rows:
        return 0
    cols = [str(r[1]) for r in dst_conn.execute(f"PRAGMA table_info({table_name})").fetchall()]
    placeholders = ", ".join("?" for _ in cols)
    sql = f"INSERT INTO {table_name} ({', '.join(cols)}) VALUES ({placeholders})"
    dst_conn.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
    return len(rows)


def _consolidate_work_topics(raw_topics: list[Any]) -> tuple[str | None, str | None]:
    if not raw_topics:
        return None, None
    if any(isinstance(t, dict) for t in raw_topics):
        p_topic, _, _, t_summary = summarize_openalex_topics([t for t in raw_topics if isinstance(t, dict)])
        return p_topic, t_summary
    names = [clean_text(str(t)) for t in raw_topics if clean_text(str(t))]
    if not names:
        return None, None
    return names[0], merge_consolidated_terms(None, names)


def migrate_json_v13_steps(
    src: sqlite3.Connection,
    dst: sqlite3.Connection,
    now: str,
) -> dict[str, int]:
    person_id_key_map = {
        "orcids": "orcid",
        "orcid": "orcid",
        "openalex_ids": "openalex_author",
        "openalex": "openalex_author",
        "lattes_ids": "lattes",
        "lattes": "lattes",
    }
    work_id_key_map = {
        "dois": "doi",
        "doi": "doi",
        "openalex_ids": "openalex_work",
        "openalex_work": "openalex_work",
        "openalex": "openalex_work",
        "isbns": "isbn",
        "isbn": "isbn",
        "pmcids": "pmcid",
        "pmcid": "pmcid",
        "usp_handles": "usp_handle",
        "usp_handle": "usp_handle",
    }
    sr_provider_keys = ("orcid", "openalex_author", "lattes", "openalex_work", "doi", "isbn", "issn", "arxiv", "pmcid")

    src_sr_n = 0
    for sr in src.execute("SELECT * FROM source_records ORDER BY source_record_id").fetchall():
        src_sr_n += 1
        obs = _safe_json_load(sr["observed_fields_json"], {})
        id_provider: str | None = None
        external_id: str | None = None
        detail_parts: list[str] = []
        for pkey in sr_provider_keys:
            if pkey in obs and clean_text(str(obs[pkey])):
                id_provider = pkey
                external_id = clean_text(str(obs[pkey]))
                break
        for k, v in obs.items():
            if k == id_provider:
                continue
            sv = clean_text(str(v)) if v is not None else ""
            if sv:
                detail_parts.append(f"{k}={sv}")
        dst.execute(
            """
            INSERT INTO source_records (
                source_record_id, subject_type, subject_id, source_system, source_key,
                source_url, raw_label, id_provider, external_id, detail, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sr["source_record_id"],
                sr["subject_type"],
                sr["subject_id"],
                sr["source_system"],
                sr["source_key"],
                sr["source_url"],
                sr["raw_label"],
                id_provider,
                external_id,
                "; ".join(detail_parts) if detail_parts else None,
                sr["first_seen_at"],
                sr["last_seen_at"],
            ),
        )

    persons_n = 0
    for p in src.execute("SELECT * FROM persons ORDER BY person_id").fetchall():
        pid = int(p["person_id"])
        links = _safe_json_load(p["links_json"], {})
        link_cols = consolidate_person_links(links)
        p_profile = clean_text(p["profile_url"]) or link_cols.get("profile_url")
        degrees = _safe_json_load(p["degrees_json"], [])
        educations_summary = merge_consolidated_terms(
            None,
            [
                format_career_item(
                    d.get("title") or d.get("degree_title") or d.get("degree_level"),
                    d.get("institution"),
                    d.get("start_year"),
                    d.get("end_year"),
                )
                for d in degrees
                if isinstance(d, dict)
            ],
        )
        fundings = _safe_json_load(p["fundings_json"], [])
        fundings_summary = merge_consolidated_terms(
            None,
            [
                format_career_item(
                    f.get("title"),
                    f.get("organization"),
                    f.get("start_year"),
                    f.get("end_year"),
                )
                for f in fundings
                if isinstance(f, dict)
            ],
        )
        topics = _safe_json_load(p["topics_json"], [])
        p_topic, p_field, p_domain, t_summary = summarize_openalex_topics(topics)
        dst.execute(
            """
            INSERT INTO persons (
                person_id, full_name, normalized_name, is_fea_faculty, is_student_representative,
                department, department_code, role_category, academic_title, email, phone, biography,
                orcid, openalex_id, lattes_id, profile_url, lattes_url, photo_url, website_url,
                google_scholar_url, repec_url, linkedin_url,
                primary_topic, primary_field, primary_domain, topics_summary,
                educations_summary, fundings_summary,
                works_count, cited_by_count, awards_count, h_index, i10_index,
                two_year_mean_citedness, consistency_score, discovery_source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pid,
                p["full_name"],
                p["normalized_name"],
                p["is_fea_faculty"],
                p["is_student_representative"],
                p["department"],
                p["department_code"],
                p["role_category"],
                p["academic_title"],
                p["email"],
                p["phone"],
                p["biography"],
                p["orcid"],
                p["openalex_id"],
                p["lattes_id"],
                p_profile,
                link_cols.get("lattes_url"),
                link_cols.get("photo_url"),
                link_cols.get("website_url"),
                link_cols.get("google_scholar_url"),
                link_cols.get("repec_url"),
                link_cols.get("linkedin_url"),
                p_topic,
                p_field,
                p_domain,
                t_summary,
                educations_summary,
                fundings_summary,
                p["works_count"],
                p["cited_by_count"],
                p["awards_count"],
                p["h_index"],
                p["i10_index"],
                p["two_year_mean_citedness"],
                p["consistency_score"],
                p["discovery_source"],
                p["created_at"],
                p["updated_at"],
            ),
        )
        extra_ids = _safe_json_load(p["extra_ids_json"], {})
        for raw_key, raw_vals in extra_ids.items():
            prov = person_id_key_map.get(str(raw_key))
            if not prov:
                continue
            vals = raw_vals if isinstance(raw_vals, list) else [raw_vals]
            for val in vals:
                cval = clean_text(str(val)) if val is not None else ""
                if cval:
                    record_source_evidence(
                        dst,
                        subject_type="person",
                        subject_id=pid,
                        source_system=str(p["discovery_source"] or "migration"),
                        source_key=f"{prov}:{cval}",
                        raw_label=str(p["full_name"]),
                        id_provider=prov,
                        external_id=cval,
                        now_iso=now,
                    )
        persons_n += 1

    _copy_table_verbatim(src, dst, "person_aliases")
    aff_n = _copy_table_verbatim(src, dst, "person_affiliations")
    _copy_table_verbatim(src, dst, "person_yearly_metrics")

    venues_n = 0
    for v in src.execute("SELECT * FROM venues ORDER BY venue_id").fetchall():
        vid = int(v["venue_id"])
        extra_v = _safe_json_load(v["extra_ids_json"], {})
        raw_issns = extra_v.get("issns") if isinstance(extra_v.get("issns"), list) else []
        alt_issns = [norm for raw_i in raw_issns if (norm := normalize_issn(str(raw_i))) and norm != v["issn"]]
        eissn = alt_issns[0] if alt_issns else None
        dst.execute(
            """
            INSERT INTO venues (
                venue_id, name, normalized_name, venue_type, issn, eissn, openalex_id,
                publisher_name, qualis_stratum, sjr_quartile, sjr_score, discovery_source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                vid,
                v["name"],
                v["normalized_name"],
                v["venue_type"],
                v["issn"],
                eissn,
                v["openalex_id"],
                v["publisher_name"],
                v["qualis_stratum"],
                v["sjr_quartile"],
                v["sjr_score"],
                v["discovery_source"],
                v["updated_at"],
            ),
        )
        for cand_issn in alt_issns:
            record_source_evidence(
                dst,
                subject_type="venue",
                subject_id=vid,
                source_system=str(v["discovery_source"] or "migration"),
                source_key=f"issn:{cand_issn}",
                raw_label=str(v["name"]),
                id_provider="issn",
                external_id=cand_issn,
                now_iso=now,
            )
        venues_n += 1

    works_n = 0
    for w in src.execute("SELECT * FROM works ORDER BY work_id").fetchall():
        wid = int(w["work_id"])
        extra_w = _safe_json_load(w["extra_ids_json"], {})
        raw_arxiv = extra_w.get("arxiv") or (
            extra_w.get("arxiv_ids")[0] if isinstance(extra_w.get("arxiv_ids"), list) and extra_w.get("arxiv_ids") else None
        )
        arxiv_id = clean_text(str(raw_arxiv)) or None if raw_arxiv is not None else None
        field_sources = _safe_json_load(w["field_sources_json"], {})
        abstract_src = clean_text(str(field_sources.get("abstract") or "")) or None if w["abstract"] else None
        kw_list = [str(x) for x in _safe_json_load(w["keywords_json"], [])]
        jel_list = [str(x) for x in _safe_json_load(w["jel_codes_json"], [])]
        w_primary_topic, w_topics = _consolidate_work_topics(_safe_json_load(w["topics_json"], []))
        sdg_list = [
            clean_text(str(s.get("display_name") if isinstance(s, dict) else s))
            for s in _safe_json_load(w["sdgs_json"], [])
        ]
        grant_list = [
            format_work_grant(g) if isinstance(g, dict) else clean_text(str(g))
            for g in _safe_json_load(w["grants_json"], [])
        ]
        ref_list = [
            normalize_openalex_work_ref(str(r))
            for r in _safe_json_load(w["references_json"], [])
        ]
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
                w["title"],
                w["normalized_title"],
                w["work_type"],
                w["publication_year"],
                w["publication_date"],
                w["language"],
                w["venue_id"],
                w["publisher_name"],
                w["volume"],
                w["issue"],
                w["first_page"],
                w["last_page"],
                w["doi"],
                w["openalex_id"],
                w["isbn"],
                w["pmcid"],
                arxiv_id,
                w["source_url"],
                w["abstract"],
                abstract_src,
                w["tldr"],
                merge_consolidated_terms(None, kw_list),
                merge_consolidated_terms(None, jel_list),
                w_primary_topic,
                w_topics,
                merge_consolidated_terms(None, sdg_list),
                merge_consolidated_terms(None, grant_list),
                merge_consolidated_terms(None, ref_list),
                w["degree_level"],
                w["program_name"],
                w["defense_date"],
                w["page_count"],
                w["oa_status"],
                w["oa_version"],
                w["license_url"],
                w["cited_by_count"],
                w["reference_count"],
                w["fwci"],
                w["retrieval_status"],
                w["is_faculty_work"],
                w["has_doi_resolved_by_title"],
                w["has_title_match_only"],
                w["consistency_score"],
                w["discovery_source"],
                w["created_at"],
                w["updated_at"],
            ),
        )
        for raw_key, raw_vals in extra_w.items():
            prov = work_id_key_map.get(str(raw_key))
            if not prov:
                continue
            vals = raw_vals if isinstance(raw_vals, list) else [raw_vals]
            for val in vals:
                cval = clean_text(str(val)) if val is not None else ""
                if cval:
                    record_source_evidence(
                        dst,
                        subject_type="work",
                        subject_id=wid,
                        source_system=str(w["discovery_source"] or "migration"),
                        source_key=f"{prov}:{cval}",
                        raw_label=str(w["title"]),
                        id_provider=prov,
                        external_id=cval,
                        now_iso=now,
                    )
        works_n += 1

    _copy_table_verbatim(src, dst, "work_contributions")
    files_n = _copy_table_verbatim(src, dst, "work_files")
    courses_n = _copy_table_verbatim(src, dst, "courses")

    offerings_n = 0
    for off in src.execute("SELECT * FROM course_offerings ORDER BY offering_id").fetchall():
        scheds = _safe_json_load(off["schedules_json"], [])
        dst.execute(
            """
            INSERT INTO course_offerings (
                offering_id, course_code, offering_code, course_level, year,
                start_date, end_date, offering_type, schedule_text, source_system, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                off["offering_id"],
                off["course_code"],
                off["offering_code"],
                off["course_level"],
                off["year"],
                off["start_date"],
                off["end_date"],
                off["offering_type"],
                format_offering_schedule(scheds),
                off["source_system"],
                off["source_url"],
            ),
        )
        offerings_n += 1

    _copy_table_verbatim(src, dst, "course_instructors")
    tasks_n = _copy_table_verbatim(src, dst, "collection_tasks")

    integrity = str(dst.execute("PRAGMA integrity_check").fetchone()[0])
    if integrity != "ok":
        raise RuntimeError(f"JSON-free migration failed PRAGMA integrity_check: {integrity}")
    fk_errors = dst.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"JSON-free migration failed PRAGMA foreign_key_check: {len(fk_errors)} errors")

    dst_sr_n = int(dst.execute("SELECT COUNT(*) FROM source_records").fetchone()[0])
    dst_aff_n = int(dst.execute("SELECT COUNT(*) FROM person_affiliations").fetchone()[0])
    dst_persons = int(dst.execute("SELECT COUNT(*) FROM persons").fetchone()[0])
    dst_venues = int(dst.execute("SELECT COUNT(*) FROM venues").fetchone()[0])
    dst_works = int(dst.execute("SELECT COUNT(*) FROM works").fetchone()[0])
    dst_files = int(dst.execute("SELECT COUNT(*) FROM work_files").fetchone()[0])
    dst_courses = int(dst.execute("SELECT COUNT(*) FROM courses").fetchone()[0])
    dst_off = int(dst.execute("SELECT COUNT(*) FROM course_offerings").fetchone()[0])
    if (
        (dst_persons, dst_venues, dst_works, dst_files, dst_courses, dst_off, dst_aff_n)
        != (persons_n, venues_n, works_n, files_n, courses_n, offerings_n, aff_n)
    ) or dst_sr_n < src_sr_n:
        raise RuntimeError("JSON-free migrated row counts mismatch source counts")

    return {
        "persons": dst_persons,
        "person_affiliations": dst_aff_n,
        "venues": dst_venues,
        "works": dst_works,
        "work_files": dst_files,
        "courses": dst_courses,
        "course_offerings": dst_off,
        "source_records": dst_sr_n,
        "collection_tasks": tasks_n,
    }
