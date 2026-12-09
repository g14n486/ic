"""Homonym-safe person resolution, deterministic work/venue deduplication, and person merges."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher

from .config import FacultyOverrides
from .db import utc_now_iso
from .domain_mappings import organization_code_to_department_label
from .provenance import (
    PERSON_LINK_COLUMNS,
    merge_consolidated_terms,
    record_source_evidence,
)
from .text import (
    clean_text,
    extract_years,
    names_match_compatible,
    normalize_ascii,
    normalize_external_id,
    normalize_issn,
    normalize_name,
    significant_name_tokens,
    strip_academic_titles,
)


@dataclass(slots=True)
class PersonResolutionOutcome:
    """Result of resolving a person mention against `persons` and `person_aliases`."""

    person_id: int | None
    match_method: str | None
    match_confidence: float
    created_new: bool = False


class PersonResolutionCache:
    """In-memory write-through index over `persons`, `person_aliases`, and `person_affiliations`."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.by_orcid: dict[str, int] = {}
        self.by_openalex: dict[str, int] = {}
        self.by_lattes: dict[str, int] = {}
        self.by_extra_id: dict[tuple[str, str], int] = {}
        self.by_norm_alias: dict[str, list[int]] = defaultdict(list)
        self.all_aliases: list[tuple[int, str, str]] = []
        self.known_aliases: set[tuple[int, str]] = set()
        self.person_departments: dict[int, set[str]] = defaultdict(set)
        self.person_years: dict[int, list[int]] = defaultdict(list)
        self.reload(conn)

    def reload(self, conn: sqlite3.Connection) -> None:
        self.by_orcid.clear()
        self.by_openalex.clear()
        self.by_lattes.clear()
        self.by_extra_id.clear()
        self.by_norm_alias.clear()
        self.all_aliases.clear()
        self.known_aliases.clear()
        self.person_departments.clear()
        self.person_years.clear()

        for row in conn.execute(
            "SELECT person_id, department_code, orcid, openalex_id, lattes_id FROM persons"
        ).fetchall():
            pid = int(row["person_id"])
            if row["department_code"]:
                self.person_departments[pid].add(str(row["department_code"]))
            if row["orcid"]:
                self.by_orcid[str(row["orcid"])] = pid
            if row["openalex_id"]:
                self.by_openalex[str(row["openalex_id"])] = pid
            if row["lattes_id"]:
                self.by_lattes[str(row["lattes_id"])] = pid

        for row in conn.execute(
            """
            SELECT subject_id, id_provider, external_id
            FROM source_records
            WHERE subject_type = 'person'
              AND id_provider IS NOT NULL
              AND external_id IS NOT NULL
            """
        ).fetchall():
            self.by_extra_id[(str(row["id_provider"]), str(row["external_id"]))] = int(row["subject_id"])

        for row in conn.execute(
            "SELECT person_id, raw_name, normalized_name FROM person_aliases"
        ).fetchall():
            pid = int(row["person_id"])
            raw_n = str(row["raw_name"])
            norm_n = str(row["normalized_name"])
            self.record_alias(pid, raw_n, norm_n)

        for row in conn.execute(
            "SELECT person_id, department_code, start_date, end_date FROM person_affiliations"
        ).fetchall():
            pid = int(row["person_id"])
            dept = str(row["department_code"]) if row["department_code"] else None
            self.record_affiliation(
                pid,
                dept,
                start_year=int(str(row["start_date"])[:4]) if row["start_date"] else None,
                end_year=int(str(row["end_date"])[:4]) if row["end_date"] else None,
            )

    def record_alias(self, person_id: int, raw_name: str, normalized_name: str) -> None:
        key = (person_id, normalized_name)
        if key in self.known_aliases:
            return
        self.known_aliases.add(key)
        if person_id not in self.by_norm_alias[normalized_name]:
            self.by_norm_alias[normalized_name].append(person_id)
        self.all_aliases.append((person_id, raw_name, normalized_name))

    def record_affiliation(
        self,
        person_id: int,
        department_code: str | None,
        *,
        start_year: int | None = None,
        end_year: int | None = None,
    ) -> None:
        if department_code:
            self.person_departments[person_id].add(department_code)
        for yr in (start_year, end_year):
            if yr is not None and yr not in self.person_years[person_id]:
                self.person_years[person_id].append(yr)

    def find_by_external_id(self, provider_code: str, external_id: str) -> int | None:
        if provider_code == "orcid" and external_id in self.by_orcid:
            return self.by_orcid[external_id]
        if provider_code == "openalex_author" and external_id in self.by_openalex:
            return self.by_openalex[external_id]
        if provider_code == "lattes" and external_id in self.by_lattes:
            return self.by_lattes[external_id]
        return self.by_extra_id.get((provider_code, external_id))


