"""Migration from the legacy 53-table EER schema to the 13-table STRICT schema."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any

from ..domain_mappings import (
    affiliation_role_to_category,
    organization_code_to_department_label,
)
from ..provenance import (
    consolidate_person_links,
    format_career_item,
    format_offering_schedule,
    merge_consolidated_terms,
    normalize_openalex_work_ref,
)
from ..text import (
    clean_text,
    extract_publication_year,
    normalize_ascii,
    normalize_issn,
    normalize_name,
    summarize_openalex_topics,
)


def _split_primary_and_extras(
    rows: list[sqlite3.Row],
    provider_to_extra_key: dict[str, str],
) -> tuple[dict[str, str], dict[str, list[str]], dict[str, str]]:
    """Select primary scalar ID per provider, secondary IDs, and per-field provenance."""
    primary: dict[str, str] = {}
    extras: dict[str, list[str]] = defaultdict(list)
    sources: dict[str, str] = {}
    for row in rows:
        prov = str(row["provider_code"])
        val = str(row["external_id"])
        src = str(row["source_system_code"])
        if prov not in primary:
            primary[prov] = val
            sources[prov] = src
        elif val != primary[prov]:
            ekey = provider_to_extra_key.get(prov)
            if ekey and val not in extras[ekey]:
                extras[ekey].append(val)
    return primary, dict(extras), sources


def _migrate_persons(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> int:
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
        primary, extras, ext_sources = _split_primary_and_extras(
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

    _migrate_person_source_records(src, dst, now)
    return len(persons)


def _migrate_person_source_records(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> None:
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


def _migrate_venues(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> int:
    ext_by_venue: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT entity_id, provider_code, external_id, source_system_code
        FROM external_ids
        WHERE entity_type_code = 'venue'
        ORDER BY is_verified DESC, match_confidence_bps DESC, first_seen_at ASC, external_id ASC
        """
    ).fetchall():
        ext_by_venue[int(row["entity_id"])].append(row)

    rankings_by_venue: dict[int, dict[str, Any]] = defaultdict(dict)
    for row in src.execute(
        "SELECT venue_id, ranking_system_code, qualis_stratum, sjr_quartile, sjr_score_milli FROM venue_rankings"
    ).fetchall():
        vid = int(row["venue_id"])
        if row["ranking_system_code"] == "qualis" and row["qualis_stratum"]:
            rankings_by_venue[vid]["qualis_stratum"] = row["qualis_stratum"]
        elif row["ranking_system_code"] == "sjr":
            if row["sjr_quartile"]:
                rankings_by_venue[vid]["sjr_quartile"] = row["sjr_quartile"]
            if row["sjr_score_milli"] is not None:
                rankings_by_venue[vid]["sjr_score"] = round(int(row["sjr_score_milli"]) / 1000.0, 3)

    canon_by_venue: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        """
        SELECT nv.entity_id, nv.raw_name, nv.normalized_name, nv.source_system_code
        FROM name_variants nv
        JOIN venues v ON v.venue_id = nv.entity_id
        WHERE nv.is_canonical = 1
        """
    ).fetchall():
        canon_by_venue[int(row["entity_id"])] = row

    venues = src.execute(
        """
        SELECT v.venue_id, v.venue_type_code, v.updated_at, odn.display_name AS publisher_name
        FROM venues v
        LEFT JOIN v_entity_display_names odn ON odn.entity_id = v.publisher_organization_id
        ORDER BY v.venue_id
        """
    ).fetchall()

    used_issn: set[str] = set()
    used_oa: set[str] = set()
    for v in venues:
        vid = int(v["venue_id"])
        canon = canon_by_venue.get(vid)
        name = str(canon["raw_name"]) if canon else f"Venue {vid}"
        norm_name = str(canon["normalized_name"]) if canon else normalize_ascii(name)
        disc_src = str(canon["source_system_code"]) if canon else "openalex"

        primary, extras, ext_sources = _split_primary_and_extras(
            ext_by_venue.get(vid, []),
            {"issn": "issns", "openalex_source": "openalex_ids"},
        )
        issn = primary.get("issn")
        if issn and issn in used_issn:
            extras.setdefault("issns", []).append(issn)
            issn = None
        elif issn:
            used_issn.add(issn)

        oa_id = primary.get("openalex_source")
        if oa_id and oa_id in used_oa:
            extras.setdefault("openalex_ids", []).append(oa_id)
            oa_id = None
        elif oa_id:
            used_oa.add(oa_id)

        rnk = rankings_by_venue.get(vid, {})
        secondary_issns = [
            norm
            for raw_alt in extras.get("issns", [])
            if (norm := normalize_issn(raw_alt)) and norm != issn
        ]
        eissn = secondary_issns[0] if secondary_issns else None

        dst.execute(
            """
            INSERT INTO venues (
                venue_id, name, normalized_name, venue_type, issn, eissn, openalex_id,
                publisher_name, qualis_stratum, sjr_quartile, sjr_score,
                discovery_source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                vid,
                name,
                norm_name,
                v["venue_type_code"],
                issn,
                eissn,
                oa_id,
                v["publisher_name"],
                rnk.get("qualis_stratum"),
                rnk.get("sjr_quartile"),
                rnk.get("sjr_score"),
                disc_src,
                v["updated_at"],
            ),
        )
        for cand_issn in ([issn] if issn else []) + secondary_issns:
            dst.execute(
                """
                INSERT OR IGNORE INTO source_records (
                    subject_type, subject_id, source_system, source_key, raw_label, id_provider, external_id, first_seen_at, last_seen_at
                ) VALUES ('venue', ?, ?, ?, ?, 'issn', ?, ?, ?)
                """,
                (vid, ext_sources.get("issn", disc_src), f"issn:{cand_issn}", name, cand_issn, now, now),
            )
    return len(venues)


def _migrate_works(src: sqlite3.Connection, dst: sqlite3.Connection) -> int:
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

        primary, extras, ext_sources = _split_primary_and_extras(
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


def _migrate_courses(src: sqlite3.Connection, dst: sqlite3.Connection) -> tuple[int, int]:
    courses = src.execute(
        """
        SELECT c.course_code, c.course_level, COALESCE(o.organization_code, 'usp.fea.eae') AS dept_code,
               cv.version_number, cv.title, cv.title_en, cv.credits_lecture, cv.credits_work,
               cv.total_hours, cv.course_type, cv.activation_date, cv.deactivation_date,
               cv.objectives, cv.syllabus_summary, cv.program_text, cv.evaluation_text,
               cv.bibliography_text, cv.source_url
        FROM courses c
        JOIN course_versions cv ON cv.course_id = c.course_id
        LEFT JOIN organizations o ON o.organization_id = c.owning_organization_id
        ORDER BY c.course_id, cv.version_number
        """
    ).fetchall()
    for row in courses:
        src_sys = "jupiterweb" if row["course_level"] == "undergraduate" else "janus"
        dst.execute(
            """
            INSERT OR IGNORE INTO courses (
                course_code, version_number, course_level, department_code, title, title_en,
                credits_lecture, credits_work, total_hours, course_type,
                activation_date, deactivation_date, objectives, syllabus_summary,
                program_text, evaluation_text, bibliography_text, source_system, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["course_code"],
                int(row["version_number"]),
                row["course_level"],
                row["dept_code"],
                row["title"],
                row["title_en"],
                row["credits_lecture"],
                row["credits_work"],
                row["total_hours"],
                row["course_type"],
                row["activation_date"],
                row["deactivation_date"],
                row["objectives"],
                row["syllabus_summary"],
                row["program_text"],
                row["evaluation_text"],
                row["bibliography_text"],
                src_sys,
                row["source_url"],
            ),
        )

    sessions_map: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        "SELECT course_id, offering_code, weekday, start_time, end_time FROM course_offering_sessions ORDER BY weekday, start_time"
    ).fetchall():
        sessions_map[(int(row["course_id"]), str(row["offering_code"]))].append(
            {
                "weekday": int(row["weekday"]),
                "start_time": row["start_time"],
                "end_time": row["end_time"],
            }
        )

    offerings = src.execute(
        """
        SELECT co.course_id, c.course_code, c.course_level, co.offering_code,
               co.start_date, co.end_date, co.offering_type, co.source_url
        FROM course_offerings co
        JOIN courses c ON c.course_id = co.course_id
        ORDER BY co.course_id, co.offering_code
        """
    ).fetchall()
    for row in offerings:
        src_sys = "jupiterweb" if row["course_level"] == "undergraduate" else "janus"
        year = extract_publication_year(row["start_date"]) or extract_publication_year(row["offering_code"])
        sched = sessions_map.get((int(row["course_id"]), str(row["offering_code"])), [])
        dst.execute(
            """
            INSERT OR IGNORE INTO course_offerings (
                course_code, offering_code, course_level, year, start_date, end_date,
                offering_type, schedule_text, source_system, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["course_code"],
                row["offering_code"],
                row["course_level"],
                year,
                row["start_date"],
                row["end_date"],
                row["offering_type"],
                format_offering_schedule(sched),
                src_sys,
                row["source_url"],
            ),
        )

    for row in src.execute(
        """
        SELECT cvi.person_id, c.course_code, cvi.version_number, cvi.source_system_code
        FROM course_version_instructors cvi
        JOIN courses c ON c.course_id = cvi.course_id
        """
    ).fetchall():
        dst.execute(
            """
            INSERT OR IGNORE INTO course_instructors (
                person_id, course_code, version_number, offering_code, role, source_system
            ) VALUES (?, ?, ?, NULL, 'version_responsible', ?)
            """,
            (
                int(row["person_id"]),
                row["course_code"],
                int(row["version_number"]),
                row["source_system_code"],
            ),
        )

    for row in src.execute(
        """
        SELECT coi.person_id, c.course_code, coi.offering_code, coi.is_responsible, coi.source_system_code
        FROM course_offering_instructors coi
        JOIN courses c ON c.course_id = coi.course_id
        """
    ).fetchall():
        role = "offering_responsible" if int(row["is_responsible"]) == 1 else "offering_instructor"
        dst.execute(
            """
            INSERT OR IGNORE INTO course_instructors (
                person_id, course_code, version_number, offering_code, role, source_system
            ) VALUES (?, ?, NULL, ?, ?, ?)
            """,
            (
                int(row["person_id"]),
                row["course_code"],
                row["offering_code"],
                role,
                row["source_system_code"],
            ),
        )
    return len(courses), len(offerings)


def _migrate_collection_tasks(src: sqlite3.Connection, dst: sqlite3.Connection) -> int:
    rows = src.execute(
        """
        SELECT ct.collection_task_id, ct.collection_run_id, COALESCE(cr.pipeline_stage, 'faculty') AS pipeline_stage,
               ct.source_system_code, ct.collection_task_type_code, ct.entity_id, ct.target_key,
               ct.collection_status, ct.not_collected_reason_code, ct.detail, ct.attempted_at,
               e.entity_type_code
        FROM collection_tasks ct
        LEFT JOIN collection_runs cr ON cr.collection_run_id = ct.collection_run_id
        LEFT JOIN entities e ON e.entity_id = ct.entity_id
        ORDER BY ct.collection_task_id
        """
    ).fetchall()
    for r in rows:
        subj_type = (
            str(r["entity_type_code"])
            if r["entity_type_code"] in ("person", "work", "venue", "course")
            else ("work" if r["collection_task_type_code"] == "work_fulltext" else ("person" if r["entity_id"] is not None else None))
        )
        dst.execute(
            """
            INSERT OR IGNORE INTO collection_tasks (
                run_id, pipeline_stage, source_system, task_type, subject_type,
                subject_id, target_key, status, reason_code, detail, attempted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(r["collection_run_id"]),
                r["pipeline_stage"],
                r["source_system_code"],
                r["collection_task_type_code"],
                subj_type,
                r["entity_id"],
                r["target_key"],
                r["collection_status"],
                r["not_collected_reason_code"],
                r["detail"],
                r["attempted_at"],
            ),
        )
    return len(rows)


