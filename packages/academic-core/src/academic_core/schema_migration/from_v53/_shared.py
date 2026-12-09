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


def group_rows_by(rows: list[sqlite3.Row], key_column: str) -> dict[int, list[sqlite3.Row]]:
    """Group rows by an integer key column, preserving row order within each group."""
    grouped: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        grouped[int(row[key_column])].append(row)
    return grouped


def first_id_per_provider(rows: list[sqlite3.Row]) -> dict[str, str]:
    """Return the highest-ranked external id of each provider (rows arrive best-first)."""
    first_ids: dict[str, str] = {}
    for row in rows:
        first_ids.setdefault(str(row["provider_code"]), str(row["external_id"]))
    return first_ids


def claim_unique_id(value: str | None, already_claimed: set[str]) -> str | None:
    """Return `value` the first time it is seen; None for blanks and repeats.

    Unique columns in the target schema can hold an id for one record only, so a
    later record that carries the same id must leave the column empty.
    """
    if not value or value in already_claimed:
        return None
    already_claimed.add(value)
    return value


def bps_to_score(basis_points: int) -> float:
    """Convert basis points to a score clamped to [-1, 1] with four decimals."""
    return round(max(-1.0, min(1.0, basis_points / 10000.0)), 4)