def add_person_alias(
    conn: sqlite3.Connection,
    *,
    person_id: int,
    raw_name: str,
    source_system: str,
    alias_kind: str = "source_spelling",
    normalized_name: str | None = None,
    cache: PersonResolutionCache | None = None,
) -> None:
    """Insert a non-canonical or override alias into `person_aliases` idempotently."""
    cleaned = clean_text(raw_name)
    norm = normalized_name or normalize_name(cleaned)
    if not cleaned or not norm:
        return
    if cache is not None and (person_id, norm) in cache.known_aliases:
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO person_aliases (person_id, raw_name, normalized_name, alias_kind, source_system)
        VALUES (?, ?, ?, ?, ?)
        """,
        (person_id, cleaned, norm, alias_kind, source_system),
    )
    if cache is not None:
        cache.record_alias(person_id, cleaned, norm)


_PERSON_ID_COLUMN_MAP: dict[str, str] = {
    "orcid": "orcid",
    "openalex_author": "openalex_id",
    "lattes": "lattes_id",
}


def _find_person_by_external_id(
    conn: sqlite3.Connection,
    provider_code: str,
    norm_id: str,
    *,
    cache: PersonResolutionCache | None = None,
) -> int | None:
    if cache is not None:
        return cache.find_by_external_id(provider_code, norm_id)

    col = _PERSON_ID_COLUMN_MAP.get(provider_code)
    if col is None:
        return None
    row = conn.execute(f"SELECT person_id FROM persons WHERE {col} = ?", (norm_id,)).fetchone()
    if row:
        return int(row[0])
    extra_row = conn.execute(
        """
        SELECT subject_id
        FROM source_records
        WHERE subject_type = 'person'
          AND id_provider = ?
          AND external_id = ?
        LIMIT 1
        """,
        (provider_code, norm_id),
    ).fetchone()
    return int(extra_row[0]) if extra_row else None


def assign_person_external_id(
    conn: sqlite3.Connection,
    *,
    person_id: int,
    provider_code: str,
    raw_value: str | None,
    source_system: str,
    now_iso: str,
    cache: PersonResolutionCache | None = None,
) -> str | None:
    """Persist a normalized external identifier onto `persons` and `source_records`."""
    norm_id = normalize_external_id(provider_code, raw_value)
    if not norm_id:
        return None
    col = _PERSON_ID_COLUMN_MAP.get(provider_code)
    if col is None:
        return None

    owner_id = _find_person_by_external_id(conn, provider_code, norm_id, cache=cache)
    if owner_id is not None and owner_id != person_id:
        return norm_id

    row = conn.execute(
        f"SELECT {col} FROM persons WHERE person_id = ?",
        (person_id,),
    ).fetchone()
    if not row:
        return None

    current_val = row[col]
    if current_val is None:
        conn.execute(
            f"UPDATE persons SET {col} = ?, updated_at = ? WHERE person_id = ?",
            (norm_id, now_iso, person_id),
        )
        if cache is not None:
            if col == "orcid":
                cache.by_orcid[norm_id] = person_id
            elif col == "openalex_id":
                cache.by_openalex[norm_id] = person_id
            elif col == "lattes_id":
                cache.by_lattes[norm_id] = person_id
    elif str(current_val) != norm_id and cache is not None:
        cache.by_extra_id[(provider_code, norm_id)] = person_id

    record_source_evidence(
        conn,
        subject_type="person",
        subject_id=person_id,
        source_system=source_system,
        source_key=f"{provider_code}:{norm_id}",
        id_provider=provider_code,
        external_id=norm_id,
        now_iso=now_iso,
    )
    return norm_id


class PersonResolver:
    """Homonym-safe 3-step person resolver (external ID -> alias+context -> fuzzy+context)."""

    def __init__(
        self,
        *,
        fuzzy_threshold: float = 0.85,
        runner_up_margin: float = 0.10,
        year_window: int = 10,
    ) -> None:
        self.fuzzy_threshold = fuzzy_threshold
        self.runner_up_margin = runner_up_margin
        self.year_window = year_window
        self._active_caches: dict[int, PersonResolutionCache] = {}

    def current_cache(self, conn: sqlite3.Connection) -> PersonResolutionCache | None:
        return self._active_caches.get(id(conn))

    @contextmanager
    def session(self, conn: sqlite3.Connection) -> Iterator[PersonResolutionCache]:
        """Activate an in-memory write-through resolution index for `conn`."""
        key = id(conn)
        existing = self._active_caches.get(key)
        if existing is not None:
            yield existing
            return
        cache = PersonResolutionCache(conn)
        self._active_caches[key] = cache
        try:
            yield cache
        finally:
            self._active_caches.pop(key, None)

    @staticmethod
    def _department_compatible(
        conn: sqlite3.Connection,
        person_id: int,
        department_code: str | None,
        *,
        cache: PersonResolutionCache | None = None,
    ) -> bool:
        if not department_code:
            return True
        if cache is not None:
            depts = cache.person_departments.get(person_id)
            if not depts:
                return False
            return department_code in depts or any(d.startswith(department_code) or department_code.startswith(d) for d in depts)
        row = conn.execute(
            """
            SELECT 1 FROM persons p
            WHERE p.person_id = ?
              AND (
                  p.department_code = ?
                  OR EXISTS (
                      SELECT 1 FROM person_affiliations pa
                      WHERE pa.person_id = p.person_id AND pa.department_code = ?
                  )
              )
            LIMIT 1
            """,
            (person_id, department_code, department_code),
        ).fetchone()
        return row is not None

    def _year_compatible(
        self,
        conn: sqlite3.Connection,
        person_id: int,
        context_year: int | None,
        *,
        cache: PersonResolutionCache | None = None,
    ) -> bool:
        if context_year is None:
            return True
        if cache is not None:
            years = cache.person_years.get(person_id, [])
        else:
            years = [
                yr
                for r in conn.execute(
                    "SELECT start_date, end_date FROM person_affiliations WHERE person_id = ?",
                    (person_id,),
                ).fetchall()
                for yr in extract_years(f"{r['start_date'] or ''} {r['end_date'] or ''}")
            ]
        if not years:
            return True
        return min(years) - self.year_window <= context_year <= max(years) + self.year_window

    def _filter_by_context(
        self,
        conn: sqlite3.Connection,
        candidate_ids: list[int],
        *,
        department_code: str | None,
        context_year: int | None,
        cache: PersonResolutionCache | None = None,
    ) -> list[int]:
        if len(candidate_ids) <= 1 and not department_code:
            return candidate_ids
        filtered = [
            pid
            for pid in candidate_ids
            if self._department_compatible(conn, pid, department_code, cache=cache)
            and self._year_compatible(conn, pid, context_year, cache=cache)
        ]
        if filtered:
            return filtered
        if department_code:
            dept_only = [
                pid for pid in candidate_ids if self._department_compatible(conn, pid, department_code, cache=cache)
            ]
            if dept_only:
                return dept_only
            return []
        return candidate_ids

    def resolve_person(
        self,
        conn: sqlite3.Connection,
        *,
        raw_name: str,
        source_system: str,
        orcid: str | None = None,
        openalex_id: str | None = None,
        lattes_id: str | None = None,
        department_code: str | None = None,
        context_year: int | None = None,
        allow_create: bool = True,
        is_fea_faculty: bool = True,
        academic_title: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        biography: str | None = None,
        consistency_score: float = 0.85,
        overrides: FacultyOverrides | None = None,
        now_iso: str | None = None,
    ) -> PersonResolutionOutcome:
        """Resolve an author/faculty mention to `person_id` or optionally create a new `persons` row."""
        now = now_iso or utc_now_iso()
        cache = self.current_cache(conn)
        cleaned = strip_academic_titles(raw_name) or clean_text(raw_name)
        norm = overrides.canonicalize_name(cleaned) if overrides else normalize_name(cleaned)

        # 1. Exact external identifier match
        for prov, raw_ext in (
            ("orcid", orcid),
            ("openalex_author", openalex_id),
            ("lattes", lattes_id),
        ):
            if norm_ext := normalize_external_id(prov, raw_ext):
                matched_id = _find_person_by_external_id(conn, prov, norm_ext, cache=cache)
                if matched_id is not None:
                    add_person_alias(
                        conn,
                        person_id=matched_id,
                        raw_name=cleaned,
                        normalized_name=norm,
                        source_system=source_system,
                        cache=cache,
                    )
                    return PersonResolutionOutcome(matched_id, "exact_external_id", 0.98)

        if not cleaned or not norm:
            return PersonResolutionOutcome(None, None, 0.0)

        # 2. Exact normalized alias + context
        if cache is not None:
            exact_ids = list(dict.fromkeys(cache.by_norm_alias.get(norm, [])))
        else:
            exact_ids = [
                int(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT person_id FROM person_aliases WHERE normalized_name = ?",
                    (norm,),
                ).fetchall()
            ]
        contextual_ids = self._filter_by_context(
            conn,
            exact_ids,
            department_code=department_code,
            context_year=context_year,
            cache=cache,
        )
        if len(contextual_ids) == 1:
            pid = contextual_ids[0]
            add_person_alias(
                conn,
                person_id=pid,
                raw_name=cleaned,
                normalized_name=norm,
                source_system=source_system,
                cache=cache,
            )
            return PersonResolutionOutcome(pid, "exact_name_context", 0.95)
        if len(contextual_ids) > 1:
            return PersonResolutionOutcome(None, None, 0.0)

        # 3. Conservative fuzzy match + context
        fuzzy_match = self._resolve_fuzzy(
            conn,
            cleaned=cleaned,
            norm=norm,
            department_code=department_code,
            context_year=context_year,
            cache=cache,
        )
        if fuzzy_match is not None:
            pid, sim = fuzzy_match
            add_person_alias(
                conn,
                person_id=pid,
                raw_name=cleaned,
                normalized_name=norm,
                source_system=source_system,
                cache=cache,
            )
            return PersonResolutionOutcome(pid, "fuzzy_name_context", sim)

        if not allow_create:
            return PersonResolutionOutcome(None, None, 0.0)

        # 4. Create new person row with canonical alias and source record
        pid = self._create_person(
            conn,
            full_name=cleaned,
            normalized_name=norm,
            source_system=source_system,
            is_fea_faculty=is_fea_faculty,
            department_code=department_code,
            academic_title=academic_title,
            email=email,
            phone=phone,
            biography=biography,
            consistency_score=consistency_score,
            now_iso=now,
            cache=cache,
        )
        for prov, raw_ext in (
            ("orcid", orcid),
            ("openalex_author", openalex_id),
            ("lattes", lattes_id),
        ):
            if raw_ext:
                assign_person_external_id(
                    conn,
                    person_id=pid,
                    provider_code=prov,
                    raw_value=raw_ext,
                    source_system=source_system,
                    now_iso=now,
                    cache=cache,
                )
        return PersonResolutionOutcome(pid, "source_asserted", 0.95, created_new=True)

    def _resolve_fuzzy(
        self,
        conn: sqlite3.Connection,
        *,
        cleaned: str,
        norm: str,
        department_code: str | None,
        context_year: int | None,
        cache: PersonResolutionCache | None = None,
    ) -> tuple[int, float] | None:
        toks = significant_name_tokens(cleaned)
        if not toks:
            return None
        first_tok = toks[0]

        if cache is not None:
            raw_candidates = [
                (pid, raw_n, norm_n)
                for pid, raw_n, norm_n in cache.all_aliases
                if norm_n.startswith(first_tok)
            ]
        else:
            raw_candidates = [
                (int(r["person_id"]), str(r["raw_name"]), str(r["normalized_name"]))
                for r in conn.execute(
                    "SELECT person_id, raw_name, normalized_name FROM person_aliases WHERE normalized_name LIKE ?",
                    (f"{first_tok}%",),
                ).fetchall()
            ]

        best_by_person: dict[int, float] = {}
        for pid, raw_cand, norm_cand in raw_candidates:
            if not names_match_compatible(cleaned, raw_cand):
                continue
            sim = SequenceMatcher(None, norm, norm_cand).ratio()
            if pid not in best_by_person or sim > best_by_person[pid]:
                best_by_person[pid] = sim

        if not best_by_person:
            return None
        allowed = set(
            self._filter_by_context(
                conn,
                list(best_by_person.keys()),
                department_code=department_code,
                context_year=context_year,
                cache=cache,
            )
        )
        scored = sorted(
            ((pid, sim) for pid, sim in best_by_person.items() if pid in allowed),
            key=lambda item: (-item[1], item[0]),
        )
        if not scored:
            return None
        top_pid, top_sim = scored[0]
        runner_up_sim = scored[1][1] if len(scored) > 1 else 0.0
        if top_sim >= self.fuzzy_threshold and (top_sim - runner_up_sim) >= self.runner_up_margin:
            return top_pid, round(top_sim, 4)
        return None

    def _create_person(
        self,
        conn: sqlite3.Connection,
        *,
        full_name: str,
        normalized_name: str,
        source_system: str,
        is_fea_faculty: bool,
        department_code: str | None,
        academic_title: str | None,
        email: str | None,
        phone: str | None,
        biography: str | None,
        consistency_score: float,
        now_iso: str,
        cache: PersonResolutionCache | None = None,
    ) -> int:
        clean_email = clean_text(email) or None
        if clean_email and (" " in clean_email or "@" not in clean_email or "." not in clean_email.split("@", 1)[-1]):
            clean_email = None
        dept_label = organization_code_to_department_label(department_code) if department_code else None
        cur = conn.execute(
            """
            INSERT INTO persons (
                full_name, normalized_name, is_fea_faculty, department, department_code,
                academic_title, email, phone, biography, consistency_score,
                discovery_source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                full_name,
                normalized_name,
                1 if is_fea_faculty else 0,
                dept_label,
                department_code,
                clean_text(academic_title) or None,
                clean_email,
                clean_text(phone) or None,
                clean_text(biography) or None,
                max(-1.0, min(1.0, float(consistency_score))),
                source_system,
                now_iso,
                now_iso,
            ),
        )
        person_id = int(cur.lastrowid or 0)
        add_person_alias(
            conn,
            person_id=person_id,
            raw_name=full_name,
            normalized_name=normalized_name,
            alias_kind="canonical",
            source_system=source_system,
            cache=cache,
        )
        if cache is not None and department_code:
            cache.record_affiliation(person_id, department_code)
        record_source_evidence(
            conn,
            subject_type="person",
            subject_id=person_id,
            source_system=source_system,
            source_key=f"person:{normalized_name}:{person_id}",
            raw_label=full_name,
            detail=department_code,
            now_iso=now_iso,
        )
        return person_id


