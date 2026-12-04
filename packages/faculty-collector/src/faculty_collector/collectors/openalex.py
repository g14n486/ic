"""OpenAlex collector for faculty bibliometric profiles and publication discovery."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from academic_core.http import ApiRateLimitError, CachedHttpClient
from academic_core.scoring import (
    compute_faculty_consistency_score,
    compute_publication_consistency_score,
)
from academic_core.text import (
    clean_text,
    generate_search_name_variants,
    has_relevant_academic_domain,
    names_match_compatible,
    normalize_name,
    reconstruct_abstract,
)

from ..config import FacultyConfig
from ..models import FacultyUpsert, HistoricalEntry, MentorshipLink, PublicationStub
from ..repository import FacultyRepository

logger = logging.getLogger(__name__)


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
    first_yr = faculty.get("first_seen_year")
    last_yr = faculty.get("last_seen_year")
    if first_yr is None and last_yr is None:
        return False
    low = int(first_yr if first_yr is not None else last_yr) - 10
    high = int(last_yr if last_yr is not None else first_yr) + 10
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
            if isinstance(node := item.get(level), dict):
                topic[level] = {"id": node.get("id"), "display_name": node.get("display_name")}
        if topic.get("display_name") or topic.get("id"):
            extracted.append(topic)
    return extracted


class OpenAlexFacultyCollector:
    """Matches faculty records to OpenAlex authors and collects their indexed publications."""

    def __init__(self, cfg: FacultyConfig, client: CachedHttpClient, repo: FacultyRepository) -> None:
        self.cfg = cfg
        self.client = client
        self.repo = repo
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

    def _get_json(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any] | None:
        full_params = self._base_params(params)
        resp = self.client.get(url, params=full_params)
        if resp and resp.status_code == 429:
            if not self._rate_limit_warned:
                self._rate_limit_warned = True
                logger.warning(
                    "[OpenAlex] Rate limit reached (HTTP 429). Configure OPENALEX_API_KEY or [faculty.sources.openalex].api_key in config.toml."
                )
            raise ApiRateLimitError("openalex", url)
        return _parse_json(resp.text) if resp and resp.status_code == 200 else None

    def _is_usp_affiliated(self, author: dict[str, Any]) -> bool:
        target_ror = self.cfg.search.instituicao_ror.lower()
        for key in ("last_known_institutions", "affiliations"):
            for item in author.get(key) or []:
                inst = item.get("institution", item) if isinstance(item, dict) else {}
                ror = (inst.get("ror") or "").lower()
                name = (inst.get("display_name") or "").lower()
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

    def _score_identity_source(self, target_norm: str, cand: dict[str, Any], *, default_source: str) -> str:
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
                    has_usp_affiliation=True if self._is_usp_affiliated(cand) else False,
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
            payload = self._get_json(works_url, params=params)
            results = (payload or {}).get("results") or []
            if not results:
                break

            contexts = student_contexts or []

            for work in results:
                title = clean_text(work.get("display_name") or work.get("title"))
                if not title:
                    continue
                primary = work.get("primary_location") or {}
                venue = (primary.get("source") or {}).get("display_name")
                authors = [
                    clean_text((a.get("author") or {}).get("display_name"))
                    for a in (work.get("authorships") or [])
                    if (a.get("author") or {}).get("display_name")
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
                pub_id = self.repo.upsert_publication(
                    PublicationStub(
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
                        abstract=reconstruct_abstract(work.get("abstract_inverted_index")),
                        consistency_score=pub_score,
                    )
                )
                if pub_id is not None and contexts:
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
                                consistency_score=pub_score,
                                discovery_source="openalex",
                            )
                        )
                collected += 1

            meta_count = int(((payload or {}).get("meta") or {}).get("count") or 0)
            if page * self.per_page >= meta_count:
                break
            page += 1
        return collected

    def collect_author_profiles(self, max_authors: int | None = None) -> dict[str, Any]:
        """Match faculty to OpenAlex authors and persist bibliometric profiles + yearly counts."""
        faculty_list = self.repo.list_faculty()
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        matched = 0
        yearly_saved = 0
        unmatched = 0
        rate_limited = False
        try:
            for fac in faculty_list:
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
                    continue

                matched += 1
                oa_id = author.get("id")
                orcid = author.get("orcid")
                awards_raw = author.get("awards_count")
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
                        consistency_score=consistency_score,
                        match_notes=match_notes,
                    )
                )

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
        except ApiRateLimitError as exc:
            rate_limited = True
            logger.warning("[OpenAlex Profiles] %s — stopping profile stage cleanly and moving to next step.", exc)

        logger.info(
            "[OpenAlex Profiles] %d/%d matched, %d yearly counts saved, %d unmatched (rate_limited=%s)",
            matched,
            len(faculty_list),
            yearly_saved,
            unmatched,
            rate_limited,
        )
        return {
            "authors_checked": len(faculty_list),
            "authors_matched": matched,
            "yearly_counts_saved": yearly_saved,
            "authors_unmatched": unmatched,
            "rate_limited": rate_limited,
        }

    def collect_publications(self, max_authors: int | None = None) -> dict[str, Any]:
        """Collect OpenAlex indexed works for faculty members already matched to an `openalex_id`."""
        faculty_list = self.repo.list_faculty()
        if max_authors is not None:
            faculty_list = faculty_list[:max_authors]

        authors_with_oa = [fac for fac in faculty_list if fac.get("openalex_id")]
        total_works = 0
        rate_limited = False
        try:
            for fac in authors_with_oa:
                author_url = f"{self.base_url}/authors/{fac['openalex_id']}"
                total_works += self._collect_works(
                    fac["id"],
                    author_url,
                    author_consistency_score=fac.get("consistency_score"),
                    is_faculty_work=True,
                )
        except ApiRateLimitError as exc:
            rate_limited = True
            logger.warning("[OpenAlex Publications] %s — stopping works stage cleanly and moving to next step.", exc)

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
        try:
            for _student_norm, student_edges in student_items:
                primary_ctx = student_edges[0]
                oa_short_id, student_score = self._find_student_author(primary_ctx)
                if not oa_short_id:
                    continue
                matched += 1
                papers_collected += self._collect_works(
                    None,
                    f"{self.base_url}/authors/{oa_short_id}",
                    author_consistency_score=student_score,
                    is_faculty_work=False,
                    student_contexts=student_edges,
                )
        except ApiRateLimitError as exc:
            rate_limited = True
            logger.warning("[OpenAlex Student Papers] %s — stopping student papers stage cleanly.", exc)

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
