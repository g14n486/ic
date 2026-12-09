"""v53 migration of persons and their source records."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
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
from ._shared import bps_to_score, claim_unique_id, first_id_per_provider, group_rows_by


@dataclass(frozen=True)
class _PersonLookups:
    external_ids: dict[int, list[sqlite3.Row]]
    web_links: dict[int, dict[str, str]]
    degrees: dict[int, list[dict[str, Any]]]
    fundings: dict[int, list[dict[str, Any]]]
    topics: dict[int, list[dict[str, Any]]]
    latest_metrics: dict[int, sqlite3.Row]
    affiliations: dict[int, list[sqlite3.Row]]
    canonical_names: dict[int, sqlite3.Row]


@dataclass(frozen=True)
class _ClaimedPersonIds:
    orcids: set[str]
    openalex_ids: set[str]
    lattes_ids: set[str]


def _load_external_ids(src: sqlite3.Connection) -> dict[int, list[sqlite3.Row]]:
    return group_rows_by(
        src.execute(
            """
            SELECT entity_id, provider_code, external_id, source_system_code, match_confidence_bps
            FROM external_ids
            WHERE entity_type_code = 'person'
            ORDER BY is_verified DESC, match_confidence_bps DESC, first_seen_at ASC, external_id ASC
            """
        ).fetchall(),
        "entity_id",
    )


def _load_web_links(src: sqlite3.Connection) -> dict[int, dict[str, str]]:
    links: dict[int, dict[str, str]] = defaultdict(dict)
    for row in src.execute(
        "SELECT person_id, web_link_type_code, url FROM person_web_links ORDER BY web_link_type_code, url"
    ).fetchall():
        links[int(row["person_id"])].setdefault(str(row["web_link_type_code"]), str(row["url"]))
    return links


def _load_degrees(src: sqlite3.Connection) -> dict[int, list[dict[str, Any]]]:
    degrees: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT person_id, degree_level_code, raw_institution_name, degree_title, start_year, end_year, source_system_code
        FROM person_degrees
        ORDER BY person_degree_id
        """
    ).fetchall():
        degrees[int(row["person_id"])].append(
            {
                "degree_level": row["degree_level_code"],
                "institution": row["raw_institution_name"],
                "title": row["degree_title"],
                "start_year": row["start_year"],
                "end_year": row["end_year"],
                "source": row["source_system_code"],
            }
        )
    return degrees