def seed_overrides_into_db(
    conn: sqlite3.Connection,
    overrides: FacultyOverrides,
    *,
    now_iso: str | None = None,
) -> None:
    """Apply curated `faculty_overrides.toml` aliases and deterministic pins to matching `persons`."""
    now = now_iso or utc_now_iso()
    for alias_norm, canon_norm in overrides.aliases.items():
        row = conn.execute(
            "SELECT person_id FROM person_aliases WHERE normalized_name = ? LIMIT 1",
            (canon_norm,),
        ).fetchone()
        if row:
            add_person_alias(
                conn,
                person_id=int(row[0]),
                raw_name=alias_norm,
                normalized_name=alias_norm,
                alias_kind="alias_override",
                source_system="manual",
            )
    for norm_name, pin in overrides.pins.items():
        row = conn.execute(
            "SELECT person_id FROM person_aliases WHERE normalized_name = ? LIMIT 1",
            (norm_name,),
        ).fetchone()
        if not row:
            continue
        pid = int(row[0])
        if pin.get("orcid_url"):
            assign_person_external_id(
                conn,
                person_id=pid,
                provider_code="orcid",
                raw_value=pin["orcid_url"],
                source_system="manual",
                now_iso=now,
            )
        if pin.get("openalex_id"):
            assign_person_external_id(
                conn,
                person_id=pid,
                provider_code="openalex_author",
                raw_value=pin["openalex_id"],
                source_system="manual",
                now_iso=now,
            )


