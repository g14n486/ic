"""v53 migration of venues."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any

from ...text import (
    normalize_ascii,
    normalize_issn,
)
from ._shared import split_primary_and_extras


def migrate_venues(src: sqlite3.Connection, dst: sqlite3.Connection, now: str) -> int:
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

        primary, extras, ext_sources = split_primary_and_extras(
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
