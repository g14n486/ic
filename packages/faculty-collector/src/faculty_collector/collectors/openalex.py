"""OpenAlex collector with batched `|` author/works queries, USP thesis discovery, and quota fail-fast."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from typing import Any

from academic_core.collection_tracking import CollectionRunTracker
from academic_core.http import (
    ApiRateLimitError,
    CachedHttpClient,
    HostCircuitOpenError,
    QuotaExhaustedError,
)
from academic_core.scoring import (
    compute_faculty_consistency_score,
    compute_mentorship_consistency_score,
    compute_publication_consistency_score,
)
from academic_core.text import (
    clean_text,
    extract_jel_codes,
    extract_openalex_work_enrichment,
    generate_search_name_variants,
    has_relevant_academic_domain,
    merge_semicolon_values,
    names_match_compatible,
    normalize_ascii,
    normalize_external_id,
    normalize_name,
    reconstruct_abstract,
)

from ..config import FacultyConfig
from ..models import FacultyUpsert, HistoricalEntry, MentorshipLink, PublicationStub
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)

_AUTHOR_ORCID_BATCH_SIZE = 50
_AUTHOR_WORKS_BATCH_SIZE = 25


class OpenAlexPageError(RuntimeError):
    """A works page could not be read (non-200 or invalid body).

    Pagination must stop loudly: treating this as "no more results" would record a
    truncated author as fully collected.
    """

    def __init__(self, url: str, status_code: int | None, detail: str = "") -> None:
        self.url = url
        self.status_code = status_code
        suffix = f": {detail}" if detail else ""
        super().__init__(f"OpenAlex works page failed (HTTP {status_code}){suffix}")


def _parse_json(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError as exc:
        logger.warning("[OpenAlex] Invalid JSON response (%s): %r", exc, (text or "")[:120])
        return None


def _has_economics_domain(author: dict[str, Any]) -> bool | None:
    return has_relevant_academic_domain(author.get("topics") or [])


def _author_year_overlaps(faculty: dict[str, Any], author: dict[str, Any]) -> bool:
    raw_first = faculty.get("first_seen_year")
    raw_last = faculty.get("last_seen_year")
    if raw_first is None and raw_last is None:
        return False
    first_yr = int(raw_first) if raw_first is not None else int(raw_last)  # type: ignore[arg-type]
    last_yr = int(raw_last) if raw_last is not None else first_yr
    low = first_yr - 10
    high = last_yr + 10
    return any(
        isinstance(c, dict) and c.get("year") and low <= int(c["year"]) <= high
        for c in (author.get("counts_by_year") or [])
    )


def _extract_display_name_alternatives(author: dict[str, Any]) -> list[str]:
    raw = author.get("display_name_alternatives") or []
    return list(dict.fromkeys(val for item in raw if isinstance(item, str) and (val := clean_text(item))))


def _extract_topics(author: dict[str, Any]) -> list[dict[str, Any]]:
    extracted: list[dict[str, Any]] = []
    for item in author.get("topics") or []:
        if not isinstance(item, dict):
            continue
        topic: dict[str, Any] = {
            "id": item.get("id"),
            "display_name": item.get("display_name"),
            "count": item.get("count"),
        }
        for level in ("subfield", "field", "domain"):
            node = item.get(level)
            if isinstance(node, dict):
                topic[level] = {"id": node.get("id"), "display_name": node.get("display_name")}
        if topic.get("display_name") or topic.get("id"):
            extracted.append(topic)
    return extracted


def _extract_author_affiliations_summary(author: dict[str, Any]) -> str | None:
    labels: list[str] = []
    for key in ("affiliations", "last_known_institutions"):
        for item in author.get(key) or []:
            if not isinstance(item, dict):
                continue
            raw_inst = item.get("institution")
            inst: dict[str, Any] = raw_inst if isinstance(raw_inst, dict) else item
            name = clean_text(inst.get("display_name"))
            if not name:
                continue
            country = clean_text(inst.get("country_code"))
            labels.append(f"{name} ({country})" if country else name)
    return merge_semicolon_values(None, labels)


class OpenAlexFacultyCollector:
    """Matches faculty records to OpenAlex authors and collects indexed works in batches."""

    def __init__(
        self,
        cfg: FacultyConfig,
        client: CachedHttpClient,
        repo: FacultyRepository,
        *,
        tracker: CollectionRunTracker | None = None,
    ) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
        self.tracker = tracker
        oa = cfg.sources.get("openalex", {})
        self.base_url = str(oa.get("base_url", "https://api.openalex.org")).rstrip("/")
        self.mailto = cfg.http.mailto
        self.api_key = str(oa.get("api_key") or os.environ.get("OPENALEX_API_KEY") or "").strip()
        self.max_works = int(oa.get("max_works_per_author", 0))
        self.per_page = min(200, max(1, int(oa.get("per_page", 200))))
        self._rate_limit_warned = False

    def _base_params(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        params: dict[str, str] = {"mailto": self.mailto}
        if self.api_key:
            params["api_key"] = self.api_key
        if extra:
            params.update(extra)
        return params

    def _fetch(self, url: str, params: dict[str, str] | None = None) -> Any:
        resp = self.client.get(
            url,
            params=self._base_params(params),
            service="openalex",
            raise_on_quota=True,
            raise_on_circuit_open=True,
        )
        if resp and resp.status_code == 429:
            if not self._rate_limit_warned:
                self._rate_limit_warned = True
                logger.warning(
                    "[OpenAlex] Rate limit reached (HTTP 429). Configure OPENALEX_API_KEY or [faculty.sources.openalex].api_key in config.toml."
                )
            raise ApiRateLimitError("openalex", url)
        return resp

    def _get_json(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        resp = self._fetch(url, params)
        return _parse_json(resp.text) if resp and resp.status_code == 200 else None

    def _get_works_page(self, url: str, params: dict[str, str]) -> dict[str, Any]:
        """Fetch one works page, raising `OpenAlexPageError` instead of returning an empty page on failure."""
        resp = self._fetch(url, params)
        if resp is None:
            raise OpenAlexPageError(url, None, "no response")
        if resp.status_code != 200:
            raise OpenAlexPageError(url, resp.status_code)
        payload = _parse_json(resp.text)
        if payload is None:
            raise OpenAlexPageError(url, resp.status_code, "invalid JSON body")
        return payload

    def _is_usp_affiliated(self, author: dict[str, Any]) -> bool:
        target_ror = self.cfg.search.instituicao_ror.lower()
        for key in ("last_known_institutions", "affiliations"):
            for item in author.get(key) or []:
                raw_inst = item.get("institution") if isinstance(item, dict) else None
                inst: dict[str, Any] = raw_inst if isinstance(raw_inst, dict) else (item if isinstance(item, dict) else {})
                ror = str(inst.get("ror") or "").lower()
                name = str(inst.get("display_name") or "").lower()
                if (target_ror and ror == target_ror) or "são paulo" in name or "sao paulo" in name or "usp" in name:
                    return True
        return False

    def _score_author_candidate(self, faculty: dict[str, Any], candidate: dict[str, Any]) -> int:
        target_name = faculty["full_name"]
        target_norm = faculty["normalized_name"]
        cand_names = [candidate.get("display_name") or "", *_extract_display_name_alternatives(candidate)]

        name_score = 0
        for cname in cand_names:
            cnorm = normalize_name(cname)
            if not cnorm:
                continue
            if cnorm == target_norm:
                name_score = max(name_score, 3)
            elif names_match_compatible(target_name, cname):
                name_score = max(name_score, 2 if len(cnorm.split()) >= len(target_norm.split()) else 1)

        if name_score == 0:
            return 0

        domain_ok = _has_economics_domain(candidate)
        if domain_ok is False:
            return 0

        score = name_score
        if self._is_usp_affiliated(candidate):
            score += 3
        if domain_ok is True:
            score += 2
        if _author_year_overlaps(faculty, candidate):
            score += 1
        return score

    def _query_and_pick_best(
        self,
        faculty: dict[str, Any],
        params: dict[str, str],
        *,
        min_score: int,
    ) -> tuple[dict[str, Any] | None, int]:
        payload = self._get_json(f"{self.base_url}/authors", params=params)
        results = (payload or {}).get("results") or []

        best_cand: dict[str, Any] | None = None
        best_score = min_score - 1
        for cand in results:
            score = self._score_author_candidate(faculty, cand)
            if score > best_score:
                best_score = score
                best_cand = cand
        return best_cand, best_score

    @staticmethod
    def _score_identity_source(target_norm: str, cand: dict[str, Any], *, default_source: str) -> str:
        disp = normalize_name(cand.get("display_name") or "")
        return "name_exact" if disp == target_norm else default_source

    def _find_author(self, faculty: dict[str, Any]) -> tuple[dict[str, Any] | None, float, str | None]:
        authors_url = f"{self.base_url}/authors"
        pin = self.repo.overrides.get_pin(faculty["full_name"])
        if pinned_oa_id := pin.get("openalex_id"):
            short_id = pinned_oa_id.rstrip("/").split("/")[-1]
            payload = self._get_json(f"{authors_url}/{short_id}")
            if payload and payload.get("id"):
                score = compute_faculty_consistency_score(
                    identity_source="pinned",
                    has_usp_affiliation=True if self._is_usp_affiliated(payload) else None,
                    domain_relevant=_has_economics_domain(payload),
                    year_overlap=_author_year_overlaps(faculty, payload) or None,
                )
                return payload, score, "pinned_openalex_id"

        if orcid_url := (pin.get("orcid_url") or faculty.get("orcid_url")):
            payload = self._get_json(authors_url, params={"filter": f"orcid:{orcid_url}"})
            results = (payload or {}).get("results") or []
            if results:
                cand = results[0]
                domain_ok = _has_economics_domain(cand)
                score = compute_faculty_consistency_score(
                    identity_source="orcid",
                    has_usp_affiliation=True if self._is_usp_affiliated(cand) else None,
                    domain_relevant=domain_ok,
                    year_overlap=_author_year_overlaps(faculty, cand) or None,
                )
                note = "non_economics_topics_detected" if domain_ok is False else "orcid_exact"
                return cand, score, note

        variants = generate_search_name_variants(faculty["full_name"])
        target_ror = self.cfg.search.instituicao_ror.strip()
        target_norm = faculty["normalized_name"]

        if target_ror:
            for variant in variants:
                params = {
                    "search": variant,
                    "filter": f"affiliations.institution.ror:{target_ror}",
                    "per-page": "5",
                }
                cand, raw_score = self._query_and_pick_best(faculty, params, min_score=4)
                if cand is not None:
                    c_score = compute_faculty_consistency_score(
                        identity_source=self._score_identity_source(target_norm, cand, default_source="name_variant"),
                        has_usp_affiliation=True,
                        domain_relevant=_has_economics_domain(cand),
                        year_overlap=_author_year_overlaps(faculty, cand) or None,
                    )
                    return cand, c_score, f"usp_ror_variant_score_{raw_score}"

        for idx, variant in enumerate(variants):
            params = {"search": variant, "per-page": "5"}
            cand, raw_score = self._query_and_pick_best(faculty, params, min_score=3 if idx == 0 else 4)
            if cand is not None:
                c_score = compute_faculty_consistency_score(
                    identity_source=self._score_identity_source(target_norm, cand, default_source="name_variant"),
                    has_usp_affiliation=bool(self._is_usp_affiliated(cand)),
                    domain_relevant=_has_economics_domain(cand),
                    year_overlap=_author_year_overlaps(faculty, cand) or None,
                )
                return cand, c_score, f"unscoped_variant_score_{raw_score}"
        return None, 0.0, None

    def _find_student_author(self, student: dict[str, Any]) -> tuple[str | None, float]:
        existing_oa = clean_text(student.get("faculty_openalex_id") or student.get("student_openalex_id"))
        if existing_oa:
            return existing_oa.rstrip("/").split("/")[-1], 0.9

        student_name = clean_text(student.get("student_name"))
        student_norm = clean_text(student.get("student_normalized_name")) or normalize_name(student_name)
        if not student_name or not student_norm:
            return None, 0.0

        defense_yr = student.get("defense_year")
        fake_fac = {
            "full_name": student_name,
            "normalized_name": student_norm,
            "first_seen_year": defense_yr,
            "last_seen_year": defense_yr,
        }
        target_ror = self.cfg.search.instituicao_ror.strip()
        if target_ror:
            for variant in generate_search_name_variants(student_name)[:2]:
                cand, _ = self._query_and_pick_best(
                    fake_fac,
                    {"search": variant, "filter": f"affiliations.institution.ror:{target_ror}", "per-page": "5"},
                    min_score=5,
                )
                if cand and cand.get("id"):
                    c_score = compute_faculty_consistency_score(
                        identity_source=self._score_identity_source(student_norm, cand, default_source="name_variant"),
                        has_usp_affiliation=True,
                        domain_relevant=_has_economics_domain(cand),
                        year_overlap=_author_year_overlaps(fake_fac, cand) or None,
                    )
                    return str(cand["id"]).rstrip("/").split("/")[-1], c_score
        return None, 0.0

    def _work_to_stub(
        self,
        work: dict[str, Any],
        *,
        faculty_id: int | None,
        author_consistency_score: float | None,
        is_faculty_work: bool,
    ) -> PublicationStub | None:
        title = clean_text(work.get("display_name") or work.get("title"))
        if not title:
            return None
        raw_primary = work.get("primary_location")
        primary: dict[str, Any] = raw_primary if isinstance(raw_primary, dict) else {}
        raw_src = primary.get("source")
        src_dict: dict[str, Any] = raw_src if isinstance(raw_src, dict) else {}
        venue = src_dict.get("display_name")
        authors = [
            clean_text((a.get("author") or {}).get("display_name"))
            for a in (work.get("authorships") or [])
            if isinstance(a, dict) and (a.get("author") or {}).get("display_name")
        ]
        pub_year = work.get("publication_year")
        pub_date = work.get("publication_date")
        doi = work.get("doi")
        has_doi = bool(doi and "/" in str(doi))
        pub_score = compute_publication_consistency_score(
            has_doi=has_doi,
            faculty_consistency_score=author_consistency_score,
            authoritative_source=True,
            missing_date=not bool(pub_date or pub_year),
        )
        abstract_text = reconstruct_abstract(work.get("abstract_inverted_index"))
        enriched = extract_openalex_work_enrichment(work)
        jel = merge_semicolon_values(None, extract_jel_codes(abstract_text))
        return PublicationStub(
            faculty_id=faculty_id if is_faculty_work else None,
            is_faculty_work=is_faculty_work,
            title=title,
            external_id=work.get("id"),
            publication_year=int(pub_year) if pub_year else None,
            publication_date=pub_date,
            work_type=work.get("type"),
            venue=venue,
            language=work.get("language"),
            doi=doi,
            url=primary.get("landing_page_url") or doi or work.get("id"),
            cited_by_count=work.get("cited_by_count"),
            authors=authors,
            discovery_source="openalex",
            abstract=abstract_text,
            keywords=enriched.get("keywords"),
            isbn=enriched.get("isbn"),
            issn=enriched.get("issn"),
            publisher=enriched.get("publisher"),
            primary_topic=enriched.get("primary_topic"),
            topics=enriched.get("topics"),
            sdgs=enriched.get("sdgs"),
            fwci=enriched.get("fwci"),
            reference_count=enriched.get("reference_count"),
            referenced_works=enriched.get("referenced_works"),
            grants=enriched.get("grants"),
            license=enriched.get("license"),
            oa_version=enriched.get("oa_version"),
            author_affiliations=enriched.get("author_affiliations"),
            jel_codes=jel,
            consistency_score=pub_score,
        )

    def _collect_works(
        self,
        faculty_id: int | None,
        author_id_url: str,
        *,
        author_consistency_score: float | None = None,
        is_faculty_work: bool = True,
        student_contexts: list[dict[str, Any]] | None = None,
    ) -> int:
        short_id = author_id_url.rstrip("/").split("/")[-1]
        works_url = f"{self.base_url}/works"
        collected = 0
        page = 1

        while self.max_works <= 0 or collected < self.max_works:
            batch_size = self.per_page if self.max_works <= 0 else min(self.per_page, self.max_works - collected)
            params = {
                "filter": f"authorships.author.id:{short_id}",
                "per-page": str(batch_size),
                "page": str(page),
                "sort": "publication_year:desc",
            }
            payload = self._get_works_page(works_url, params)
            results = payload.get("results") or []
            if not results:
                break

            contexts = student_contexts or []
            stubs: list[PublicationStub] = []
            work_authors: list[list[str]] = []

            for work in results:
                stub = self._work_to_stub(
                    work,
                    faculty_id=faculty_id,
                    author_consistency_score=author_consistency_score,
                    is_faculty_work=is_faculty_work,
                )
                if stub is None:
                    continue
                stubs.append(stub)
                work_authors.append(stub.authors)
                collected += 1

            pub_ids = self.repo.upsert_publications_batch(stubs)
            if contexts:
                for pub_id, authors, stub in zip(pub_ids, work_authors, stubs, strict=True):
                    if pub_id is None:
                        continue
                    for ctx in contexts:
                        mentor_name = clean_text(ctx.get("mentor_name"))
                        if not mentor_name or ctx.get("mentor_faculty_id") is None:
                            continue
                        is_coauthored = any(names_match_compatible(mentor_name, a) for a in authors)
                        self.repo.upsert_mentorship_link(
                            MentorshipLink(
                                publication_id=pub_id,
                                mentor_faculty_id=int(ctx["mentor_faculty_id"]),
                                mentor_name=mentor_name,
                                mentor_role=clean_text(ctx.get("mentor_role")) or "orientador",
                                student_name=clean_text(ctx.get("student_name")),
                                student_faculty_id=ctx.get("student_faculty_id"),
                                student_openalex_id=short_id,
                                student_department=clean_text(ctx.get("student_department")) or None,
                                student_program=clean_text(ctx.get("student_program")) or None,
                                degree_level=clean_text(ctx.get("degree_level")).lower(),
                                defense_year=ctx.get("defense_year"),
                                relation_type="student_paper",
                                is_mentor_coauthored=is_coauthored,
                                consistency_score=stub.consistency_score,
                                discovery_source="openalex",
                            )
                        )

            meta_count = int(((payload or {}).get("meta") or {}).get("count") or 0)
            if page * self.per_page >= meta_count:
                break
            page += 1
        return collected

    def _iter_works_pages(self, works_url: str, filter_expr: str) -> Iterator[list[dict[str, Any]]]:
        """Yield each page of works for `filter_expr`; raises `OpenAlexPageError` if a page cannot be read."""
        cursor: str | None = "*"
        while cursor:
            payload = self._get_works_page(
                works_url,
                {
                    "filter": filter_expr,
                    "per-page": str(self.per_page),
                    "cursor": cursor,
                    "sort": "publication_year:desc",
                },
            )
            results = payload.get("results") or []
            if not results:
                return
            yield results
            next_cursor = (payload.get("meta") or {}).get("next_cursor")
            if not next_cursor or len(results) < self.per_page:
                return
            cursor = str(next_cursor)

    def _store_faculty_works_page(self, results: list[dict[str, Any]], oa_to_fac: dict[str, dict[str, Any]]) -> int:
        stubs: list[PublicationStub] = []
        for work in results:
            matched_fac = self._first_matching_faculty(work, oa_to_fac)
            if matched_fac is None:
                continue
            stub = self._work_to_stub(
                work,
                faculty_id=int(matched_fac["id"]),
                author_consistency_score=matched_fac.get("consistency_score"),
                is_faculty_work=True,
            )
            if stub is not None:
                stubs.append(stub)
        if stubs:
            self.repo.upsert_publications_batch(stubs)
        return len(stubs)

    @staticmethod
    def _first_matching_faculty(work: dict[str, Any], oa_to_fac: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        for authorship in work.get("authorships") or ():
            author_id = normalize_external_id(
                "openalex_author", ((authorship.get("author") or {}).get("id") if isinstance(authorship, dict) else None)
            )
            if author_id and author_id in oa_to_fac:
                return oa_to_fac[author_id]
        return None

    def _record_works_page_failure(self, faculty_ids: list[int], error: OpenAlexPageError, *, works_kept: int) -> None:
        """Log loudly and record `not_collected` so a truncated author is never reported as collected."""
        logger.warning(
            "[OpenAlex Publications] %s — %d author(s) left incomplete (%d works kept); they will be retried next run.",
            error,
            len(faculty_ids),
            works_kept,
        )
        if not self.tracker:
            return
        detail = f"{error}; {works_kept} works stored before the failure"[:240]
        for faculty_id in faculty_ids:
            self.tracker.record_task(
                source_system_code="openalex",
                task_type_code="openalex_works",
                status="not_collected",
                entity_id=faculty_id,
                reason_code="http_error",
                detail=detail,
            )

    def _collect_works_batched(self, authors_with_oa: list[dict[str, Any]]) -> tuple[int, set[int]]:
        """Fetch works in batches of 25 OpenAlex author IDs via `|` filter, using cursor pagination.

        Returns the works stored and the ids of faculty whose pagination completed. A batch whose
        pagination fails is recorded as `not_collected` and excluded from the completed ids.
        """
        total_works = 0
        completed_ids: set[int] = set()
        works_url = f"{self.base_url}/works"

        for i in range(0, len(authors_with_oa), _AUTHOR_WORKS_BATCH_SIZE):
            chunk = authors_with_oa[i : i + _AUTHOR_WORKS_BATCH_SIZE]
            oa_to_fac: dict[str, dict[str, Any]] = {}
            for fac in chunk:
                if norm_oa := normalize_external_id("openalex_author", fac.get("openalex_id")):
                    oa_to_fac[norm_oa] = fac
            if not oa_to_fac:
                continue

            chunk_ids = [int(fac["id"]) for fac in chunk]
            works_in_chunk = 0
            try:
                for results in self._iter_works_pages(works_url, "authorships.author.id:" + "|".join(oa_to_fac)):
                    works_in_chunk += self._store_faculty_works_page(results, oa_to_fac)
            except OpenAlexPageError as exc:
                total_works += works_in_chunk
                self._record_works_page_failure(chunk_ids, exc, works_kept=works_in_chunk)
                continue

            total_works += works_in_chunk
            completed_ids.update(chunk_ids)
            if self.tracker:
                for faculty_id in chunk_ids:
                    self.tracker.record_task(
                        source_system_code="openalex",
                        task_type_code="openalex_works",
                        status="collected",
                        entity_id=faculty_id,
                    )
        return total_works, completed_ids

    def _save_matched_author(
        self,
        fac: dict[str, Any],
        author: dict[str, Any],
        consistency_score: float,
        match_notes: str | None,
    ) -> int:
        oa_id = author.get("id")
        orcid = author.get("orcid")
        awards_raw = author.get("awards_count")
        raw_stats = author.get("summary_stats")
        summary_stats: dict[str, Any] = raw_stats if isinstance(raw_stats, dict) else {}
        h_raw = summary_stats.get("h_index")
        i10_raw = summary_stats.get("i10_index")
        citedness_raw = summary_stats.get("2yr_mean_citedness")
        self.repo.upsert_faculty(
            FacultyUpsert(
                full_name=fac["full_name"],
                orcid_url=orcid,
                openalex_id=oa_id.rstrip("/").split("/")[-1] if oa_id else None,
                works_count_openalex=author.get("works_count"),
                cited_by_count_openalex=author.get("cited_by_count"),
                awards_count=int(awards_raw) if awards_raw is not None else None,
                display_name_alternatives=_extract_display_name_alternatives(author),
                topics=_extract_topics(author),
                h_index=int(h_raw) if isinstance(h_raw, int) else None,
                i10_index=int(i10_raw) if isinstance(i10_raw, int) else None,
                two_yr_mean_citedness=float(citedness_raw) if isinstance(citedness_raw, (int, float)) else None,
                affiliations_summary=_extract_author_affiliations_summary(author),
                consistency_score=consistency_score,
                match_notes=match_notes,
            )
        )

        yearly_saved = 0
        for year_item in author.get("counts_by_year") or []:
            if not isinstance(year_item, dict) or not year_item.get("year"):
                continue
            year = int(year_item["year"])
            works_cnt = int(year_item.get("works_count") or 0)
            oa_works_cnt = int(year_item.get("oa_works_count") or 0)
            cited_cnt = int(year_item.get("cited_by_count") or 0)
            self.repo.add_historical_record(
                HistoricalEntry(
                    faculty_id=fac["id"],
                    source_name="openalex",
                    source_url=oa_id or self.base_url,
                    record_type="Produção Científica Anual (OpenAlex)",
                    role_or_title=f"{works_cnt} publicações, {cited_cnt} citações",
                    date=str(year),
                    works_count=works_cnt,
                    oa_works_count=oa_works_cnt,
                    cited_by_count=cited_cnt,
                )
            )
            yearly_saved += 1
        return yearly_saved

    def collect_author_profiles(
        self,
        max_authors: int | None = None,
        *,
        recollect_all: bool = False,
    ) -> dict[str, Any]:
        """Match faculty to OpenAlex authors using batched ORCID lookups + targeted name searches."""
        faculty_list = self.repo.list_faculty_targets(include_student_representatives=False)
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        already_done = (
            self.tracker.already_collected_entities(
                source_system_code="openalex",
                task_type_code="openalex_profile",
                ttl_hours=self.cfg.http.cache_ttl_hours,
            )
            if (self.tracker and not recollect_all)
            else set()
        )
        pending = [f for f in faculty_list if int(f["id"]) not in already_done]

        matched = 0
        yearly_saved = 0
        unmatched = 0
        rate_limited = False
        processed_ids: set[int] = set()

        try:
            # Batch-resolve all faculty that already have an ORCID (up to 50 per request)
            with_orcid: list[dict[str, Any]] = []
            without_orcid: list[dict[str, Any]] = []
            for fac in pending:
                pin = self.repo.overrides.get_pin(fac["full_name"])
                if not pin.get("openalex_id") and (pin.get("orcid_url") or fac.get("orcid_url")):
                    with_orcid.append(fac)
                else:
                    without_orcid.append(fac)

            for i in range(0, len(with_orcid), _AUTHOR_ORCID_BATCH_SIZE):
                chunk = with_orcid[i : i + _AUTHOR_ORCID_BATCH_SIZE]
                orcid_map: dict[str, dict[str, Any]] = {}
                for fac in chunk:
                    pin = self.repo.overrides.get_pin(fac["full_name"])
                    norm_orc = normalize_external_id("orcid", pin.get("orcid_url") or fac.get("orcid_url"))
                    if norm_orc:
                        orcid_map[norm_orc] = fac

                if orcid_map:
                    orcid_filter = "|".join(f"https://orcid.org/{o}" for o in orcid_map)
                    payload = self._get_json(
                        f"{self.base_url}/authors",
                        params={"filter": f"orcid:{orcid_filter}", "per-page": str(_AUTHOR_ORCID_BATCH_SIZE)},
                    )
                    matched_orcids: set[str] = set()
                    for cand in (payload or {}).get("results") or []:
                        c_orc = normalize_external_id("orcid", cand.get("orcid"))
                        if not c_orc or c_orc not in orcid_map:
                            continue
                        fac = orcid_map[c_orc]
                        matched_orcids.add(c_orc)
                        domain_ok = _has_economics_domain(cand)
                        score = compute_faculty_consistency_score(
                            identity_source="orcid",
                            has_usp_affiliation=True if self._is_usp_affiliated(cand) else None,
                            domain_relevant=domain_ok,
                            year_overlap=_author_year_overlaps(fac, cand) or None,
                        )
                        note = "non_economics_topics_detected" if domain_ok is False else "orcid_exact"
                        yearly_saved += self._save_matched_author(fac, cand, score, note)
                        matched += 1
                        fid = int(fac["id"])
                        processed_ids.add(fid)
                        if self.tracker:
                            self.tracker.record_task(
                                source_system_code="openalex",
                                task_type_code="openalex_profile",
                                status="collected",
                                entity_id=fid,
                            )
                    for orc_key, fac in orcid_map.items():
                        if orc_key not in matched_orcids:
                            without_orcid.append(fac)

            for fac in without_orcid:
                fid = int(fac["id"])
                author, consistency_score, match_notes = self._find_author(fac)
                if not author:
                    self.repo.upsert_faculty(
                        FacultyUpsert(
                            full_name=fac["full_name"],
                            consistency_score=consistency_score,
                            match_notes=match_notes,
                        )
                    )
                    unmatched += 1
                    processed_ids.add(fid)
                    if self.tracker:
                        self.tracker.record_task(
                            source_system_code="openalex",
                            task_type_code="openalex_profile",
                            status="no_data",
                            entity_id=fid,
                        )
                    continue
                yearly_saved += self._save_matched_author(fac, author, consistency_score, match_notes)
                matched += 1
                processed_ids.add(fid)
                if self.tracker:
                    self.tracker.record_task(
                        source_system_code="openalex",
                        task_type_code="openalex_profile",
                        status="collected",
                        entity_id=fid,
                    )
        except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
            rate_limited = True
            logger.warning("[OpenAlex Profiles] %s — stopping profile stage cleanly and moving to next step.", exc)
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in pending
                    if int(f["id"]) not in processed_ids
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="openalex",
                    task_type_code="openalex_profile",
                    targets=remaining,
                    reason_code=getattr(exc, "reason_code", "http_429"),
                    detail=str(exc),
                )

        logger.info(
            "[OpenAlex Profiles] %d/%d matched, %d yearly counts saved, %d unmatched (rate_limited=%s)",
            matched,
            len(pending),
            yearly_saved,
            unmatched,
            rate_limited,
        )
        return {
            "authors_checked": len(pending),
            "authors_matched": matched,
            "yearly_counts_saved": yearly_saved,
            "authors_unmatched": unmatched,
            "rate_limited": rate_limited,
        }

    def collect_publications(
        self,
        max_authors: int | None = None,
        *,
        recollect_all: bool = False,
    ) -> dict[str, Any]:
        """Collect OpenAlex indexed works for matched faculty using batched `|` queries when uncapped."""
        faculty_list = self.repo.list_faculty_targets(include_student_representatives=False)
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        already_done = (
            self.tracker.already_collected_entities(
                source_system_code="openalex",
                task_type_code="openalex_works",
                ttl_hours=self.cfg.http.cache_ttl_hours,
            )
            if (self.tracker and not recollect_all)
            else set()
        )
        authors_with_oa = [
            fac
            for fac in faculty_list
            if fac.get("openalex_id") and int(fac["id"]) not in already_done
        ]
        total_works = 0
        rate_limited = False
        completed_ids: set[int] = set()

        try:
            if self.max_works <= 0 and len(authors_with_oa) > 1:
                total_works, completed_ids = self._collect_works_batched(authors_with_oa)
            else:
                for fac in authors_with_oa:
                    fid = int(fac["id"])
                    author_url = f"{self.base_url}/authors/{fac['openalex_id']}"
                    try:
                        total_works += self._collect_works(
                            fid,
                            author_url,
                            author_consistency_score=fac.get("consistency_score"),
                            is_faculty_work=True,
                        )
                    except OpenAlexPageError as exc:
                        self._record_works_page_failure([fid], exc, works_kept=0)
                        continue
                    completed_ids.add(fid)
                    if self.tracker:
                        self.tracker.record_task(
                            source_system_code="openalex",
                            task_type_code="openalex_works",
                            status="collected",
                            entity_id=fid,
                        )
        except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
            rate_limited = True
            logger.warning("[OpenAlex Publications] %s — stopping works stage cleanly and moving to next step.", exc)
            if self.tracker:
                remaining = [
                    (int(f["id"]), None, str(f["full_name"]))
                    for f in authors_with_oa
                    if int(f["id"]) not in completed_ids
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="openalex",
                    task_type_code="openalex_works",
                    targets=remaining,
                    reason_code=getattr(exc, "reason_code", "http_429"),
                    detail=str(exc),
                )

        logger.info(
            "[OpenAlex Publications] %d works collected across %d matched authors (rate_limited=%s)",
            total_works,
            len(authors_with_oa),
            rate_limited,
        )
        return {
            "authors_with_openalex": len(authors_with_oa),
            "publications_collected": total_works,
            "rate_limited": rate_limited,
        }

    def collect_usp_dissertations(self) -> dict[str, Any]:
        """Discover USP dissertations/theses in OpenAlex as resilient complement when USP portals are offline."""
        ror = self.cfg.search.instituicao_ror.strip()
        if not ror:
            return {"dissertations_saved": 0, "rate_limited": False}
        dept_kw = normalize_ascii(self.cfg.search.departamento_nome)
        faculty_rows = self.repo.list_faculty_targets(include_student_representatives=False)
        fac_by_norm = {r["normalized_name"]: r for r in faculty_rows}
        saved = 0
        rate_limited = False

        try:
            payload = self._get_json(
                f"{self.base_url}/works",
                params={
                    "filter": f"institutions.ror:{ror},type:dissertation",
                    "per-page": str(self.per_page),
                    "page": "1",
                    "sort": "publication_year:desc",
                },
            )
            results = (payload or {}).get("results") or []
            batch: list[tuple[PublicationStub, MentorshipLink | None]] = []
            for work in results:
                title = clean_text(work.get("display_name") or work.get("title"))
                if not title:
                    continue
                enriched = extract_openalex_work_enrichment(work)
                topic_txt = normalize_ascii(f"{enriched.get('primary_topic') or ''} {enriched.get('topics') or ''} {title}")
                if dept_kw and dept_kw not in topic_txt and "econom" not in topic_txt:
                    continue
                stub = self._work_to_stub(work, faculty_id=None, author_consistency_score=0.75, is_faculty_work=False)
                if stub is None:
                    continue
                matched_fac = next((fac_by_norm[normalize_name(a)] for a in stub.authors if normalize_name(a) in fac_by_norm), None)
                link = (
                    MentorshipLink(
                        publication_id=0,
                        mentor_faculty_id=int(matched_fac["id"]),
                        mentor_name=matched_fac["full_name"],
                        student_name=stub.authors[0] if stub.authors else "Autor USP",
                        student_department=self.cfg.search.departamento_nome,
                        degree_level="mestrado",
                        defense_year=stub.publication_year,
                        relation_type="student_thesis",
                        consistency_score=compute_mentorship_consistency_score(
                            mentor_exact_match=True,
                            institutional_unit_verified=True,
                            degree_level_known=False,
                            defense_year_known=(stub.publication_year is not None),
                        ),
                        discovery_source="openalex",
                    )
                    if matched_fac
                    else None
                )
                batch.append((stub, link))

            stubs_only = [s for s, _ in batch]
            pub_ids = self.repo.upsert_publications_batch(stubs_only)
            for pid, (_, link) in zip(pub_ids, batch, strict=True):
                if pid is not None and link is not None:
                    link.publication_id = pid
                    self.repo.upsert_mentorship_link(link)
                if pid is not None:
                    saved += 1

            if self.tracker:
                self.tracker.record_task(
                    source_system_code="openalex",
                    task_type_code="openalex_dissertations",
                    status="collected" if saved > 0 else "no_data",
                    target_key=f"openalex_dissertations:{ror}",
                )
        except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
            rate_limited = True
            logger.warning("[OpenAlex Dissertations] %s — stopping cleanly.", exc)
            if self.tracker:
                self.tracker.record_task(
                    source_system_code="openalex",
                    task_type_code="openalex_dissertations",
                    status="not_collected",
                    target_key=f"openalex_dissertations:{ror}",
                    reason_code=getattr(exc, "reason_code", "http_429"),
                    detail=str(exc),
                )
        return {"dissertations_saved": saved, "rate_limited": rate_limited}

    def collect_student_papers(
        self,
        max_students: int | None = None,
        degree_levels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Collect subsequent OpenAlex papers authored by FEA-USP mentored students."""
        edges = self.repo.list_mentored_students(degree_levels=degree_levels)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for edge in edges:
            grouped.setdefault(edge["student_normalized_name"], []).append(edge)

        student_items = list(grouped.items())
        if max_students is not None:
            student_items = student_items[:max_students]

        matched = 0
        papers_collected = 0
        rate_limited = False
        processed_students: set[str] = set()
        try:
            for student_norm, student_edges in student_items:
                primary_ctx = student_edges[0]
                oa_short_id, student_score = self._find_student_author(primary_ctx)
                processed_students.add(student_norm)
                if not oa_short_id:
                    continue
                student_pid = self.repo.ensure_student_person(
                    student_name=str(primary_ctx.get("student_name") or student_norm),
                    openalex_id=oa_short_id,
                    consistency_score=student_score,
                )
                for edge in student_edges:
                    if edge.get("student_faculty_id") is None:
                        edge["student_faculty_id"] = student_pid
                matched += 1
                try:
                    papers_collected += self._collect_works(
                        None,
                        f"{self.base_url}/authors/{oa_short_id}",
                        author_consistency_score=student_score,
                        is_faculty_work=False,
                        student_contexts=student_edges,
                    )
                except OpenAlexPageError as exc:
                    logger.warning("[OpenAlex Students] %s — papers of author %s are incomplete.", exc, oa_short_id)
        except (QuotaExhaustedError, ApiRateLimitError, HostCircuitOpenError) as exc:
            rate_limited = True
            logger.warning("[OpenAlex Student Papers] %s — stopping student papers stage cleanly.", exc)
            if self.tracker:
                remaining = [
                    (None, f"student:{sn}", str(edges[0].get("student_name") or sn))
                    for sn, edges in student_items
                    if sn not in processed_students
                ]
                self.tracker.mark_remaining_not_collected(
                    source_system_code="openalex",
                    task_type_code="student_openalex_works",
                    targets=remaining,
                    reason_code=getattr(exc, "reason_code", "http_429"),
                    detail=str(exc),
                )

        logger.info(
            "[OpenAlex Student Papers] %d/%d students matched, %d papers collected (rate_limited=%s)",
            matched,
            len(student_items),
            papers_collected,
            rate_limited,
        )
        return {
            "students_checked": len(student_items),
            "students_matched": matched,
            "student_papers_collected": papers_collected,
            "rate_limited": rate_limited,
        }
