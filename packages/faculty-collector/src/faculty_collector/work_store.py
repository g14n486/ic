"""Publication, authorship, thesis, and mentorship-edge persistence for Stage 1."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from academic_core.config import FacultyOverrides
from academic_core.db import sqlite_unit_of_work, utc_now_iso
from academic_core.domain_mappings import (
    map_category_to_work_type,
    normalize_degree_level_code,
    normalize_source_system_code,
)
from academic_core.person_resolution import (
    PersonResolver,
    find_existing_work_id,
    resolve_or_create_venue,
)
from academic_core.provenance import (
    merge_consolidated_terms,
    normalize_openalex_work_ref,
    record_source_evidence,
)
from academic_core.scoring import compute_publication_consistency_score
from academic_core.text import (
    classify_publication_category,
    clean_text,
    extract_publication_year,
    names_match_compatible,
    normalize_ascii,
    normalize_external_id,
    normalize_name,
    parse_semicolon_or_json_list,
    to_precision_date,
)

from .faculty_queries import FacultyQueries
from .models import MentorshipLink, PublicationStub

_JEL_CODE_RE = re.compile(r"[A-Z]\d{0,2}")
_GRANT_FUNDER_RE = re.compile(r"^(.+?)\s*\(([^)]+)\)$")


def _make_source_record_key(
    external_id: str | None,
    doi: str | None,
    title: str,
    year: int | None,
) -> str:
    if external_id and clean_text(external_id):
        return f"oa:{clean_text(external_id).lower()}"
    if doi and clean_text(doi):
        return f"doi:{clean_text(doi).lower()}"
    return f"title:{normalize_name(title)}:{year or 0}"


def _format_grants(raw_grants: str | None) -> list[str]:
    out: list[str] = []
    for raw_grant in parse_semicolon_or_json_list(raw_grants):
        cleaned = clean_text(raw_grant)
        if not cleaned:
            continue
        if gm := _GRANT_FUNDER_RE.match(cleaned):
            funder = clean_text(gm.group(1))
            award = clean_text(gm.group(2))
            out.append(f"{funder} ({award})" if award else funder)
        else:
            out.append(cleaned)
    return out


class WorkStore:
    """Persists `works`, `venues`, `work_contributions`, and `source_records`."""

    def __init__(
        self,
        db_path: Path,
        overrides: FacultyOverrides,
        resolver: PersonResolver,
        queries: FacultyQueries,
    ) -> None:
        self.db_path = db_path
        self.overrides = overrides
        self.resolver = resolver
        self.queries = queries

    def _upsert_single_publication(
        self,
        conn: sqlite3.Connection,
        stub: PublicationStub,
        now: str,
    ) -> int | None:
        title = clean_text(stub.title)
        title_norm = normalize_ascii(title)
        if not title or not title_norm:
            return None

        disc_src = normalize_source_system_code(stub.discovery_source, fallback="fea_portal")
        norm_oa_id = normalize_external_id("openalex_work", stub.external_id)
        norm_doi = normalize_external_id("doi", stub.doi)
        norm_isbn = normalize_external_id("isbn", stub.isbn)
        pub_date, _ = to_precision_date(stub.publication_date or stub.publication_year)
        pub_year = stub.publication_year or extract_publication_year(pub_date)
        src_key = _make_source_record_key(norm_oa_id, norm_doi, title, pub_year)

        work_id = find_existing_work_id(
            conn,
            openalex_id=norm_oa_id,
            doi=norm_doi,
            source_system=disc_src,
            source_key=src_key,
            normalized_title=title_norm,
            publication_year=pub_year,
        )

        cat = classify_publication_category(stub.work_type, stub.venue, title)
        work_type = map_category_to_work_type(cat)
        lang = clean_text(stub.language).lower()[:3] or "pt"
        if not lang.isalpha():
            lang = "pt"

        venue_id = resolve_or_create_venue(
            conn,
            venue_name=stub.venue,
            issn=stub.issn,
            venue_type="journal" if work_type == "journal_article" else "other",
            publisher_name=stub.publisher,
            source_system=disc_src,
            now_iso=now,
        )
        abs_txt = clean_text(stub.abstract) or None
        score_val = stub.consistency_score
        if score_val is None:
            score_val = compute_publication_consistency_score(
                has_doi=bool(norm_doi),
                missing_date=(pub_date is None and pub_year is None),
            )
        score_val = max(-1.0, min(1.0, float(score_val)))

        kw_list = [kw[:200] for kw in parse_semicolon_or_json_list(stub.keywords) if len(normalize_ascii(kw)) >= 2]
        jel_list = [j.strip().upper() for j in parse_semicolon_or_json_list(stub.jel_codes) if _JEL_CODE_RE.fullmatch(j.strip().upper())]
        topic_list = list(dict.fromkeys([t for t in [clean_text(stub.primary_topic), *parse_semicolon_or_json_list(stub.topics)] if t]))
        sdg_list = parse_semicolon_or_json_list(stub.sdgs)
        grant_list = _format_grants(stub.grants)
        ref_list = [
            normalize_openalex_work_ref(r)
            for raw in parse_semicolon_or_json_list(stub.referenced_works)
            if (r := normalize_external_id("openalex_work", raw))
        ]

        if work_id is None:
            work_id = self._insert_work(
                conn,
                title=title,
                title_norm=title_norm,
                work_type=work_type,
                pub_year=pub_year,
                pub_date=pub_date,
                lang=lang,
                venue_id=venue_id,
                stub=stub,
                norm_doi=norm_doi,
                norm_oa_id=norm_oa_id,
                norm_isbn=norm_isbn,
                abs_txt=abs_txt,
                kw_list=kw_list,
                jel_list=jel_list,
                topic_list=topic_list,
                sdg_list=sdg_list,
                grant_list=grant_list,
                ref_list=ref_list,
                score_val=score_val,
                disc_src=disc_src,
                now=now,
            )
        else:
            self._update_existing_work(
                conn,
                work_id=work_id,
                pub_year=pub_year,
                pub_date=pub_date,
                venue_id=venue_id,
                stub=stub,
                norm_doi=norm_doi,
                norm_oa_id=norm_oa_id,
                norm_isbn=norm_isbn,
                abs_txt=abs_txt,
                kw_list=kw_list,
                jel_list=jel_list,
                topic_list=topic_list,
                sdg_list=sdg_list,
                grant_list=grant_list,
                ref_list=ref_list,
                disc_src=disc_src,
                now=now,
            )

        self._record_work_provenance(conn, work_id, title, disc_src, src_key, norm_doi, norm_oa_id, stub.url, now)
        self._upsert_work_authors(conn, work_id, stub, disc_src)
        return work_id

    def _insert_work(
        self,
        conn: sqlite3.Connection,
        *,
        title: str,
        title_norm: str,
        work_type: str,
        pub_year: int | None,
        pub_date: str | None,
        lang: str,
        venue_id: int | None,
        stub: PublicationStub,
        norm_doi: str | None,
        norm_oa_id: str | None,
        norm_isbn: str | None,
        abs_txt: str | None,
        kw_list: list[str],
        jel_list: list[str],
        topic_list: list[str],
        sdg_list: list[str],
        grant_list: list[str],
        ref_list: list[str],
        score_val: float,
        disc_src: str,
        now: str,
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO works (
                title, normalized_title, work_type, publication_year, publication_date,
                language, venue_id, publisher_name, doi, openalex_id, isbn, source_url,
                abstract, abstract_source, tldr, keywords, jel_codes, primary_topic, topics, sdgs,
                grants, referenced_works, oa_version, license_url,
                cited_by_count, reference_count, fwci, is_faculty_work,
                consistency_score, discovery_source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                title_norm,
                work_type,
                pub_year,
                pub_date,
                lang,
                venue_id,
                clean_text(stub.publisher) or None,
                norm_doi,
                norm_oa_id,
                norm_isbn,
                clean_text(stub.url) or None,
                abs_txt,
                disc_src if abs_txt else None,
                clean_text(stub.tldr) or None,
                merge_consolidated_terms(None, kw_list, case_insensitive=True),
                merge_consolidated_terms(None, jel_list),
                topic_list[0] if topic_list else None,
                merge_consolidated_terms(None, topic_list, case_insensitive=True),
                merge_consolidated_terms(None, sdg_list, case_insensitive=True),
                merge_consolidated_terms(None, grant_list, case_insensitive=True),
                merge_consolidated_terms(None, ref_list),
                clean_text(stub.oa_version) or None,
                clean_text(stub.license) or None,
                max(0, int(stub.cited_by_count or 0)),
                max(0, int(stub.reference_count)) if stub.reference_count is not None else None,
                round(float(stub.fwci), 4) if stub.fwci is not None else None,
                1 if stub.is_faculty_work else 0,
                score_val,
                disc_src,
                now,
                now,
            ),
        )
        return int(cur.lastrowid or 0)

    def _update_existing_work(
        self,
        conn: sqlite3.Connection,
        *,
        work_id: int,
        pub_year: int | None,
        pub_date: str | None,
        venue_id: int | None,
        stub: PublicationStub,
        norm_doi: str | None,
        norm_oa_id: str | None,
        norm_isbn: str | None,
        abs_txt: str | None,
        kw_list: list[str],
        jel_list: list[str],
        topic_list: list[str],
        sdg_list: list[str],
        grant_list: list[str],
        ref_list: list[str],
        disc_src: str,
        now: str,
    ) -> None:
        cur = conn.execute("SELECT * FROM works WHERE work_id = ?", (work_id,)).fetchone()
        if not cur:
            return

        new_doi = cur["doi"]
        if norm_doi:
            if not new_doi and not conn.execute("SELECT 1 FROM works WHERE doi = ? AND work_id <> ?", (norm_doi, work_id)).fetchone():
                new_doi = norm_doi
            elif new_doi != norm_doi:
                record_source_evidence(
                    conn,
                    subject_type="work",
                    subject_id=work_id,
                    source_system=disc_src,
                    source_key=f"doi:{norm_doi}",
                    raw_label=cur["title"],
                    id_provider="doi",
                    external_id=norm_doi,
                    now_iso=now,
                )

        new_oa = cur["openalex_id"]
        if norm_oa_id:
            if not new_oa and not conn.execute("SELECT 1 FROM works WHERE openalex_id = ? AND work_id <> ?", (norm_oa_id, work_id)).fetchone():
                new_oa = norm_oa_id
            elif new_oa != norm_oa_id:
                record_source_evidence(
                    conn,
                    subject_type="work",
                    subject_id=work_id,
                    source_system=disc_src,
                    source_key=f"openalex_work:{norm_oa_id}",
                    raw_label=cur["title"],
                    id_provider="openalex_work",
                    external_id=norm_oa_id,
                    now_iso=now,
                )

        new_kw = merge_consolidated_terms(cur["keywords"], kw_list, case_insensitive=True)
        new_jel = merge_consolidated_terms(cur["jel_codes"], jel_list)
        new_primary_topic = cur["primary_topic"] or (topic_list[0] if topic_list else None)
        new_topics = merge_consolidated_terms(cur["topics"], topic_list, case_insensitive=True)
        new_sdgs = merge_consolidated_terms(cur["sdgs"], sdg_list, case_insensitive=True)
        new_grants = merge_consolidated_terms(cur["grants"], grant_list, case_insensitive=True)
        new_refs = merge_consolidated_terms(cur["referenced_works"], ref_list)
        new_abs_source = cur["abstract_source"] or (disc_src if abs_txt else None)

        conn.execute(
            """
            UPDATE works SET
                publication_year = COALESCE(publication_year, ?),
                publication_date = COALESCE(publication_date, ?),
                venue_id = COALESCE(venue_id, ?),
                publisher_name = COALESCE(NULLIF(publisher_name, ''), ?),
                doi = ?,
                openalex_id = ?,
                isbn = COALESCE(NULLIF(isbn, ''), ?),
                source_url = COALESCE(NULLIF(source_url, ''), ?),
                abstract = COALESCE(NULLIF(abstract, ''), ?),
                abstract_source = ?,
                tldr = COALESCE(NULLIF(tldr, ''), ?),
                keywords = ?,
                jel_codes = ?,
                primary_topic = ?,
                topics = ?,
                sdgs = ?,
                grants = ?,
                referenced_works = ?,
                oa_version = COALESCE(NULLIF(oa_version, ''), ?),
                license_url = COALESCE(NULLIF(license_url, ''), ?),
                cited_by_count = MAX(cited_by_count, ?),
                reference_count = COALESCE(reference_count, ?),
                fwci = COALESCE(fwci, ?),
                is_faculty_work = MAX(is_faculty_work, ?),
                updated_at = ?
            WHERE work_id = ?
            """,
            (
                pub_year,
                pub_date,
                venue_id,
                clean_text(stub.publisher) or None,
                new_doi,
                new_oa,
                norm_isbn,
                clean_text(stub.url) or None,
                abs_txt,
                new_abs_source,
                clean_text(stub.tldr) or None,
                new_kw,
                new_jel,
                new_primary_topic,
                new_topics,
                new_sdgs,
                new_grants,
                new_refs,
                clean_text(stub.oa_version) or None,
                clean_text(stub.license) or None,
                max(0, int(stub.cited_by_count or 0)),
                max(0, int(stub.reference_count)) if stub.reference_count is not None else None,
                round(float(stub.fwci), 4) if stub.fwci is not None else None,
                1 if stub.is_faculty_work else 0,
                now,
                work_id,
            ),
        )

    @staticmethod
    def _record_work_provenance(
        conn: sqlite3.Connection,
        work_id: int,
        title: str,
        disc_src: str,
        src_key: str,
        norm_doi: str | None,
        norm_oa_id: str | None,
        url: str | None,
        now: str,
    ) -> None:
        id_prov = "doi" if norm_doi else ("openalex_work" if norm_oa_id else None)
        ext_val = norm_doi or norm_oa_id
        record_source_evidence(
            conn,
            subject_type="work",
            subject_id=work_id,
            source_system=disc_src,
            source_key=src_key,
            source_url=url,
            raw_label=title,
            id_provider=id_prov,
            external_id=ext_val,
            now_iso=now,
        )

    def _upsert_work_authors(
        self,
        conn: sqlite3.Connection,
        work_id: int,
        stub: PublicationStub,
        disc_src: str,
    ) -> None:
        all_faculty, fac_by_id, fac_by_norm = self.queries.get_faculty_lookup(conn)
        pub_faculty_id = stub.faculty_id if stub.is_faculty_work else None
        primary_fac = fac_by_id.get(pub_faculty_id) if pub_faculty_id is not None else None
        authors = [clean_text(a) for a in stub.authors if clean_text(a)]
        if not authors and stub.is_faculty_work and primary_fac:
            authors = [str(primary_fac["full_name"])]

        for pos, raw_auth in enumerate(authors, start=1):
            norm_auth = normalize_name(raw_auth)
            if not norm_auth:
                continue
            matched_pid: int | None = None
            match_method: str | None = None
            match_conf: float | None = None

            canon_auth = self.overrides.canonicalize_name(raw_auth)
            if cand := fac_by_norm.get(canon_auth):
                matched_pid = int(cand["id"])
                match_method, match_conf = "exact_name_context", 0.95
            else:
                for cand in all_faculty:
                    if any(names_match_compatible(raw_auth, alias) for alias in cand["candidates"]):
                        matched_pid = int(cand["id"])
                        match_method, match_conf = "fuzzy_name_context", 0.88
                        break
            if matched_pid is None and primary_fac is not None and len(authors) == 1:
                matched_pid = int(primary_fac["id"])
                match_method, match_conf = "source_asserted", 0.90

            conn.execute(
                """
                INSERT OR IGNORE INTO work_contributions (
                    work_id, person_id, role, position, raw_person_name, normalized_person_name,
                    match_method, match_confidence, source_system
                ) VALUES (?, ?, 'author', ?, ?, ?, ?, ?, ?)
                """,
                (work_id, matched_pid, pos, raw_auth, norm_auth, match_method, match_conf, disc_src),
            )

    def upsert_publication(
        self,
        stub: PublicationStub,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        """Upsert a single work, its venue, contributions, and source provenance."""
        now = utc_now_iso()
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            return self._upsert_single_publication(active_conn, stub, now)

    def upsert_publications_batch(
        self,
        stubs: list[PublicationStub],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> list[int | None]:
        """Persist a batch of publications in a single SQLite unit-of-work transaction."""
        if not stubs:
            return []
        now = utc_now_iso()
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            if self.resolver.current_cache(active_conn) is not None:
                return [self._upsert_single_publication(active_conn, stub, now) for stub in stubs]
            with self.resolver.session(active_conn):
                return [self._upsert_single_publication(active_conn, stub, now) for stub in stubs]

    def _upsert_single_mentorship(self, conn: sqlite3.Connection, link: MentorshipLink) -> int | None:
        student_name = clean_text(link.student_name)
        student_norm = self.overrides.canonicalize_name(student_name)
        if not student_name or not student_norm:
            return None

        src = normalize_source_system_code(link.discovery_source, fallback="fea_portal")
        all_faculty, _, fac_by_norm = self.queries.get_faculty_lookup(conn)
        student_pid = link.student_faculty_id
        if student_pid is None:
            if exact := fac_by_norm.get(student_norm):
                student_pid = int(exact["id"])
            else:
                for cand in all_faculty:
                    if any(names_match_compatible(student_name, alias) for alias in cand["candidates"]):
                        student_pid = int(cand["id"])
                        break

        conf = max(-1.0, min(1.0, float(link.consistency_score))) if link.consistency_score is not None else 0.90
        if link.relation_type == "student_thesis":
            deg = normalize_degree_level_code(link.degree_level)
            prog_name = clean_text(link.student_program) or clean_text(link.student_department) or None
            def_date, _ = to_precision_date(link.defense_year)
            conn.execute(
                """
                UPDATE works SET
                    work_type = 'thesis',
                    degree_level = COALESCE(degree_level, ?),
                    program_name = COALESCE(program_name, ?),
                    defense_date = COALESCE(defense_date, ?),
                    publication_year = COALESCE(publication_year, ?)
                WHERE work_id = ?
                """,
                (deg, prog_name, def_date, link.defense_year, link.publication_id),
            )
            role = "co_advisor" if "co" in str(link.mentor_role or "").lower() else "advisor"
            mentor_norm = normalize_name(link.mentor_name) or "advisor"
            conn.execute(
                """
                INSERT OR IGNORE INTO work_contributions (
                    work_id, person_id, role, raw_person_name, normalized_person_name,
                    match_method, match_confidence, source_system
                ) VALUES (?, ?, ?, ?, ?, 'exact_name_context', ?, ?)
                """,
                (
                    link.publication_id,
                    link.mentor_faculty_id,
                    role,
                    clean_text(link.mentor_name) or "Advisor",
                    mentor_norm,
                    conf,
                    src,
                ),
            )

        if student_pid is not None:
            conn.execute(
                """
                UPDATE work_contributions
                SET person_id = COALESCE(person_id, ?),
                    match_method = COALESCE(match_method, 'exact_name_context'),
                    match_confidence = COALESCE(match_confidence, ?)
                WHERE work_id = ? AND role = 'author' AND normalized_person_name = ?
                """,
                (student_pid, conf, link.publication_id, student_norm),
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO work_contributions (
                work_id, person_id, role, position, raw_person_name, normalized_person_name,
                match_method, match_confidence, source_system
            ) VALUES (?, ?, 'author', 1, ?, ?, ?, ?, ?)
            """,
            (
                link.publication_id,
                student_pid,
                student_name,
                student_norm,
                "exact_name_context" if student_pid else None,
                conf if student_pid else None,
                src,
            ),
        )
        return link.publication_id

    def upsert_mentorship_link(
        self,
        link: MentorshipLink,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        """Persist a single thesis/advisor relation and student authorship link."""
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            return self._upsert_single_mentorship(active_conn, link)

    def upsert_mentorships_batch(
        self,
        pairs: list[tuple[PublicationStub, MentorshipLink]],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """Persist a batch of student theses and advisor edges in one transaction."""
        if not pairs:
            return 0
        now = utc_now_iso()
        saved = 0
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            def _apply_all() -> int:
                nonlocal saved
                for stub, link in pairs:
                    pid = self._upsert_single_publication(active_conn, stub, now)
                    if pid is None:
                        continue
                    link.publication_id = pid
                    if self._upsert_single_mentorship(active_conn, link) is not None:
                        saved += 1
                return saved

            if self.resolver.current_cache(active_conn) is not None:
                return _apply_all()
            with self.resolver.session(active_conn):
                return _apply_all()
