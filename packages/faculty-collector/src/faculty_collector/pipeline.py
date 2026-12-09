"""Stage 1 pipeline orchestrating isolated collectors separated by information type."""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any

from academic_core.collection_tracking import CollectionRunTracker
from academic_core.config import load_faculty_overrides
from academic_core.db import checkpoint_wal
from academic_core.http import CachedHttpClient, HttpCache

from .collectors import (
    FeaPortalCollector,
    JanusCollector,
    JupiterWebCollector,
    MentorshipCollector,
    OpenAlexFacultyCollector,
    OrcidCollector,
    UspBdpiFacultyCollector,
)
from .config import FacultyConfig
from .repository import FacultyRepository

logger = logging.getLogger(__name__)


class FacultyPipeline:
    """Coordinates HTTP caching, SQLite persistence, and information-type collection stages."""

    def __init__(self, cfg: FacultyConfig, *, use_cache: bool = True) -> None:
        self.cfg = cfg
        self.cache = HttpCache(
            cfg.paths.http_cache_db,
            ttl_hours=cfg.http.cache_ttl_hours,
            max_body_bytes=cfg.http.max_cache_body_bytes,
        )
        self.repo = FacultyRepository(
            cfg.paths.database,
            overrides=load_faculty_overrides(cfg.paths.faculty_overrides),
        )
        self.client = CachedHttpClient(cfg.http, self.cache, use_cache=use_cache)

    def _run_stage(
        self,
        stage_key: str,
        label: str,
        fn: Callable[[], Any],
        stages: dict[str, Any],
        timings: dict[str, float],
    ) -> None:
        logger.info("Running stage '%s': %s", stage_key, label)
        t0 = time.perf_counter()
        stages[stage_key] = fn()
        elapsed = round(time.perf_counter() - t0, 3)
        timings[stage_key] = elapsed
        logger.info("Stage '%s' completed in %.3fs", stage_key, elapsed)

    def run(
        self,
        *,
        skip_publications: bool = False,
        skip_bibliometrics: bool = False,
        skip_orcid: bool = False,
        skip_orcid_works: bool = False,
        skip_bdpi: bool = False,
        skip_mentorships: bool = False,
        skip_student_papers: bool = False,
        skip_jupiterweb: bool = False,
        skip_janus: bool = False,
        degree_levels: list[str] | None = None,
        max_publication_authors: int | None = None,
        recollect_all: bool = False,
    ) -> dict[str, Any]:
        src = dict(self.cfg.sources)
        stages: dict[str, Any] = {}
        timings: dict[str, float] = {}
        summary: dict[str, Any] = {
            "search_params": dataclasses.asdict(self.cfg.search),
            "stages": stages,
            "stage_timings_seconds": timings,
        }
        tracker = CollectionRunTracker(self.cfg.paths.database, "faculty")
        tracker.start()
        run_status = "completed"
        try:
            if src.get("enable_fea_portal", True):
                fea = FeaPortalCollector(self.cfg, self.client, self.repo, tracker=tracker)
                self._run_stage(
                    "faculty_directory",
                    f"FEA Portal directory ({self.cfg.search.departamento_nome})",
                    fea.collect_faculty_directory,
                    stages,
                    timings,
                )
                if src.get("enable_fea_profiles", True):
                    self._run_stage(
                        "faculty_profiles",
                        "FEA Portal individual profiles",
                        lambda: fea.collect_individual_profiles(recollect_all=recollect_all),
                        stages,
                        timings,
                    )
                self._run_stage(
                    "institutional_leadership",
                    f"FEA Portal department leadership history ({self.cfg.search.departamento_nome})",
                    fea.collect_leadership_history,
                    stages,
                    timings,
                )

            if src.get("enable_orcid", True) and not skip_orcid:
                orcid = OrcidCollector(self.cfg, self.client, self.repo, tracker=tracker)
                self._run_stage(
                    "orcid_identities",
                    "ORCID researcher identities & profile links",
                    lambda: orcid.collect_identities(
                        max_authors=max_publication_authors,
                        recollect_all=recollect_all,
                    ),
                    stages,
                    timings,
                )

            if src.get("enable_openalex", True):
                oa = OpenAlexFacultyCollector(self.cfg, self.client, self.repo, tracker=tracker)
                if not skip_bibliometrics:
                    self._run_stage(
                        "author_bibliometrics",
                        "OpenAlex author profiles & annual metrics",
                        lambda: oa.collect_author_profiles(
                            max_authors=max_publication_authors,
                            recollect_all=recollect_all,
                        ),
                        stages,
                        timings,
                    )
                if not skip_publications:
                    self._run_stage(
                        "publication_catalog",
                        "OpenAlex works catalog",
                        lambda: oa.collect_publications(
                            max_authors=max_publication_authors,
                            recollect_all=recollect_all,
                        ),
                        stages,
                        timings,
                    )

            if (
                src.get("enable_orcid", True)
                and src.get("enable_orcid_works", True)
                and not skip_orcid
                and not skip_orcid_works
                and not skip_publications
            ):
                orcid_works = OrcidCollector(self.cfg, self.client, self.repo, tracker=tracker)
                self._run_stage(
                    "orcid_works",
                    "ORCID researcher works catalog",
                    lambda: orcid_works.collect_works(
                        max_authors=max_publication_authors,
                        recollect_all=recollect_all,
                    ),
                    stages,
                    timings,
                )

            if src.get("enable_usp_bdpi", True) and not skip_bdpi and not skip_publications:
                bdpi = UspBdpiFacultyCollector(self.cfg, self.client, self.repo, tracker=tracker)
                self._run_stage(
                    "usp_bdpi_publications",
                    "USP BDPI institutional works catalog",
                    lambda: bdpi.collect(
                        max_authors=max_publication_authors,
                        recollect_all=recollect_all,
                    ),
                    stages,
                    timings,
                )

            if src.get("enable_jupiterweb", True) and not skip_jupiterweb:
                self._run_stage(
                    "undergraduate_disciplines",
                    f"JúpiterWeb undergraduate disciplines ({self.cfg.search.departamento_prefixo_jupiter})",
                    JupiterWebCollector(self.cfg, self.client, self.repo, tracker=tracker).collect,
                    stages,
                    timings,
                )

            if src.get("enable_janus", True) and not skip_janus:
                self._run_stage(
                    "postgraduate_disciplines",
                    "Janus postgraduate disciplines",
                    JanusCollector(self.cfg, self.client, self.repo, tracker=tracker).collect,
                    stages,
                    timings,
                )

            if src.get("enable_mentorships", True) and not skip_mentorships:
                if degree_levels:
                    mentorship_cfg = dict(src.get("mentorships") or {})
                    mentorship_cfg["degree_levels"] = list(degree_levels)
                    src["mentorships"] = mentorship_cfg
                mentorships = MentorshipCollector(self.cfg, self.client, self.repo, tracker=tracker)
                self._run_stage(
                    "student_mentorships",
                    "FEA-USP mentor-student theses & dissertations",
                    lambda: mentorships.collect(max_mentors=max_publication_authors),
                    stages,
                    timings,
                )
                if src.get("enable_openalex", True):
                    oa_dissert = OpenAlexFacultyCollector(self.cfg, self.client, self.repo, tracker=tracker)
                    self._run_stage(
                        "usp_dissertations_openalex",
                        "OpenAlex USP thesis & dissertation discovery",
                        oa_dissert.collect_usp_dissertations,
                        stages,
                        timings,
                    )

            if src.get("enable_student_papers", True) and src.get("enable_openalex", True) and not skip_student_papers and not skip_publications:
                oa_students = OpenAlexFacultyCollector(self.cfg, self.client, self.repo, tracker=tracker)
                effective_levels = degree_levels or list((src.get("mentorships") or {}).get("degree_levels") or []) or None
                self._run_stage(
                    "student_publications",
                    "FEA-USP mentored students subsequent papers (OpenAlex)",
                    lambda: oa_students.collect_student_papers(
                        max_students=max_publication_authors,
                        degree_levels=effective_levels,
                    ),
                    stages,
                    timings,
                )

            summary["database_counts"] = self.repo.summary_counts()
            summary["cache_stats"] = self.cache.stats()
            summary["quota_stats"] = self.client.quota_guard.stats()
            warnings_summary = tracker.emit_warnings(to_stderr=True)
            summary["not_collected"] = warnings_summary
            summary["warnings"] = warnings_summary["messages"]
            return summary
        except Exception:
            run_status = "failed"
            raise
        finally:
            tracker.finish(run_status=run_status)
            self.client.close()
            checkpoint_wal(self.cfg.paths.database)
