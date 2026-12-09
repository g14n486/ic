"""Helpers shared by the v53 migration steps."""

from __future__ import annotations

import sqlite3
from collections import defaultdict


def split_primary_and_extras(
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
