"""SQLite persistence repository for faculty, history, disciplines, and publications."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from academic_core.config import FacultyOverrides
from academic_core.db import (
    ALL_TABLES,
    count_tables,
    ensure_schema,
    open_sqlite,
    utc_now_iso,
)
from academic_core.text import (
    classify_publication_category,
    clean_discipline_name,
    clean_text,
    expand_date_range,
    merge_semicolon_names,
    names_match_compatible,
    normalize_name,
    normalize_semicolon_names,
    parse_date_range_iso,
    parse_semicolon_or_json_list,
    strip_academic_titles,
    summarize_openalex_topics,
    to_iso_date,
)

from .models import (
    DisciplineRecord,
    FacultyUpsert,
    HistoricalEntry,
    MentorshipLink,
    PublicationStub,
)

_LINK_COLUMN_MAP: dict[str, str] = {
    "fea_profile": "profile_url",
    "lattes": "lattes_url",
    "orcid": "orcid_url",
    "photo": "foto_url",
    "google_scholar": "google_scholar_url",
    "repec": "repec_url",
    "external": "website_url",
}


def _make_pub_dedup_key(external_id: str | None, doi: str | None, title: str, year: int | None) -> str:
    if external_id and clean_text(external_id):
        return f"oa:{clean_text(external_id).lower()}"
    if doi and clean_text(doi):
        return f"doi:{clean_text(doi).lower()}"
    return f"title:{normalize_name(title)}:{year or 0}"


def _merge_alternatives(
    alternatives: list[str] | None,
    existing_raw: str | None = None,
) -> str | None:
    seen_norm: set[str] = set()
    merged: list[str] = []
    for raw in parse_semicolon_or_json_list(existing_raw) + list(alternatives or []):
        if not isinstance(raw, str):
            continue
        val = clean_text(raw)
        norm = normalize_name(val)
        if val and norm and norm not in seen_norm:
            seen_norm.add(norm)
            merged.append(val)
    return "; ".join(merged) if merged else None


def _faculty_candidate_names(row: Any) -> list[str]:
    names = [row["full_name"] or "", row["normalized_name"] or ""]
    names.extend(parse_semicolon_or_json_list(row["display_name_alternatives"]))
    return [n for n in names if n]


def _resolve_historical_dates(entry: HistoricalEntry) -> list[str]:
    if entry.date is not None and clean_text(entry.date):
        return [to_iso_date(entry.date) or clean_text(entry.date)]

    start_iso = to_iso_date(entry.start_date)
    end_iso = to_iso_date(entry.end_date)
    if not start_iso and entry.period_label:
        p_start, p_end = parse_date_range_iso(entry.period_label)
        start_iso = start_iso or p_start
        end_iso = end_iso or p_end
    if not start_iso and entry.start_year is not None:
        start_iso = f"{entry.start_year:04d}"
    if not end_iso and entry.end_year is not None:
        end_iso = f"{entry.end_year:04d}"
    return expand_date_range(start_iso, end_iso)


class FacultyRepository:
    """Typed read/write facade over the unified `fea_usp_docentes.sqlite` database."""

    def __init__(self, db_path: Path, *, overrides: FacultyOverrides | None = None) -> None:
        self.db_path = db_path
        self.overrides = overrides or FacultyOverrides()
        ensure_schema(db_path)

    def _find_existing_faculty(
        self,
        conn: Any,
        clean_full: str,
        canonical_norm: str,
        text_fields: dict[str, str],
    ) -> Any:
        for col in ("orcid_url", "openalex_id", "lattes_url", "email"):
            val = text_fields.get(col)
            if val:
                found = conn.execute(f"SELECT * FROM faculty WHERE {col} = ?", (val,)).fetchone()
                if found:
                    return found

        exact = conn.execute("SELECT * FROM faculty WHERE normalized_name = ?", (canonical_norm,)).fetchone()
        if exact:
            return exact

        for candidate in conn.execute("SELECT * FROM faculty").fetchall():
            for alias in _faculty_candidate_names(candidate):
                if self.overrides.canonicalize_name(alias) == canonical_norm or names_match_compatible(clean_full, alias):
                    return candidate
        return None

    def upsert_faculty(self, record: FacultyUpsert) -> int:
        clean_full = strip_academic_titles(record.full_name)
        if not clean_full:
            raise ValueError(f"Invalid faculty name: {record.full_name!r}")

        canonical_norm = self.overrides.canonicalize_name(clean_full)
        now = utc_now_iso()
        primary_topic, primary_field, primary_domain, topics_summary = summarize_openalex_topics(record.topics)

        text_fields = {
            "unidade": clean_text(record.unidade),
            "departamento": clean_text(record.departamento),
            "titulacao": clean_text(record.titulacao),
            "categoria_principal": clean_text(record.categoria_principal),
            "email": clean_text(record.email),
            "telefone": clean_text(record.telefone),
            "bio": clean_text(record.bio),
            "foto_url": clean_text(record.foto_url),
            "profile_url": clean_text(record.profile_url),
            "website_url": clean_text(record.website_url),
            "lattes_url": clean_text(record.lattes_url),
            "orcid_url": clean_text(record.orcid_url),
            "openalex_id": clean_text(record.openalex_id),
            "google_scholar_url": clean_text(record.google_scholar_url),
            "repec_url": clean_text(record.repec_url),
        }

        with open_sqlite(self.db_path) as conn:
            row = self._find_existing_faculty(conn, clean_full, canonical_norm, text_fields)
            if not row:
                alts_text = _merge_alternatives(record.display_name_alternatives)
                cur = conn.execute(
                    """
                    INSERT INTO faculty (
                        normalized_name, full_name, unidade, departamento, titulacao,
                        categoria_principal, email, telefone, bio, foto_url,
                        profile_url, website_url, lattes_url, orcid_url,
                        openalex_id, google_scholar_url, repec_url,
                        works_count_openalex, cited_by_count_openalex,
                        awards_count, display_name_alternatives,
                        primary_topic, primary_field, primary_domain, topics_summary,
                        consistency_score, match_notes,
                        first_seen_year, last_seen_year, updated_at
                    ) VALUES (
                        :normalized_name, :full_name, :unidade, :departamento, :titulacao,
                        :categoria_principal, :email, :telefone, :bio, :foto_url,
                        :profile_url, :website_url, :lattes_url, :orcid_url,
                        :openalex_id, :google_scholar_url, :repec_url,
                        :works_count_openalex, :cited_by_count_openalex,
                        :awards_count, :display_name_alternatives,
                        :primary_topic, :primary_field, :primary_domain, :topics_summary,
                        :consistency_score, :match_notes,
                        :first_seen_year, :last_seen_year, :updated_at
                    )
                    """,
                    {
                        **{k: v or None for k, v in text_fields.items()},
                        "normalized_name": canonical_norm,
                        "full_name": clean_full,
                        "works_count_openalex": record.works_count_openalex,
                        "cited_by_count_openalex": record.cited_by_count_openalex,
                        "awards_count": record.awards_count,
                        "display_name_alternatives": alts_text,
                        "primary_topic": primary_topic,
                        "primary_field": primary_field,
                        "primary_domain": primary_domain,
                        "topics_summary": topics_summary,
                        "consistency_score": record.consistency_score,
                        "match_notes": clean_text(record.match_notes) or None,
                        "first_seen_year": record.seen_year,
                        "last_seen_year": record.seen_year,
                        "updated_at": now,
                    },
                )
                return int(cur.lastrowid)

            faculty_id = int(row["id"])
            first_year, last_year = row["first_seen_year"], row["last_seen_year"]
            if record.seen_year is not None:
                first_year = record.seen_year if first_year is None else min(first_year, record.seen_year)
                last_year = record.seen_year if last_year is None else max(last_year, record.seen_year)

            incoming_norm = self.overrides.canonicalize_name(clean_full)
            if incoming_norm == row["normalized_name"] and len(clean_full) > len(row["full_name"] or ""):
                best_name = clean_full
            else:
                best_name = row["full_name"]

            extra_alts = list(record.display_name_alternatives or [])
            if normalize_name(clean_full) != normalize_name(best_name):
                extra_alts.append(clean_full)
            alts_text = _merge_alternatives(extra_alts, row["display_name_alternatives"])

            conn.execute(
                """
                UPDATE faculty SET
                    full_name = :full_name,
                    unidade = COALESCE(NULLIF(:unidade, ''), unidade),
                    departamento = COALESCE(NULLIF(:departamento, ''), departamento),
                    titulacao = COALESCE(NULLIF(:titulacao, ''), titulacao),
                    categoria_principal = COALESCE(NULLIF(:categoria_principal, ''), categoria_principal),
                    email = COALESCE(NULLIF(:email, ''), email),
                    telefone = COALESCE(NULLIF(:telefone, ''), telefone),
                    bio = COALESCE(NULLIF(:bio, ''), bio),
                    foto_url = COALESCE(NULLIF(:foto_url, ''), foto_url),
                    profile_url = COALESCE(NULLIF(:profile_url, ''), profile_url),
                    website_url = COALESCE(NULLIF(:website_url, ''), website_url),
                    lattes_url = COALESCE(NULLIF(:lattes_url, ''), lattes_url),
                    orcid_url = COALESCE(NULLIF(:orcid_url, ''), orcid_url),
                    openalex_id = COALESCE(NULLIF(:openalex_id, ''), openalex_id),
                    google_scholar_url = COALESCE(NULLIF(:google_scholar_url, ''), google_scholar_url),
                    repec_url = COALESCE(NULLIF(:repec_url, ''), repec_url),
                    works_count_openalex = COALESCE(:works_count_openalex, works_count_openalex),
                    cited_by_count_openalex = COALESCE(:cited_by_count_openalex, cited_by_count_openalex),
                    awards_count = COALESCE(:awards_count, awards_count),
                    display_name_alternatives = COALESCE(NULLIF(:display_name_alternatives, ''), display_name_alternatives),
                    primary_topic = COALESCE(NULLIF(:primary_topic, ''), primary_topic),
                    primary_field = COALESCE(NULLIF(:primary_field, ''), primary_field),
                    primary_domain = COALESCE(NULLIF(:primary_domain, ''), primary_domain),
                    topics_summary = COALESCE(NULLIF(:topics_summary, ''), topics_summary),
                    consistency_score = COALESCE(:consistency_score, consistency_score),
                    match_notes = COALESCE(NULLIF(:match_notes, ''), match_notes),
                    first_seen_year = :first_seen_year,
                    last_seen_year = :last_seen_year,
                    updated_at = :updated_at
                WHERE id = :id
                """,
                {
                    **text_fields,
                    "full_name": best_name,
                    "works_count_openalex": record.works_count_openalex,
                    "cited_by_count_openalex": record.cited_by_count_openalex,
                    "awards_count": record.awards_count,
                    "display_name_alternatives": alts_text or "",
                    "primary_topic": primary_topic or "",
                    "primary_field": primary_field or "",
                    "primary_domain": primary_domain or "",
                    "topics_summary": topics_summary or "",
                    "consistency_score": record.consistency_score,
                    "match_notes": clean_text(record.match_notes) or None,
                    "first_seen_year": first_year,
                    "last_seen_year": last_year,
                    "updated_at": now,
                    "id": faculty_id,
                },
            )
            if best_name != row["full_name"]:
                conn.execute(
                    """
                    UPDATE historical_records
                    SET faculty_name = ?, faculty_normalized_name = ?
                    WHERE faculty_id = ?
                    """,
                    (best_name, row["normalized_name"], faculty_id),
                )
            return faculty_id

    def merge_faculty_records(self, source_id: int, target_id: int) -> None:
        """Merge a duplicate faculty row (`source_id`) into `target_id` and re-point foreign keys."""
        if source_id == target_id:
            return
        with open_sqlite(self.db_path) as conn:
            src = conn.execute("SELECT * FROM faculty WHERE id = ?", (source_id,)).fetchone()
            tgt = conn.execute("SELECT * FROM faculty WHERE id = ?", (target_id,)).fetchone()
            if not src or not tgt:
                return

            alts = parse_semicolon_or_json_list(src["display_name_alternatives"])
            if src["full_name"] and normalize_name(src["full_name"]) != normalize_name(tgt["full_name"]):
                alts.append(src["full_name"])
            merged_alts = _merge_alternatives(alts, tgt["display_name_alternatives"])

            first_yr_vals = [y for y in (src["first_seen_year"], tgt["first_seen_year"]) if y is not None]
            last_yr_vals = [y for y in (src["last_seen_year"], tgt["last_seen_year"]) if y is not None]
            conn.execute(
                """
                UPDATE faculty SET
                    unidade = COALESCE(NULLIF(unidade, ''), ?),
                    departamento = COALESCE(NULLIF(departamento, ''), ?),
                    titulacao = COALESCE(NULLIF(titulacao, ''), ?),
                    categoria_principal = COALESCE(NULLIF(categoria_principal, ''), ?),
                    email = COALESCE(NULLIF(email, ''), ?),
                    telefone = COALESCE(NULLIF(telefone, ''), ?),
                    bio = COALESCE(NULLIF(bio, ''), ?),
                    foto_url = COALESCE(NULLIF(foto_url, ''), ?),
                    profile_url = COALESCE(NULLIF(profile_url, ''), ?),
                    website_url = COALESCE(NULLIF(website_url, ''), ?),
                    lattes_url = COALESCE(NULLIF(lattes_url, ''), ?),
                    orcid_url = COALESCE(NULLIF(orcid_url, ''), ?),
                    openalex_id = COALESCE(NULLIF(openalex_id, ''), ?),
                    google_scholar_url = COALESCE(NULLIF(google_scholar_url, ''), ?),
                    repec_url = COALESCE(NULLIF(repec_url, ''), ?),
                    works_count_openalex = COALESCE(works_count_openalex, ?),
                    cited_by_count_openalex = COALESCE(cited_by_count_openalex, ?),
                    awards_count = COALESCE(awards_count, ?),
                    display_name_alternatives = COALESCE(NULLIF(?, ''), display_name_alternatives),
                    primary_topic = COALESCE(NULLIF(primary_topic, ''), ?),
                    primary_field = COALESCE(NULLIF(primary_field, ''), ?),
                    primary_domain = COALESCE(NULLIF(primary_domain, ''), ?),
                    topics_summary = COALESCE(NULLIF(topics_summary, ''), ?),
                    first_seen_year = ?,
                    last_seen_year = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    src["unidade"], src["departamento"], src["titulacao"], src["categoria_principal"],
                    src["email"], src["telefone"], src["bio"], src["foto_url"], src["profile_url"],
                    src["website_url"], src["lattes_url"], src["orcid_url"], src["openalex_id"],
                    src["google_scholar_url"], src["repec_url"],
                    src["works_count_openalex"], src["cited_by_count_openalex"], src["awards_count"],
                    merged_alts, src["primary_topic"], src["primary_field"], src["primary_domain"],
                    src["topics_summary"],
                    min(first_yr_vals) if first_yr_vals else None,
                    max(last_yr_vals) if last_yr_vals else None,
                    utc_now_iso(),
                    target_id,
                ),
            )

            conn.execute(
                """
                INSERT OR IGNORE INTO historical_records (
                    faculty_id, faculty_name, faculty_normalized_name, source_name,
                    source_url, record_type, role_or_title, date,
                    works_count, oa_works_count, cited_by_count
                )
                SELECT
                    ?, ?, ?, source_name, source_url, record_type, role_or_title, date,
                    works_count, oa_works_count, cited_by_count
                FROM historical_records
                WHERE faculty_id = ?
                """,
                (target_id, tgt["full_name"], tgt["normalized_name"], source_id),
            )
            conn.execute("DELETE FROM historical_records WHERE faculty_id = ?", (source_id,))

            pub_rows = conn.execute(
                "SELECT id, fea_authors FROM publications WHERE faculty_id = ?",
                (source_id,),
            ).fetchall()
            for pub in pub_rows:
                updated_fea = merge_semicolon_names(pub["fea_authors"], [tgt["full_name"]])
                conn.execute(
                    """
                    UPDATE publications
                    SET faculty_id = ?, fea_authors = ?, fea_authors_normalized = ?
                    WHERE id = ?
                    """,
                    (target_id, updated_fea, normalize_semicolon_names(updated_fea), pub["id"]),
                )

            conn.execute(
                """
                INSERT OR IGNORE INTO mentorship_links (
                    publication_id, mentor_faculty_id, mentor_name, mentor_role,
                    student_name, student_normalized_name, student_faculty_id,
                    student_openalex_id, student_department, student_program,
                    degree_level, defense_year, relation_type,
                    is_mentor_coauthored, consistency_score, discovery_source, updated_at
                )
                SELECT
                    publication_id, ?, ?, mentor_role,
                    student_name, student_normalized_name, student_faculty_id,
                    student_openalex_id, student_department, student_program,
                    degree_level, defense_year, relation_type,
                    is_mentor_coauthored, consistency_score, discovery_source, ?
                FROM mentorship_links
                WHERE mentor_faculty_id = ?
                """,
                (target_id, tgt["full_name"], utc_now_iso(), source_id),
            )
            conn.execute("DELETE FROM mentorship_links WHERE mentor_faculty_id = ?", (source_id,))
            conn.execute(
                "UPDATE mentorship_links SET student_faculty_id = ? WHERE student_faculty_id = ?",
                (target_id, source_id),
            )

            conn.execute("DELETE FROM faculty WHERE id = ?", (source_id,))

    def add_link(self, faculty_id: int, link_type: str, url: str) -> None:
        clean_url = clean_text(url)
        target_col = _LINK_COLUMN_MAP.get(link_type)
        if not clean_url or not target_col:
            return
        with open_sqlite(self.db_path) as conn:
            conn.execute(
                f"UPDATE faculty SET {target_col} = COALESCE(NULLIF({target_col}, ''), ?), updated_at = ? WHERE id = ?",
                (clean_url, utc_now_iso(), faculty_id),
            )

    def add_historical_record(self, entry: HistoricalEntry) -> None:
        dates = _resolve_historical_dates(entry)
        source_url = clean_text(entry.source_url)
        role_or_title = clean_text(entry.role_or_title) or None

        with open_sqlite(self.db_path) as conn:
            fac = conn.execute(
                "SELECT full_name, normalized_name, first_seen_year, last_seen_year FROM faculty WHERE id = ?",
                (entry.faculty_id,),
            ).fetchone()
            if not fac:
                return

            conn.executemany(
                """
                INSERT INTO historical_records (
                    faculty_id, faculty_name, faculty_normalized_name, source_name, source_url,
                    record_type, role_or_title, date,
                    works_count, oa_works_count, cited_by_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(faculty_id, source_name, record_type, source_url, date) DO UPDATE SET
                    faculty_name = excluded.faculty_name,
                    faculty_normalized_name = excluded.faculty_normalized_name,
                    role_or_title = COALESCE(NULLIF(excluded.role_or_title, ''), historical_records.role_or_title),
                    works_count = COALESCE(excluded.works_count, historical_records.works_count),
                    oa_works_count = COALESCE(excluded.oa_works_count, historical_records.oa_works_count),
                    cited_by_count = COALESCE(excluded.cited_by_count, historical_records.cited_by_count)
                """,
                [
                    (
                        entry.faculty_id,
                        fac["full_name"],
                        fac["normalized_name"],
                        entry.source_name,
                        source_url,
                        entry.record_type,
                        role_or_title,
                        dt,
                        entry.works_count,
                        entry.oa_works_count,
                        entry.cited_by_count,
                    )
                    for dt in dates
                ],
            )
            years = [int(d[:4]) for d in dates if d and len(d) >= 4 and d[:4].isdigit()]
            if years:
                first_yr = min([y for y in (fac["first_seen_year"], *years) if y is not None])
                last_yr = max([y for y in (fac["last_seen_year"], *years) if y is not None])
                conn.execute(
                    "UPDATE faculty SET first_seen_year = ?, last_seen_year = ? WHERE id = ?",
                    (first_yr, last_yr, entry.faculty_id),
                )

    def upsert_discipline(self, record: DisciplineRecord) -> int | None:
        code = clean_text(record.code).upper()
        version = clean_text(record.version)
        level = clean_text(record.level) or "graduacao"
        with open_sqlite(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO disciplines (
                    code, version, level, name, name_en, credits_lecture, credits_work,
                    total_hours, discipline_type, activated_date, deactivated_date,
                    objectives, summary_program, program, evaluation, bibliography, source_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, version) DO UPDATE SET
                    level = COALESCE(NULLIF(excluded.level, ''), disciplines.level, 'graduacao'),
                    name = COALESCE(NULLIF(excluded.name, ''), disciplines.name),
                    name_en = COALESCE(NULLIF(excluded.name_en, ''), disciplines.name_en),
                    credits_lecture = COALESCE(excluded.credits_lecture, disciplines.credits_lecture),
                    credits_work = COALESCE(excluded.credits_work, disciplines.credits_work),
                    total_hours = COALESCE(excluded.total_hours, disciplines.total_hours),
                    discipline_type = COALESCE(NULLIF(excluded.discipline_type, ''), disciplines.discipline_type),
                    activated_date = COALESCE(excluded.activated_date, disciplines.activated_date),
                    deactivated_date = COALESCE(excluded.deactivated_date, disciplines.deactivated_date),
                    objectives = COALESCE(NULLIF(excluded.objectives, ''), disciplines.objectives),
                    summary_program = COALESCE(NULLIF(excluded.summary_program, ''), disciplines.summary_program),
                    program = COALESCE(NULLIF(excluded.program, ''), disciplines.program),
                    evaluation = COALESCE(NULLIF(excluded.evaluation, ''), disciplines.evaluation),
                    bibliography = COALESCE(NULLIF(excluded.bibliography, ''), disciplines.bibliography)
                """,
                (
                    code,
                    version,
                    level,
                    clean_discipline_name(code, record.raw_name),
                    clean_text(record.name_en) or None,
                    record.credits_lecture,
                    record.credits_work,
                    record.total_hours,
                    clean_text(record.discipline_type) or None,
                    to_iso_date(record.activated_date),
                    to_iso_date(record.deactivated_date),
                    clean_text(record.objectives) or None,
                    clean_text(record.summary_program) or None,
                    clean_text(record.program) or None,
                    clean_text(record.evaluation) or None,
                    clean_text(record.bibliography) or None,
                    clean_text(record.source_url),
                ),
            )
            row = conn.execute(
                "SELECT id FROM disciplines WHERE code = ? AND version = ?", (code, version)
            ).fetchone()
            return int(row["id"]) if row else None

    def upsert_publication(self, stub: PublicationStub) -> int | None:
        title = clean_text(stub.title)
        if not title:
            return None
        dedup_key = _make_pub_dedup_key(stub.external_id, stub.doi, title, stub.publication_year)
        pub_date = to_iso_date(stub.publication_date) or (f"{stub.publication_year:04d}" if stub.publication_year else None)
        explicit_lang = clean_text(stub.language)
        incoming_work_type = clean_text(stub.work_type) or None
        incoming_venue = clean_text(stub.venue) or None
        is_faculty_int = 1 if stub.is_faculty_work else 0
        pub_faculty_id = stub.faculty_id if stub.is_faculty_work else None

        with open_sqlite(self.db_path) as conn:
            all_faculty = conn.execute(
                "SELECT id, full_name, normalized_name, display_name_alternatives FROM faculty"
            ).fetchall()
            fac_by_id = {int(r["id"]): r for r in all_faculty}
            fac = fac_by_id.get(pub_faculty_id) if pub_faculty_id is not None else None
            fac_name = clean_text(fac["full_name"]) if fac else ""
            authors = [clean_text(a) for a in stub.authors if clean_text(a)]
            if not authors and stub.is_faculty_work and fac_name:
                authors = [fac_name]

            matched_fea_names: list[str] = [fac_name] if (stub.is_faculty_work and fac_name) else []
            for author_name in authors:
                a_norm = self.overrides.canonicalize_name(author_name)
                for cand in all_faculty:
                    if cand["normalized_name"] == a_norm or any(
                        names_match_compatible(author_name, alias) for alias in _faculty_candidate_names(cand)
                    ):
                        matched_fea_names.append(cand["full_name"])
                        break

            existing = conn.execute(
                "SELECT authors, fea_authors, language, work_type, venue FROM publications WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()

            merged_authors = merge_semicolon_names(existing["authors"] if existing else None, authors)
            merged_fea = merge_semicolon_names(existing["fea_authors"] if existing else None, matched_fea_names)
            merged_fea_norm = normalize_semicolon_names(merged_fea)
            final_lang = (
                existing["language"]
                if existing and existing["language"] and existing["language"] != "pt" and not explicit_lang
                else (explicit_lang or "pt")
            )
            effective_work_type = incoming_work_type or (existing["work_type"] if existing else None)
            effective_venue = incoming_venue or (existing["venue"] if existing else None)
            publication_category = classify_publication_category(effective_work_type, effective_venue, title)
            abstract_val = clean_text(stub.abstract) or None
            abstract_src = clean_text(stub.discovery_source) if abstract_val else None

            conn.execute(
                """
                INSERT INTO publications (
                    dedup_key, faculty_id, fea_authors, fea_authors_normalized, authors,
                    openalex_work_id, doi, title, publication_date, work_type,
                    publication_category, venue, language, cited_by_count,
                    abstract, abstract_source, keywords, source_url,
                    discovery_source, is_faculty_work,
                    consistency_score, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?
                )
                ON CONFLICT(dedup_key) DO UPDATE SET
                    faculty_id = COALESCE(publications.faculty_id, excluded.faculty_id),
                    is_faculty_work = MAX(COALESCE(publications.is_faculty_work, 0), excluded.is_faculty_work),
                    fea_authors = COALESCE(NULLIF(excluded.fea_authors, ''), publications.fea_authors),
                    fea_authors_normalized = COALESCE(NULLIF(excluded.fea_authors_normalized, ''), publications.fea_authors_normalized),
                    authors = COALESCE(NULLIF(excluded.authors, ''), publications.authors),
                    openalex_work_id = COALESCE(NULLIF(publications.openalex_work_id, ''), excluded.openalex_work_id),
                    doi = COALESCE(NULLIF(excluded.doi, ''), publications.doi),
                    publication_date = COALESCE(NULLIF(excluded.publication_date, ''), publications.publication_date),
                    work_type = COALESCE(NULLIF(excluded.work_type, ''), publications.work_type),
                    publication_category = excluded.publication_category,
                    venue = COALESCE(NULLIF(excluded.venue, ''), publications.venue),
                    language = COALESCE(NULLIF(excluded.language, ''), publications.language, 'pt'),
                    cited_by_count = COALESCE(excluded.cited_by_count, publications.cited_by_count),
                    abstract = COALESCE(NULLIF(publications.abstract, ''), excluded.abstract),
                    abstract_source = COALESCE(NULLIF(publications.abstract_source, ''), excluded.abstract_source),
                    keywords = COALESCE(NULLIF(publications.keywords, ''), excluded.keywords),
                    source_url = COALESCE(NULLIF(excluded.source_url, ''), publications.source_url),
                    discovery_source = COALESCE(NULLIF(publications.discovery_source, ''), excluded.discovery_source),
                    consistency_score = COALESCE(excluded.consistency_score, publications.consistency_score),
                    updated_at = excluded.updated_at
                """,
                (
                    dedup_key,
                    pub_faculty_id,
                    merged_fea,
                    merged_fea_norm,
                    merged_authors,
                    clean_text(stub.external_id) or None,
                    clean_text(stub.doi) or None,
                    title,
                    pub_date,
                    incoming_work_type,
                    publication_category,
                    incoming_venue,
                    final_lang,
                    stub.cited_by_count,
                    abstract_val,
                    abstract_src,
                    clean_text(stub.keywords) or None,
                    clean_text(stub.url) or None,
                    clean_text(stub.discovery_source) or None,
                    is_faculty_int,
                    stub.consistency_score,
                    utc_now_iso(),
                ),
            )
            row = conn.execute("SELECT id FROM publications WHERE dedup_key = ?", (dedup_key,)).fetchone()
            return int(row["id"]) if row else None

    def upsert_mentorship_link(self, link: MentorshipLink) -> int | None:
        student_name = clean_text(link.student_name)
        mentor_name = clean_text(link.mentor_name)
        if not student_name or not mentor_name:
            return None
        student_norm = self.overrides.canonicalize_name(student_name)
        if not student_norm:
            return None
        degree_level = clean_text(link.degree_level).lower()
        relation_type = clean_text(link.relation_type).lower() or "student_thesis"
        mentor_role = clean_text(link.mentor_role).lower() or "orientador"

        with open_sqlite(self.db_path) as conn:
            student_faculty_id = link.student_faculty_id
            if student_faculty_id is None:
                for cand in conn.execute(
                    "SELECT id, full_name, normalized_name, display_name_alternatives FROM faculty"
                ).fetchall():
                    if cand["normalized_name"] == student_norm or any(
                        names_match_compatible(student_name, alias) for alias in _faculty_candidate_names(cand)
                    ):
                        student_faculty_id = int(cand["id"])
                        break

            conn.execute(
                """
                INSERT INTO mentorship_links (
                    publication_id, mentor_faculty_id, mentor_name, mentor_role,
                    student_name, student_normalized_name, student_faculty_id,
                    student_openalex_id, student_department, student_program,
                    degree_level, defense_year, relation_type,
                    is_mentor_coauthored, consistency_score, discovery_source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(publication_id, mentor_faculty_id, student_normalized_name, degree_level, relation_type)
                DO UPDATE SET
                    mentor_name = COALESCE(NULLIF(excluded.mentor_name, ''), mentorship_links.mentor_name),
                    mentor_role = COALESCE(NULLIF(excluded.mentor_role, ''), mentorship_links.mentor_role),
                    student_name = COALESCE(NULLIF(excluded.student_name, ''), mentorship_links.student_name),
                    student_faculty_id = COALESCE(mentorship_links.student_faculty_id, excluded.student_faculty_id),
                    student_openalex_id = COALESCE(NULLIF(mentorship_links.student_openalex_id, ''), excluded.student_openalex_id),
                    student_department = COALESCE(NULLIF(mentorship_links.student_department, ''), excluded.student_department),
                    student_program = COALESCE(NULLIF(mentorship_links.student_program, ''), excluded.student_program),
                    defense_year = COALESCE(mentorship_links.defense_year, excluded.defense_year),
                    is_mentor_coauthored = MAX(mentorship_links.is_mentor_coauthored, excluded.is_mentor_coauthored),
                    consistency_score = COALESCE(excluded.consistency_score, mentorship_links.consistency_score),
                    discovery_source = COALESCE(NULLIF(mentorship_links.discovery_source, ''), excluded.discovery_source),
                    updated_at = excluded.updated_at
                """,
                (
                    link.publication_id,
                    link.mentor_faculty_id,
                    mentor_name,
                    mentor_role,
                    student_name,
                    student_norm,
                    student_faculty_id,
                    clean_text(link.student_openalex_id) or None,
                    clean_text(link.student_department) or None,
                    clean_text(link.student_program) or None,
                    degree_level,
                    link.defense_year,
                    relation_type,
                    int(bool(link.is_mentor_coauthored)),
                    link.consistency_score,
                    clean_text(link.discovery_source) or None,
                    utc_now_iso(),
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM mentorship_links
                WHERE publication_id = ? AND mentor_faculty_id = ?
                  AND student_normalized_name = ? AND degree_level = ? AND relation_type = ?
                """,
                (link.publication_id, link.mentor_faculty_id, student_norm, degree_level, relation_type),
            ).fetchone()
            return int(row["id"]) if row else None

    def list_faculty(self) -> list[dict[str, Any]]:
        with open_sqlite(self.db_path) as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM faculty ORDER BY full_name").fetchall()]

    def list_mentored_students(self, *, degree_levels: list[str] | None = None) -> list[dict[str, Any]]:
        """Return distinct (student, mentor, degree_level) mentorship edges from collected theses."""
        clauses = ["ml.relation_type = 'student_thesis'", "TRIM(ml.student_normalized_name) != ''"]
        params: list[Any] = []
        levels = [lvl.strip().lower() for lvl in (degree_levels or []) if lvl and lvl.strip()]
        if levels:
            placeholders = ", ".join("?" for _ in levels)
            clauses.append(f"LOWER(COALESCE(ml.degree_level, '')) IN ({placeholders})")
            params.extend(levels)

        sql = f"""
            SELECT
                ml.student_normalized_name,
                MAX(ml.student_name) AS student_name,
                MAX(ml.student_faculty_id) AS student_faculty_id,
                MAX(ml.student_openalex_id) AS student_openalex_id,
                MAX(ml.student_department) AS student_department,
                MAX(ml.student_program) AS student_program,
                ml.degree_level,
                MIN(ml.defense_year) AS defense_year,
                ml.mentor_faculty_id,
                MAX(ml.mentor_name) AS mentor_name,
                MAX(ml.mentor_role) AS mentor_role,
                MAX(f.openalex_id) AS faculty_openalex_id
            FROM mentorship_links ml
            LEFT JOIN faculty f ON f.id = ml.student_faculty_id
            WHERE {' AND '.join(clauses)}
            GROUP BY ml.student_normalized_name, ml.mentor_faculty_id, ml.degree_level
            ORDER BY student_name, defense_year, ml.mentor_faculty_id
        """
        with open_sqlite(self.db_path) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def summary_counts(self) -> dict[str, int]:
        return count_tables(self.db_path, ALL_TABLES)