def _load_fundings(src: sqlite3.Connection) -> dict[int, list[dict[str, Any]]]:
    fundings: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT person_id, raw_title, raw_organization_name, start_year, end_year, source_system_code
        FROM person_fundings
        ORDER BY person_funding_id
        """
    ).fetchall():
        fundings[int(row["person_id"])].append(
            {
                "title": row["raw_title"],
                "organization": row["raw_organization_name"],
                "start_year": row["start_year"],
                "end_year": row["end_year"],
                "source": row["source_system_code"],
            }
        )
    return fundings


def _load_topics(src: sqlite3.Connection) -> dict[int, list[dict[str, Any]]]:
    topics: dict[int, list[dict[str, Any]]] = defaultdict(list)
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
        topics[int(row["person_id"])].append(
            {
                "display_name": row["display_name"],
                "field": {"display_name": row["field_name"]} if row["field_name"] else None,
                "domain": {"display_name": row["domain_name"]} if row["domain_name"] else None,
                "count": row["work_count"],
                "is_primary": bool(row["is_primary"]),
            }
        )
    return topics


def _load_latest_metrics(src: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    latest: dict[int, sqlite3.Row] = {}
    for row in src.execute(
        """
        SELECT person_id, works_count, cited_by_count, awards_count, h_index, i10_index, two_year_mean_citedness_milli
        FROM person_metric_snapshots
        ORDER BY observed_date DESC
        """
    ).fetchall():
        latest.setdefault(int(row["person_id"]), row)
    return latest


def _load_affiliations(src: sqlite3.Connection) -> dict[int, list[sqlite3.Row]]:
    return group_rows_by(
        src.execute(
            """
            SELECT a.person_id, a.affiliation_role_code, o.organization_code
            FROM affiliations a
            LEFT JOIN organizations o ON o.organization_id = a.organization_id
            """
        ).fetchall(),
        "person_id",
    )


def _load_canonical_names(src: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    return {
        int(row["entity_id"]): row
        for row in src.execute(
            "SELECT entity_id, raw_name, normalized_name, source_system_code FROM name_variants WHERE is_canonical = 1"
        ).fetchall()
    }


def _load_person_lookups(src: sqlite3.Connection) -> _PersonLookups:
    return _PersonLookups(
        external_ids=_load_external_ids(src),
        web_links=_load_web_links(src),
        degrees=_load_degrees(src),
        fundings=_load_fundings(src),
        topics=_load_topics(src),
        latest_metrics=_load_latest_metrics(src),
        affiliations=_load_affiliations(src),
        canonical_names=_load_canonical_names(src),
    )


def _find_fea_department_code(affiliations: list[sqlite3.Row]) -> str | None:
    """Pick the FEA organization code, preferring a specific department over the bare `usp.fea`."""
    department_code: str | None = None
    for affiliation in affiliations:
        organization_code = str(affiliation["organization_code"] or "")
        if organization_code.startswith("usp.fea"):
            department_code = organization_code
            if organization_code != "usp.fea":
                break
    return department_code


def _find_role_category(non_employment_affiliations: list[sqlite3.Row]) -> str | None:
    for affiliation in non_employment_affiliations:
        if affiliation["affiliation_role_code"] != "student_representative":
            return affiliation_role_to_category(str(affiliation["affiliation_role_code"]))
    return None


def _summarize_career_items(items: list[dict[str, Any]], title_keys: tuple[str, ...], organization_key: str) -> str | None:
    return merge_consolidated_terms(
        None,
        [
            format_career_item(
                next((item[key] for key in title_keys if item.get(key)), None),
                item.get(organization_key),
                item.get("start_year"),
                item.get("end_year"),
            )
            for item in items
        ],
    )


def _metric_columns(metrics: sqlite3.Row | None) -> tuple[Any, ...]:
    if metrics is None:
        return (None,) * 6
    milli_citedness = metrics["two_year_mean_citedness_milli"]
    return (
        metrics["works_count"],
        metrics["cited_by_count"],
        metrics["awards_count"],
        metrics["h_index"],
        metrics["i10_index"],
        round(int(milli_citedness) / 1000.0, 3) if milli_citedness is not None else None,
    )


def _insert_person(
    dst: sqlite3.Connection,
    person: sqlite3.Row,
    lookups: _PersonLookups,
    claimed: _ClaimedPersonIds,
) -> None:
    person_id = int(person["person_id"])
    canonical = lookups.canonical_names.get(person_id)
    full_name = str(canonical["raw_name"]) if canonical else f"Person {person_id}"
    normalized_name = str(canonical["normalized_name"]) if canonical else normalize_name(full_name)
    discovery_source = str(canonical["source_system_code"]) if canonical else "fea_portal"

    affiliations = lookups.affiliations.get(person_id, [])
    non_employment = [a for a in affiliations if a["affiliation_role_code"] != "employment"]
    is_external_author_only = discovery_source in ("teses_usp", "capes", "bdta_usp") and not non_employment
    is_student_representative = any(a["affiliation_role_code"] == "student_representative" for a in affiliations)
    department_code = _find_fea_department_code(affiliations)
    department_label = organization_code_to_department_label(department_code) if department_code else None

    external_ids = lookups.external_ids.get(person_id, [])
    first_ids = first_id_per_provider(external_ids)
    orcid = claim_unique_id(first_ids.get("orcid"), claimed.orcids)
    openalex_id = claim_unique_id(first_ids.get("openalex_author"), claimed.openalex_ids)
    lattes_id = claim_unique_id(first_ids.get("lattes"), claimed.lattes_ids)

    best_match_bps = max((int(r["match_confidence_bps"]) for r in external_ids), default=3500)
    link_columns = consolidate_person_links(lookups.web_links.get(person_id, {}))
    primary_topic, primary_field, primary_domain, topics_summary = summarize_openalex_topics(
        lookups.topics.get(person_id, [])
    )
    educations_summary = _summarize_career_items(
        lookups.degrees.get(person_id, []), ("title", "degree_level"), "institution"
    )
    fundings_summary = _summarize_career_items(
        lookups.fundings.get(person_id, []), ("title",), "organization"
    )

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
            person_id,
            full_name,
            normalized_name,
            0 if is_external_author_only else 1,
            1 if is_student_representative else 0,
            department_label,
            department_code,
            _find_role_category(non_employment),
            person["academic_title"],
            person["email"],
            person["phone"],
            person["biography"],
            orcid,
            openalex_id,
            lattes_id,
            link_columns.get("profile_url"),
            link_columns.get("lattes_url"),
            link_columns.get("photo_url"),
            link_columns.get("website_url"),
            link_columns.get("google_scholar_url"),
            link_columns.get("repec_url"),
            link_columns.get("linkedin_url"),
            primary_topic,
            primary_field,
            primary_domain,
            topics_summary,
            educations_summary,
            fundings_summary,
            *_metric_columns(lookups.latest_metrics.get(person_id)),
            bps_to_score(best_match_bps),
            discovery_source,
            person["created_at"],
            person["updated_at"],
        ),
    )


def _copy_person_aliases(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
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


def _copy_person_affiliations(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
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


def _copy_person_yearly_metrics(src: sqlite3.Connection, dst: sqlite3.Connection) -> None:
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


def migrate_persons(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> int:
    lookups = _load_person_lookups(src)
    persons = src.execute(
        """
        SELECT p.person_id, p.email, p.phone, p.academic_title, p.biography, p.updated_at, e.created_at
        FROM persons p
        JOIN entities e ON e.entity_id = p.person_id
        ORDER BY p.person_id
        """
    ).fetchall()

    claimed = _ClaimedPersonIds(orcids=set(), openalex_ids=set(), lattes_ids=set())
    for person in persons:
        _insert_person(dst, person, lookups, claimed)

    _copy_person_aliases(src, dst)
    _copy_person_affiliations(src, dst)
    _copy_person_yearly_metrics(src, dst)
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
