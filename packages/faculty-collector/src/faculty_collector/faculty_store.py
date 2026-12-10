"""Person, web-link, career-history, and student-entity persistence for Stage 1."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from academic_core.config import FacultyOverrides
from academic_core.db import sqlite_unit_of_work, utc_now_iso
from academic_core.domain_mappings import (
    map_category_to_affiliation_role,
    normalize_source_system_code,
    organization_code_to_department_label,
    resolve_fea_organization_code,
)
from academic_core.person_resolution import (
    PersonResolver,
    add_person_alias,
    assign_person_external_id,
    merge_persons,
)
from academic_core.provenance import (
    classify_person_link_column,
    consolidate_person_links,
    format_career_item,
    merge_consolidated_terms,
    record_source_evidence,
)
from academic_core.scoring import IdentityEvidence, compute_person_identity_score
from academic_core.text import (
    clean_text,
    expand_date_range,
    normalize_external_id,
    normalize_name,
    parse_date_range_iso,
    strip_academic_titles,
    summarize_openalex_topics,
    to_precision_date,
)

from .models import FacultyUpsert, HistoricalEntry


def _resolve_historical_dates(entry: HistoricalEntry) -> list[str]:
    if entry.date is not None and clean_text(entry.date):
        return [clean_text(entry.date)]
    start_s = entry.start_date
    end_s = entry.end_date
    if not start_s and entry.period_label:
        start_s, end_s = parse_date_range_iso(entry.period_label)
    if not start_s and entry.start_year is not None:
        start_s = f"{entry.start_year:04d}"
    if not end_s and entry.end_year is not None:
        end_s = f"{entry.end_year:04d}"
    return expand_date_range(start_s, end_s)


def _valid_email(raw: str | None) -> str | None:
    email = clean_text(raw) or None
    if email and (" " in email or "@" not in email or "." not in email.split("@", 1)[-1]):
        return None
    return email


def _split_career_entry(role_title: str, default_second: str) -> tuple[str | None, str]:
    parts = [p.strip() for p in role_title.split("—", 1)]
    if len(parts) == 2:
        return (parts[0] or None), (parts[1] or default_second)
    return None, (role_title or default_second)


class FacultyStore:
    """Manages `persons`, `person_aliases`, `person_affiliations`, and `person_yearly_metrics`."""

    def __init__(
        self,
        db_path: Path,
        overrides: FacultyOverrides,
        resolver: PersonResolver,
        *,
        on_mutate: Callable[[], None] | None = None,
    ) -> None:
        self.db_path = db_path
        self.overrides = overrides
        self.resolver = resolver
        self._on_mutate = on_mutate or (lambda: None)

    def _upsert_single_faculty(self, conn: sqlite3.Connection, record: FacultyUpsert, now: str) -> int:
        clean_full = strip_academic_titles(record.full_name)
        if not clean_full:
            raise ValueError(f"Invalid faculty name: {record.full_name!r}")

        er_cache = self.resolver.current_cache(conn)
        dept_code = resolve_fea_organization_code(record.departamento) if record.departamento else None
        lattes_id = normalize_external_id("lattes", record.lattes_url)
        if lattes_id and not (len(lattes_id) == 16 and lattes_id.isdigit()):
            lattes_id = None
        create_score = (
            max(-1.0, min(1.0, float(record.consistency_score)))
            if record.consistency_score is not None
            else compute_person_identity_score(
                IdentityEvidence(
                    strong_id_count=sum(bool(identifier) for identifier in (record.orcid_url, record.openalex_id, lattes_id)),
                    supporting_signals=0,
                    against_signals=0,
                )
            )
        )

        outcome = self.resolver.resolve_person(
            conn,
            raw_name=clean_full,
            source_system="fea_portal",
            orcid=record.orcid_url,
            openalex_id=record.openalex_id,
            lattes_id=lattes_id,
            department_code=dept_code,
            allow_create=True,
            is_fea_faculty=True,
            academic_title=record.titulacao,
            email=record.email,
            phone=record.telefone,
            biography=record.bio,
            consistency_score=create_score,
            overrides=self.overrides,
            now_iso=now,
        )
        person_id = int(outcome.person_id or 0)

        add_person_alias(
            conn,
            person_id=person_id,
            raw_name=clean_full,
            source_system="fea_portal",
            alias_kind="source_spelling",
            cache=er_cache,
        )
        for alt in record.display_name_alternatives or ():
            alt_clean = clean_text(alt)
            if alt_clean:
                add_person_alias(
                    conn,
                    person_id=person_id,
                    raw_name=alt_clean,
                    source_system="openalex",
                    alias_kind="display_alternative",
                    cache=er_cache,
                )

        existing = conn.execute("SELECT * FROM persons WHERE person_id = ?", (person_id,)).fetchone()
        assert existing is not None

        email = _valid_email(record.email)
        dept_label = clean_text(record.departamento) or (
            organization_code_to_department_label(dept_code) if dept_code else None
        )
        link_cols = consolidate_person_links(
            {
                "fea_profile": record.profile_url,
                "photo": record.foto_url,
                "website": record.website_url,
                "lattes": record.lattes_url,
                "google_scholar": record.google_scholar_url,
                "repec": record.repec_url,
            }
        )
        if record.topics:
            p_topic, p_field, p_domain, t_summary = summarize_openalex_topics(record.topics)
        else:
            p_topic = existing["primary_topic"]
            p_field = existing["primary_field"]
            p_domain = existing["primary_domain"]
            t_summary = existing["topics_summary"]

        educations_summary = (
            merge_consolidated_terms(
                existing["educations_summary"],
                [x.strip() for x in str(record.educations_summary).split(";") if x.strip()],
            )
            if record.educations_summary
            else existing["educations_summary"]
        )
        fundings_summary = (
            merge_consolidated_terms(
                existing["fundings_summary"],
                [x.strip() for x in str(record.fundings_summary).split(";") if x.strip()],
            )
            if record.fundings_summary
            else existing["fundings_summary"]
        )
        prof_url = clean_text(record.profile_url) or link_cols.get("profile_url")
        is_sr = 1 if record.is_student_representative else int(existing["is_student_representative"])
        role_cat = clean_text(record.categoria_principal) or existing["role_category"]

        if record.consistency_score is not None:
            consistency = max(-1.0, min(1.0, float(record.consistency_score)))
        else:
            # Collection never raises a stored score: only `audit-research rescore` weighs identity evidence.
            consistency = float(existing["consistency_score"])

        conn.execute(
            """
            UPDATE persons SET
                is_fea_faculty = 1,
                is_student_representative = ?,
                department = COALESCE(NULLIF(department, ''), ?),
                department_code = COALESCE(NULLIF(department_code, ''), ?),
                role_category = COALESCE(NULLIF(role_category, ''), ?),
                academic_title = COALESCE(NULLIF(academic_title, ''), ?),
                email = COALESCE(NULLIF(email, ''), ?),
                phone = COALESCE(NULLIF(phone, ''), ?),
                biography = COALESCE(NULLIF(biography, ''), ?),
                profile_url = COALESCE(NULLIF(profile_url, ''), ?),
                lattes_url = COALESCE(NULLIF(lattes_url, ''), ?),
                photo_url = COALESCE(NULLIF(photo_url, ''), ?),
                website_url = COALESCE(NULLIF(website_url, ''), ?),
                google_scholar_url = COALESCE(NULLIF(google_scholar_url, ''), ?),
                repec_url = COALESCE(NULLIF(repec_url, ''), ?),
                linkedin_url = COALESCE(NULLIF(linkedin_url, ''), ?),
                primary_topic = ?,
                primary_field = ?,
                primary_domain = ?,
                topics_summary = ?,
                educations_summary = ?,
                fundings_summary = ?,
                works_count = COALESCE(?, works_count),
                cited_by_count = COALESCE(?, cited_by_count),
                awards_count = COALESCE(?, awards_count),
                h_index = COALESCE(?, h_index),
                i10_index = COALESCE(?, i10_index),
                two_year_mean_citedness = COALESCE(?, two_year_mean_citedness),
                consistency_score = ?,
                updated_at = ?
            WHERE person_id = ?
            """,
            (
                is_sr,
                dept_label,
                dept_code,
                role_cat,
                clean_text(record.titulacao) or None,
                email,
                clean_text(record.telefone) or None,
                clean_text(record.bio) or None,
                prof_url,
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
                record.works_count_openalex,
                record.cited_by_count_openalex,
                record.awards_count,
                record.h_index,
                record.i10_index,
                record.two_yr_mean_citedness,
                consistency,
                now,
                person_id,
            ),
        )

        if record.orcid_url:
            assign_person_external_id(
                conn,
                person_id=person_id,
                provider_code="orcid",
                raw_value=record.orcid_url,
                source_system="orcid",
                now_iso=now,
                cache=er_cache,
            )
        if record.openalex_id:
            assign_person_external_id(
                conn,
                person_id=person_id,
                provider_code="openalex_author",
                raw_value=record.openalex_id,
                source_system="openalex",
                now_iso=now,
                cache=er_cache,
            )
        if lattes_id:
            assign_person_external_id(
                conn,
                person_id=person_id,
                provider_code="lattes",
                raw_value=lattes_id,
                source_system="fea_portal",
                now_iso=now,
                cache=er_cache,
            )

        self._record_faculty_affiliations(conn, person_id, record, dept_code, now, er_cache)
        self._on_mutate()
        return person_id

    def _record_faculty_affiliations(
        self,
        conn: sqlite3.Connection,
        person_id: int,
        record: FacultyUpsert,
        dept_code: str | None,
        now: str,
        er_cache: Any,
    ) -> None:
        if (
            record.departamento
            or record.categoria_principal
            or record.is_student_representative is not None
            or record.seen_year is not None
        ):
            eff_code = dept_code or "usp.fea"
            org_name = organization_code_to_department_label(eff_code) or "FEA-USP"
            aff_role = map_category_to_affiliation_role(
                record.categoria_principal,
                is_student_representative=record.is_student_representative,
            )
            s_date, _ = to_precision_date(record.seen_year)
            conn.execute(
                """
                INSERT OR IGNORE INTO person_affiliations (
                    person_id, department_code, organization_name, role_code, role_label,
                    start_date, source_system, source_url
                ) VALUES (?, ?, ?, ?, ?, ?, 'fea_portal', ?)
                """,
                (
                    person_id,
                    eff_code,
                    org_name,
                    aff_role,
                    clean_text(record.categoria_principal) or None,
                    s_date,
                    clean_text(record.profile_url) or None,
                ),
            )
            if er_cache is not None:
                er_cache.record_affiliation(person_id, eff_code, start_year=record.seen_year)
            record_source_evidence(
                conn,
                subject_type="person",
                subject_id=person_id,
                source_system="fea_portal",
                source_key=clean_text(record.profile_url) or f"fea:{normalize_name(record.full_name)}",
                source_url=record.profile_url,
                raw_label=record.full_name,
                detail=clean_text(record.departamento) or clean_text(record.categoria_principal) or None,
                now_iso=now,
            )

        if record.affiliations_summary:
            for raw_inst_part in str(record.affiliations_summary).split(";"):
                raw_inst = clean_text(raw_inst_part)
                if not raw_inst:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO person_affiliations (
                        person_id, organization_name, role_code, role_label, source_system
                    ) VALUES (?, ?, 'employment', ?, 'openalex')
                    """,
                    (person_id, raw_inst, raw_inst),
                )

    def upsert_faculty(self, record: FacultyUpsert, *, conn: sqlite3.Connection | None = None) -> int:
        """Resolve or create a person and update attributes, aliases, and affiliations."""
        now = utc_now_iso()
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            return self._upsert_single_faculty(active_conn, record, now)

    def upsert_faculty_batch(
        self,
        records: Sequence[FacultyUpsert],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[int]:
        """Persist a batch of faculty records in a single SQLite unit-of-work transaction."""
        if not records:
            return []
        now = utc_now_iso()
        with (
            sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn,
            self.resolver.session(active_conn),
        ):
            return [self._upsert_single_faculty(active_conn, rec, now) for rec in records]

    def merge_faculty_records(
        self,
        source_id: int,
        target_id: int,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Merge duplicate `persons` row `source_id` into canonical `target_id`."""
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            merge_persons(active_conn, source_id, target_id)
            if er_cache := self.resolver.current_cache(active_conn):
                er_cache.reload(active_conn)
            self._on_mutate()

    def add_link(
        self,
        faculty_id: int,
        link_type: str,
        url: str,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Attach a verified profile URL or ORCID/Lattes identifier to a person."""
        clean_url = clean_text(url)
        if not clean_url.startswith(("http://", "https://")):
            return
        now = utc_now_iso()
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            er_cache = self.resolver.current_cache(active_conn)
            if link_type == "orcid":
                if assign_person_external_id(
                    active_conn,
                    person_id=faculty_id,
                    provider_code="orcid",
                    raw_value=clean_url,
                    source_system="fea_portal",
                    now_iso=now,
                    cache=er_cache,
                ):
                    active_conn.execute("UPDATE persons SET updated_at = ? WHERE person_id = ?", (now, faculty_id))
                self._on_mutate()
                return

            col = classify_person_link_column(link_type, clean_url)
            if not col or not clean_url.startswith(("http://", "https://")):
                return
            row = active_conn.execute(
                f"SELECT {col} FROM persons WHERE person_id = ?",
                (faculty_id,),
            ).fetchone()
            if not row:
                return
            active_conn.execute(
                f"UPDATE persons SET {col} = COALESCE(NULLIF({col}, ''), ?), updated_at = ? WHERE person_id = ?",
                (clean_url, now, faculty_id),
            )
            if (
                (link_type == "lattes" or col == "lattes_url")
                and (norm_lat := normalize_external_id("lattes", clean_url))
                and len(norm_lat) == 16
                and norm_lat.isdigit()
            ):
                assign_person_external_id(
                    active_conn,
                    person_id=faculty_id,
                    provider_code="lattes",
                    raw_value=norm_lat,
                    source_system="fea_portal",
                    now_iso=now,
                    cache=er_cache,
                )
                active_conn.execute("UPDATE persons SET updated_at = ? WHERE person_id = ?", (now, faculty_id))
        self._on_mutate()

    def add_historical_record(
        self,
        entry: HistoricalEntry,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Persist ORCID career sections, OpenAlex yearly metrics, or historical affiliations."""
        now = utc_now_iso()
        src_code = normalize_source_system_code(entry.source_name, fallback="fea_portal")
        role_title = clean_text(entry.role_or_title)
        src_url = clean_text(entry.source_url) or None
        dates = _resolve_historical_dates(entry)

        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            if src_code == "openalex" and entry.works_count is not None:
                for dt in dates:
                    if len(dt) >= 4 and dt[:4].isdigit():
                        yr = int(dt[:4])
                        wc = max(0, int(entry.works_count))
                        oa_wc = max(0, min(wc, int(entry.oa_works_count or 0)))
                        cc = max(0, int(entry.cited_by_count or 0))
                        active_conn.execute(
                            """
                            INSERT OR REPLACE INTO person_yearly_metrics (
                                person_id, year, works_count, oa_works_count, cited_by_count, source_system, observed_at
                            ) VALUES (?, ?, ?, ?, ?, 'openalex', ?)
                            """,
                            (entry.faculty_id, yr, wc, oa_wc, cc, now),
                        )
                return

            if entry.source_name in ("orcid:educations", "orcid:fundings"):
                target_col = "educations_summary" if entry.source_name == "orcid:educations" else "fundings_summary"
                formatted = format_career_item(role_title, None, entry.start_year, entry.end_year)
                if not formatted:
                    return
                row = active_conn.execute(
                    f"SELECT {target_col} FROM persons WHERE person_id = ?",
                    (entry.faculty_id,),
                ).fetchone()
                if row:
                    merged_summary = merge_consolidated_terms(row[target_col], [formatted])
                    active_conn.execute(
                        f"UPDATE persons SET {target_col} = ?, updated_at = ? WHERE person_id = ?",
                        (merged_summary, now, entry.faculty_id),
                    )
                return

            if entry.source_name == "orcid:employments":
                s_d, _ = to_precision_date(entry.start_date or entry.start_year)
                eff_end = entry.end_date if entry.end_date is not None else (
                    entry.end_year if entry.end_year != entry.start_year else None
                )
                e_d, _ = to_precision_date(eff_end)
                if s_d and e_d and e_d < s_d:
                    e_d = None
                _, org_part = _split_career_entry(role_title, "External Institution")
                active_conn.execute(
                    """
                    INSERT OR IGNORE INTO person_affiliations (
                        person_id, department_code, organization_name, role_code, role_label,
                        start_date, end_date, source_system, source_url
                    ) VALUES (?, NULL, ?, 'employment', ?, ?, ?, 'orcid', ?)
                    """,
                    (
                        entry.faculty_id,
                        org_part,
                        role_title or entry.record_type,
                        s_d,
                        e_d,
                        src_url,
                    ),
                )
                return

            aff_role = map_category_to_affiliation_role(entry.record_type, is_student_representative=False)
            dept_code = "usp.fea.eae" if src_code in ("fea_portal", "jupiterweb", "janus") else None
            org_name = (
                organization_code_to_department_label(dept_code) or "FEA-USP"
                if dept_code
                else (role_title or "External Institution")
            )
            for dt in dates:
                s_d, _ = to_precision_date(dt)
                active_conn.execute(
                    """
                    INSERT OR IGNORE INTO person_affiliations (
                        person_id, department_code, organization_name, role_code, role_label,
                        start_date, source_system, source_url
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry.faculty_id,
                        dept_code,
                        org_name,
                        aff_role,
                        role_title or entry.record_type,
                        s_d,
                        src_code,
                        src_url,
                    ),
                )
        self._on_mutate()

    def ensure_student_person(
        self,
        *,
        student_name: str,
        openalex_id: str | None = None,
        consistency_score: float = 0.85,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        """Resolve or create a non-faculty `persons` row for a mentored student and backfill `work_contributions`."""
        cleaned = clean_text(student_name)
        norm = self.overrides.canonicalize_name(cleaned)
        if not cleaned or not norm:
            return None
        now = utc_now_iso()
        norm_oa = normalize_external_id("openalex_author", openalex_id) if openalex_id else None

        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            outcome = self.resolver.resolve_person(
                active_conn,
                raw_name=cleaned,
                source_system="capes",
                openalex_id=norm_oa,
                allow_create=True,
                is_fea_faculty=False,
                consistency_score=consistency_score,
                overrides=self.overrides,
                now_iso=now,
            )
            person_id = outcome.person_id
            if person_id is None:
                return None
            if norm_oa:
                assign_person_external_id(
                    active_conn,
                    person_id=person_id,
                    provider_code="openalex_author",
                    raw_value=norm_oa,
                    source_system="openalex",
                    now_iso=now,
                    cache=self.resolver.current_cache(active_conn),
                )
            active_conn.execute(
                """
                UPDATE work_contributions
                SET person_id = ?,
                    match_method = COALESCE(match_method, 'exact_name_context'),
                    match_confidence = COALESCE(match_confidence, ?)
                WHERE normalized_person_name = ? AND person_id IS NULL
                """,
                (person_id, max(-1.0, min(1.0, float(consistency_score))), norm),
            )
            self._on_mutate()
            return person_id
