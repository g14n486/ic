"""v53 migration of persons and their source records."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any

from ...domain_mappings import (
    affiliation_role_to_category,
    organization_code_to_department_label,
)
from ...provenance import (
    consolidate_person_links,
    format_career_item,
    merge_consolidated_terms,
)
from ...text import (
    normalize_name,
    summarize_openalex_topics,
)
from ._shared import split_primary_and_extras


def migrate_persons(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> int:
    ext_by_person: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT entity_id, provider_code, external_id, source_system_code, match_confidence_bps
        FROM external_ids
        WHERE entity_type_code = 'person'
        ORDER BY is_verified DESC, match_confidence_bps DESC, first_seen_at ASC, external_id ASC
        """
    ).fetchall():
        ext_by_person[int(row["entity_id"])].append(row)

    links_by_person: dict[int, dict[str, str]] = defaultdict(dict)
    for row in src.execute(
        "SELECT person_id, web_link_type_code, url FROM person_web_links ORDER BY web_link_type_code, url"
    ).fetchall():
        links_by_person[int(row["person_id"])].setdefault(str(row["web_link_type_code"]), str(row["url"]))

    degrees_by_person: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT person_id, degree_level_code, raw_institution_name, degree_title, start_year, end_year, source_system_code
        FROM person_degrees
        ORDER BY person_degree_id
        """
    ).fetchall():
        degrees_by_person[int(row["person_id"])].append(
            {
                "degree_level": row["degree_level_code"],
                "institution": row["raw_institution_name"],
                "title": row["degree_title"],
                "start_year": row["start_year"],
                "end_year": row["end_year"],
                "source": row["source_system_code"],
            }
        )

    fundings_by_person: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT person_id, raw_title, raw_organization_name, start_year, end_year, source_system_code
        FROM person_fundings
        ORDER BY person_funding_id
        """
    ).fetchall():
        fundings_by_person[int(row["person_id"])].append(
            {
                "title": row["raw_title"],
                "organization": row["raw_organization_name"],
                "start_year": row["start_year"],
                "end_year": row["end_year"],
                "source": row["source_system_code"],
            }
        )

    topics_by_person: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT prt.person_id, rt.display_name, rtf.display_name AS field_name,
               rtd.display_name AS domain_name, prt.work_count, prt.is_primary
        FROM person_research_topics prt
        JOIN research_topics rt ON rt.research_topic_id = prt.research_topic_id
        LEFT JOIN research_topics rtf ON rtf.research_topic_id = rt.parent_research_topic_id
        LEFT JOIN research_topics rtd ON rtd.research_topic_id = rtf.parent_research_topic_id
        ORDER BY prt.is_primary DESC, prt.work_count DESC
        """
    ).fetchall():
        topics_by_person[int(row["person_id"])].append(
            {
                "display_name": row["display_name"],
                "field": {"display_name": row["field_name"]} if row["field_name"] else None,
                "domain": {"display_name": row["domain_name"]} if row["domain_name"] else None,
                "count": row["work_count"],
                "is_primary": bool(row["is_primary"]),
            }
        )

    metrics_by_person: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        """
        SELECT person_id, works_count, cited_by_count, awards_count, h_index, i10_index, two_year_mean_citedness_milli
        FROM person_metric_snapshots
        ORDER BY observed_date DESC
        """
    ).fetchall():
        metrics_by_person.setdefault(int(row["person_id"]), row)

    affs_by_person: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT a.person_id, a.affiliation_role_code, o.organization_code
        FROM affiliations a
        LEFT JOIN organizations o ON o.organization_id = a.organization_id
        """
    ).fetchall():
        affs_by_person[int(row["person_id"])].append(row)

    canon_by_person: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        "SELECT entity_id, raw_name, normalized_name, source_system_code FROM name_variants WHERE is_canonical = 1"
    ).fetchall():
        canon_by_person[int(row["entity_id"])] = row

    persons = src.execute(
        """
        SELECT p.person_id, p.email, p.phone, p.academic_title, p.biography, p.updated_at, e.created_at
        FROM persons p
        JOIN entities e ON e.entity_id = p.person_id
        ORDER BY p.person_id
        """
    ).fetchall()

    used_orcid: set[str] = set()
    used_oa: set[str] = set()
    used_lattes: set[str] = set()

    for p in persons:
        pid = int(p["person_id"])
        canon = canon_by_person.get(pid)
        full_name = str(canon["raw_name"]) if canon else f"Person {pid}"
        norm_name = str(canon["normalized_name"]) if canon else normalize_name(full_name)
        disc_src = str(canon["source_system_code"]) if canon else "fea_portal"

        p_affs = affs_by_person.get(pid, [])
        non_emp = [a for a in p_affs if a["affiliation_role_code"] != "employment"]
        is_fea = 0 if (disc_src in ("teses_usp", "capes", "bdta_usp") and not non_emp) else 1
        is_sr = 1 if any(a["affiliation_role_code"] == "student_representative" for a in p_affs) else 0

        dept_code: str | None = None
        for a in p_affs:
            ocode = str(a["organization_code"] or "")
            if ocode.startswith("usp.fea"):
                dept_code = ocode
                if ocode != "usp.fea":
                    break
        dept_label = organization_code_to_department_label(dept_code) if dept_code else None

        role_cat: str | None = None
        for a in non_emp:
            if a["affiliation_role_code"] != "student_representative":
                role_cat = affiliation_role_to_category(str(a["affiliation_role_code"]))
                break

        ext_rows = ext_by_person.get(pid, [])
        primary, extras, ext_sources = split_primary_and_extras(
            ext_rows,
            {"orcid": "orcids", "openalex_author": "openalex_ids", "lattes": "lattes_ids"},
        )
        orcid = primary.get("orcid")
        if orcid and orcid in used_orcid:
            extras.setdefault("orcids", []).append(orcid)
            orcid = None
        elif orcid:
            used_orcid.add(orcid)

        oa_id = primary.get("openalex_author")
        if oa_id and oa_id in used_oa:
            extras.setdefault("openalex_ids", []).append(oa_id)
            oa_id = None
        elif oa_id:
            used_oa.add(oa_id)

        lattes_id = primary.get("lattes")
        if lattes_id and lattes_id in used_lattes:
            extras.setdefault("lattes_ids", []).append(lattes_id)
            lattes_id = None
        elif lattes_id:
            used_lattes.add(lattes_id)

        best_bps = max((int(r["match_confidence_bps"]) for r in ext_rows), default=3500)
        consistency = round(max(-1.0, min(1.0, best_bps / 10000.0)), 4)

        links = links_by_person.get(pid, {})
        link_cols = consolidate_person_links(links)
        primary_topic, primary_field, primary_domain, topics_summary = summarize_openalex_topics(
            topics_by_person.get(pid, [])
        )
        educations_summary = merge_consolidated_terms(
            None,
            [
                format_career_item(
                    deg.get("title") or deg.get("degree_level"),
                    deg.get("institution"),
                    deg.get("start_year"),
                    deg.get("end_year"),
                )
                for deg in degrees_by_person.get(pid, [])
            ],
        )
        fundings_summary = merge_consolidated_terms(
            None,
            [
                format_career_item(
                    fund.get("title"),
                    fund.get("organization"),
                    fund.get("start_year"),
                    fund.get("end_year"),
                )
                for fund in fundings_by_person.get(pid, [])
            ],
        )
        met = metrics_by_person.get(pid)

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
                full_name,
                norm_name,
                is_fea,
                is_sr,
                dept_label,
                dept_code,
                role_cat,
                p["academic_title"],
                p["email"],
                p["phone"],
                p["biography"],
                orcid,
                oa_id,
                lattes_id,
                link_cols.get("profile_url"),
                link_cols.get("lattes_url"),
                link_cols.get("photo_url"),
                link_cols.get("website_url"),
                link_cols.get("google_scholar_url"),
                link_cols.get("repec_url"),
                link_cols.get("linkedin_url"),
                primary_topic,
                primary_field,
                primary_domain,
                topics_summary,
                educations_summary,
                fundings_summary,
                met["works_count"] if met else None,
                met["cited_by_count"] if met else None,
                met["awards_count"] if met else None,
                met["h_index"] if met else None,
                met["i10_index"] if met else None,
                round(int(met["two_year_mean_citedness_milli"]) / 1000.0, 3)
                if (met and met["two_year_mean_citedness_milli"] is not None)
                else None,
                consistency,
                disc_src,
                p["created_at"],
                p["updated_at"],
            ),
        )

    for row in src.execute(
        """
        SELECT nv.entity_id, nv.raw_name, nv.normalized_name, nv.variant_type_code, nv.source_system_code
        FROM name_variants nv
        JOIN persons p ON p.person_id = nv.entity_id
        ORDER BY nv.name_variant_id
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO person_aliases (person_id, raw_name, normalized_name, alias_kind, source_system)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                int(row["entity_id"]),
                row["raw_name"],
                row["normalized_name"],
                row["variant_type_code"],
                row["source_system_code"],
            ),
        )

    for row in src.execute(
        """
        SELECT a.person_id, o.organization_code, COALESCE(dn.display_name, o.organization_code, 'Unknown') AS org_name,
               a.affiliation_role_code, a.role_label, a.start_date, a.end_date, a.source_system_code, a.source_url
        FROM affiliations a
        LEFT JOIN organizations o ON o.organization_id = a.organization_id
        LEFT JOIN v_entity_display_names dn ON dn.entity_id = a.organization_id
        ORDER BY a.affiliation_id
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO person_affiliations (
                person_id, department_code, organization_name, role_code, role_label,
                start_date, end_date, source_system, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["person_id"]),
                row["organization_code"] if str(row["organization_code"] or "").startswith("usp.fea") else None,
                row["org_name"],
                row["affiliation_role_code"],
                row["role_label"],
                row["start_date"],
                row["end_date"],
                row["source_system_code"],
                row["source_url"],
            ),
        )

    for row in src.execute(
        """
        SELECT person_id, metric_year, works_count, oa_works_count, cited_by_count, source_system_code, observed_at
        FROM person_yearly_metrics
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO person_yearly_metrics (
                person_id, year, works_count, oa_works_count, cited_by_count, source_system, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["person_id"]),
                int(row["metric_year"]),
                int(row["works_count"]),
                int(row["oa_works_count"]),
                int(row["cited_by_count"]),
                row["source_system_code"],
                row["observed_at"],
            ),
        )

    migrate_person_source_records(src, dst, now)
    return len(persons)


def migrate_person_source_records(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> None:
    for row in src.execute(
        """
        SELECT nv.entity_id, nv.source_system_code, nv.raw_name, MIN(nv.first_seen_at) AS first_seen, MAX(nv.first_seen_at) AS last_seen
        FROM name_variants nv
        JOIN persons p ON p.person_id = nv.entity_id
        GROUP BY nv.entity_id, nv.source_system_code
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO source_records (
                subject_type, subject_id, source_system, source_key, raw_label, first_seen_at, last_seen_at
            ) VALUES ('person', ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["entity_id"]),
                row["source_system_code"],
                f"person:{int(row['entity_id'])}:{row['source_system_code']}",
                row["raw_name"],
                row["first_seen"] or now,
                row["last_seen"] or now,
            ),
        )
    for row in src.execute(
        """
        SELECT entity_id, provider_code, external_id, source_system_code, first_seen_at
        FROM external_ids
        WHERE entity_type_code = 'person'
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO source_records (
                subject_type, subject_id, source_system, source_key, id_provider, external_id, first_seen_at, last_seen_at
            ) VALUES ('person', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["entity_id"]),
                row["source_system_code"],
                f"{row['provider_code']}:{row['external_id']}",
                str(row["provider_code"]),
                str(row["external_id"]),
                row["first_seen_at"] or now,
                row["first_seen_at"] or now,
            ),
        )