def run_migration_steps(
    src_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    now: str,
) -> dict[str, int]:
    persons_n = _migrate_persons(src_conn, dst_conn, now)
    venues_n = _migrate_venues(src_conn, dst_conn, now)
    works_n = _migrate_works(src_conn, dst_conn)
    courses_n, offerings_n = _migrate_courses(src_conn, dst_conn)
    tasks_n = _migrate_collection_tasks(src_conn, dst_conn)

    integrity = str(dst_conn.execute("PRAGMA integrity_check").fetchone()[0])
    if integrity != "ok":
        raise RuntimeError(f"Migrated database failed PRAGMA integrity_check: {integrity}")
    fk_errors = dst_conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"Migrated database failed PRAGMA foreign_key_check: {len(fk_errors)} errors")

    src_files = int(src_conn.execute("SELECT COUNT(*) FROM work_files").fetchone()[0])
    dst_files = int(dst_conn.execute("SELECT COUNT(*) FROM work_files").fetchone()[0])
    dst_persons = int(dst_conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0])
    dst_venues = int(dst_conn.execute("SELECT COUNT(*) FROM venues").fetchone()[0])
    dst_works = int(dst_conn.execute("SELECT COUNT(*) FROM works").fetchone()[0])
    if (dst_persons, dst_venues, dst_works, dst_files) != (persons_n, venues_n, works_n, src_files):
        raise RuntimeError("Migrated row counts mismatch source counts")

    return {
        "persons": dst_persons,
        "venues": dst_venues,
        "works": dst_works,
        "work_files": dst_files,
        "courses": courses_n,
        "course_offerings": offerings_n,
        "collection_tasks": tasks_n,
    }