def merge_persons(
    conn: sqlite3.Connection,
    source_person_id: int,
    target_person_id: int,
    *,
    now_iso: str | None = None,
) -> None:
    """Merge duplicate person `source_person_id` into canonical `target_person_id` cleanly."""
    if source_person_id == target_person_id:
        return
    src = conn.execute("SELECT * FROM persons WHERE person_id = ?", (source_person_id,)).fetchone()
    tgt = conn.execute("SELECT * FROM persons WHERE person_id = ?", (target_person_id,)).fetchone()
    if not src or not tgt:
        return
    now = now_iso or utc_now_iso()

    conn.execute("UPDATE OR IGNORE person_aliases SET person_id = ? WHERE person_id = ?", (target_person_id, source_person_id))
    conn.execute("DELETE FROM person_aliases WHERE person_id = ?", (source_person_id,))

    conn.execute("UPDATE OR IGNORE person_affiliations SET person_id = ? WHERE person_id = ?", (target_person_id, source_person_id))
    conn.execute("DELETE FROM person_affiliations WHERE person_id = ?", (source_person_id,))

    conn.execute("UPDATE OR IGNORE person_yearly_metrics SET person_id = ? WHERE person_id = ?", (target_person_id, source_person_id))
    conn.execute("DELETE FROM person_yearly_metrics WHERE person_id = ?", (source_person_id,))

    conn.execute("UPDATE OR IGNORE work_contributions SET person_id = ? WHERE person_id = ?", (target_person_id, source_person_id))
    conn.execute("DELETE FROM work_contributions WHERE person_id = ?", (source_person_id,))

    conn.execute("UPDATE OR IGNORE course_instructors SET person_id = ? WHERE person_id = ?", (target_person_id, source_person_id))
    conn.execute("DELETE FROM course_instructors WHERE person_id = ?", (source_person_id,))

    conn.execute(
        "UPDATE source_records SET subject_id = ? WHERE subject_type = 'person' AND subject_id = ?",
        (target_person_id, source_person_id),
    )
    conn.execute(
        "UPDATE OR IGNORE collection_tasks SET subject_id = ? WHERE subject_type = 'person' AND subject_id = ?",
        (target_person_id, source_person_id),
    )
    conn.execute(
        "DELETE FROM collection_tasks WHERE subject_type = 'person' AND subject_id = ?",
        (source_person_id,),
    )

    merged_topics = merge_consolidated_terms(tgt["topics_summary"], [src["topics_summary"]])
    merged_educations = merge_consolidated_terms(tgt["educations_summary"], [src["educations_summary"]])
    merged_fundings = merge_consolidated_terms(tgt["fundings_summary"], [src["fundings_summary"]])
    merged_links = [tgt[col] or src[col] for col in PERSON_LINK_COLUMNS]

    for prov_code, col_name in _PERSON_ID_COLUMN_MAP.items():
        if src[col_name] and tgt[col_name] and src[col_name] != tgt[col_name]:
            record_source_evidence(
                conn,
                subject_type="person",
                subject_id=target_person_id,
                source_system=str(src["discovery_source"] or "merge"),
                source_key=f"{prov_code}:{src[col_name]}",
                id_provider=prov_code,
                external_id=str(src[col_name]),
                now_iso=now,
            )

    conn.execute(
        """
        UPDATE persons SET
            is_fea_faculty = MAX(is_fea_faculty, ?),
            is_student_representative = MAX(is_student_representative, ?),
            department = COALESCE(department, ?),
            department_code = COALESCE(department_code, ?),
            role_category = COALESCE(role_category, ?),
            academic_title = COALESCE(academic_title, ?),
            email = COALESCE(email, ?),
            phone = COALESCE(phone, ?),
            biography = COALESCE(biography, ?),
            orcid = COALESCE(orcid, ?),
            openalex_id = COALESCE(openalex_id, ?),
            lattes_id = COALESCE(lattes_id, ?),
            profile_url = ?,
            lattes_url = ?,
            photo_url = ?,
            website_url = ?,
            google_scholar_url = ?,
            repec_url = ?,
            linkedin_url = ?,
            primary_topic = COALESCE(primary_topic, ?),
            primary_field = COALESCE(primary_field, ?),
            primary_domain = COALESCE(primary_domain, ?),
            topics_summary = ?,
            educations_summary = ?,
            fundings_summary = ?,
            works_count = COALESCE(works_count, ?),
            cited_by_count = COALESCE(cited_by_count, ?),
            awards_count = COALESCE(awards_count, ?),
            h_index = COALESCE(h_index, ?),
            i10_index = COALESCE(i10_index, ?),
            two_year_mean_citedness = COALESCE(two_year_mean_citedness, ?),
            consistency_score = MAX(consistency_score, ?),
            updated_at = ?
        WHERE person_id = ?
        """,
        (
            src["is_fea_faculty"],
            src["is_student_representative"],
            src["department"],
            src["department_code"],
            src["role_category"],
            src["academic_title"],
            src["email"],
            src["phone"],
            src["biography"],
            src["orcid"],
            src["openalex_id"],
            src["lattes_id"],
            *merged_links,
            src["primary_topic"],
            src["primary_field"],
            src["primary_domain"],
            merged_topics,
            merged_educations,
            merged_fundings,
            src["works_count"],
            src["cited_by_count"],
            src["awards_count"],
            src["h_index"],
            src["i10_index"],
            src["two_year_mean_citedness"],
            src["consistency_score"],
            now,
            target_person_id,
        ),
    )
    conn.execute("DELETE FROM persons WHERE person_id = ?", (source_person_id,))


def resolve_or_create_venue(
    conn: sqlite3.Connection,
    *,
    venue_name: str | None,
    issn: str | None = None,
    openalex_id: str | None = None,
    venue_type: str = "other",
    publisher_name: str | None = None,
    source_system: str = "openalex",
    now_iso: str | None = None,
) -> int | None:
    """Deterministically resolve or create a `venues` row by ISSN, OpenAlex ID, or normalized name."""
    cleaned_name = clean_text(venue_name)
    norm_name = normalize_ascii(cleaned_name)
    norm_issn = normalize_issn(issn)
    norm_oa = normalize_external_id("openalex_source", openalex_id)
    now = now_iso or utc_now_iso()

    venue_id: int | None = None
    if norm_issn:
        row = conn.execute(
            "SELECT venue_id FROM venues WHERE issn = ? OR eissn = ? LIMIT 1",
            (norm_issn, norm_issn),
        ).fetchone()
        if not row:
            row = conn.execute(
                """
                SELECT subject_id
                FROM source_records
                WHERE subject_type = 'venue' AND id_provider = 'issn' AND external_id = ?
                LIMIT 1
                """,
                (norm_issn,),
            ).fetchone()
        if row:
            venue_id = int(row[0])
    if venue_id is None and norm_oa:
        row = conn.execute("SELECT venue_id FROM venues WHERE openalex_id = ?", (norm_oa,)).fetchone()
        if row:
            venue_id = int(row[0])
    if venue_id is None and norm_name:
        row = conn.execute("SELECT venue_id FROM venues WHERE normalized_name = ? LIMIT 1", (norm_name,)).fetchone()
        if row:
            venue_id = int(row[0])

    if venue_id is None:
        if not cleaned_name or not norm_name:
            return None
        cur = conn.execute(
            """
            INSERT INTO venues (
                name, normalized_name, venue_type, issn, openalex_id,
                publisher_name, discovery_source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cleaned_name,
                norm_name,
                venue_type,
                norm_issn,
                norm_oa,
                clean_text(publisher_name) or None,
                source_system,
                now,
            ),
        )
        venue_id = int(cur.lastrowid or 0)
    else:
        existing = conn.execute("SELECT * FROM venues WHERE venue_id = ?", (venue_id,)).fetchone()
        if existing:
            new_issn = existing["issn"]
            new_eissn = existing["eissn"]
            if norm_issn:
                if not new_issn:
                    new_issn = norm_issn
                elif new_issn != norm_issn and not new_eissn:
                    new_eissn = norm_issn
            new_oa = existing["openalex_id"] or norm_oa
            new_pub = existing["publisher_name"] or (clean_text(publisher_name) or None)
            conn.execute(
                """
                UPDATE venues SET
                    issn = ?,
                    eissn = ?,
                    openalex_id = ?,
                    publisher_name = ?,
                    updated_at = ?
                WHERE venue_id = ?
                """,
                (new_issn, new_eissn, new_oa, new_pub, now, venue_id),
            )

    if norm_issn:
        record_source_evidence(
            conn,
            subject_type="venue",
            subject_id=venue_id,
            source_system=source_system,
            source_key=f"issn:{norm_issn}",
            raw_label=cleaned_name or norm_issn,
            id_provider="issn",
            external_id=norm_issn,
            now_iso=now,
        )
    return venue_id


def find_existing_work_id(
    conn: sqlite3.Connection,
    *,
    openalex_id: str | None = None,
    doi: str | None = None,
    source_system: str | None = None,
    source_key: str | None = None,
    normalized_title: str | None = None,
    publication_year: int | None = None,
) -> int | None:
    """Find an existing `works.work_id` by OpenAlex ID, DOI, source record key, or `(title, year)`."""
    if openalex_id:
        row = conn.execute("SELECT work_id FROM works WHERE openalex_id = ?", (openalex_id,)).fetchone()
        if row:
            return int(row[0])
        row = conn.execute(
            """
            SELECT subject_id
            FROM source_records
            WHERE subject_type = 'work' AND id_provider = 'openalex_work' AND external_id = ?
            LIMIT 1
            """,
            (openalex_id,),
        ).fetchone()
        if row:
            return int(row[0])
    if doi:
        row = conn.execute("SELECT work_id FROM works WHERE doi = ?", (doi,)).fetchone()
        if row:
            return int(row[0])
        row = conn.execute(
            """
            SELECT subject_id
            FROM source_records
            WHERE subject_type = 'work' AND id_provider = 'doi' AND external_id = ?
            LIMIT 1
            """,
            (doi,),
        ).fetchone()
        if row:
            return int(row[0])
    if source_system and source_key:
        row = conn.execute(
            "SELECT subject_id FROM source_records WHERE source_system = ? AND subject_type = 'work' AND source_key = ?",
            (source_system, source_key),
        ).fetchone()
        if row:
            return int(row[0])
    if normalized_title:
        row = conn.execute(
            """
            SELECT work_id FROM works
            WHERE normalized_title = ?
              AND (? IS NULL OR publication_year = ? OR publication_year IS NULL)
            LIMIT 1
            """,
            (normalized_title, publication_year, publication_year),
        ).fetchone()
        if row:
            return int(row[0])
    return None


__all__ = [
    "PersonResolutionCache",
    "PersonResolutionOutcome",
    "PersonResolver",
    "add_person_alias",
    "assign_person_external_id",
    "find_existing_work_id",
    "merge_persons",
    "resolve_or_create_venue",
    "seed_overrides_into_db",
]
