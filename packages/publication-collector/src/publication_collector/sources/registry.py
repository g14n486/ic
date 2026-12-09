"""Source plugin registry and prioritized multi-source discovery."""

from __future__ import annotations

import importlib
import logging
import pkgutil
import threading
from pathlib import Path
from typing import Any

import requests
from academic_core.http import (
    ApiRateLimitError,
    HostCircuitBreaker,
    HostCircuitOpenError,
    QuotaExhaustedError,
    ServiceQuotaGuard,
    classify_request_exception_reason,
)

from ..config import PubHttpSettings
from ..models import CandidateBundle, PublicationTarget, SourceResult
from .base import BaseSource, SourceContext, derive_publisher_candidates

logger = logging.getLogger(__name__)

_REGISTERED_CLASSES: dict[str, type[BaseSource]] = {}
_DISCOVERED = False


def register_source(cls: type[BaseSource]) -> type[BaseSource]:
    if not issubclass(cls, BaseSource):
        raise TypeError(f"{cls!r} must subclass BaseSource")
    if not cls.name:
        raise ValueError(f"{cls.__name__} must define a non-empty `name`")
    _REGISTERED_CLASSES[cls.name] = cls
    return cls


def discover_sources(*, force: bool = False) -> dict[str, type[BaseSource]]:
    global _DISCOVERED
    if _DISCOVERED and not force:
        return dict(_REGISTERED_CLASSES)

    pkg_dir = Path(__file__).resolve().parent
    pkg_name = __package__ or "publication_collector.sources"
    for mod in pkgutil.iter_modules([str(pkg_dir)]):
        if mod.name.startswith("_") or mod.name in ("base", "registry"):
            continue
        try:
            importlib.import_module(f"{pkg_name}.{mod.name}")
        except Exception as exc:
            logger.warning("Failed to load source plugin '%s.%s': %s", pkg_name, mod.name, exc)

    _DISCOVERED = True
    return dict(_REGISTERED_CLASSES)


_SOURCE_PROBE_URLS: dict[str, str] = {
    "openalex": "https://api.openalex.org/",
    "unpaywall": "https://api.unpaywall.org/",
    "crossref": "https://api.crossref.org/",
    "semantic_scholar": "https://api.semanticscholar.org/",
    "openaire": "https://api.openaire.eu/",
    "core": "https://api.core.ac.uk/",
    "usp_bdpi": "https://repositorio.usp.br/",
    "capes": "https://dadosabertos.capes.gov.br/",
    "scielo": "https://search.scielo.org/",
}


class SourceRegistry:
    """Manages enabled source plugins and runs prioritized discovery."""

    def __init__(
        self,
        session: requests.Session,
        http_cfg: PubHttpSettings,
        sources_cfg: dict[str, dict[str, Any]] | None = None,
        cache_dir: Path | None = None,
        *,
        rate_limited_sources: set[str] | None = None,
        rate_limit_lock: threading.Lock | None = None,
        circuit_breaker: HostCircuitBreaker | None = None,
        quota_guard: ServiceQuotaGuard | None = None,
    ) -> None:
        self.session = session
        self.http_cfg = http_cfg
        self.sources_cfg = sources_cfg or {}
        self.cache_dir = cache_dir
        self.rate_limited_sources: set[str] = rate_limited_sources if rate_limited_sources is not None else set()
        self._rate_limit_lock: threading.Lock = rate_limit_lock or threading.Lock()
        self.circuit_breaker = circuit_breaker or HostCircuitBreaker()
        self.quota_guard = quota_guard or ServiceQuotaGuard(
            default_delay_seconds=http_cfg.request_delay_seconds,
            safety_reserve_remaining=getattr(http_cfg, "safety_reserve_remaining", 5),
            max_requests_per_source=getattr(http_cfg, "max_requests_per_source", 0),
        )
        self._instances: dict[str, BaseSource] = {
            name: cls() for name, cls in discover_sources().items()
        }

    def is_rate_limited(self, source_name: str) -> bool:
        with self._rate_limit_lock:
            return source_name in self.rate_limited_sources or bool(self.quota_guard.is_exhausted(source_name))

    def mark_rate_limited(self, source_name: str, reason_code: str = "http_429") -> bool:
        """Mark `source_name` quota-exhausted; returns True if newly marked."""
        self.quota_guard.mark_exhausted(source_name, reason_code)
        with self._rate_limit_lock:
            if source_name in self.rate_limited_sources:
                return False
            self.rate_limited_sources.add(source_name)
            return True

    def _effective_priority(self, source: BaseSource) -> int:
        raw = self.sources_cfg.get(source.name, {}).get("priority")
        if raw is not None:
            try:
                return int(raw)
            except (TypeError, ValueError):
                pass
        return source.priority

    def describe_sources(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for name, inst in sorted(self._instances.items(), key=lambda kv: (self._effective_priority(kv[1]), kv[0])):
            rows.append({
                "name": name,
                "tier": inst.tier,
                "phase": inst.phase,
                "priority": self._effective_priority(inst),
                "requires_doi": inst.requires_doi,
                "enabled": inst.is_enabled(self.sources_cfg.get(name, {})),
                "description": inst.description,
            })
        return rows

    def get_sources(
        self,
        *,
        phase: str | None = None,
        only_names: list[str] | None = None,
        exclude_names: list[str] | None = None,
    ) -> list[BaseSource]:
        allowed = {n.strip().lower() for n in only_names if n.strip()} if only_names else None
        excluded = {n.strip().lower() for n in exclude_names if n.strip()} if exclude_names else set()
        selected: list[BaseSource] = []
        for name, inst in self._instances.items():
            if phase and inst.phase != phase:
                continue
            if name.lower() in excluded:
                continue
            if allowed is not None and name.lower() not in allowed:
                continue
            if allowed is None and not inst.is_enabled(self.sources_cfg.get(name, {})):
                continue
            selected.append(inst)
        selected.sort(key=lambda s: (self._effective_priority(s), s.name))
        return selected

    def query_source(self, source: BaseSource, target: PublicationTarget) -> SourceResult:
        ctx = SourceContext(
            session=self.session,
            http_cfg=self.http_cfg,
            target=target,
            cache_dir=self.cache_dir,
            source_cfg=self.sources_cfg.get(source.name, {}),
        )
        if not source.can_handle(ctx):
            return SourceResult(source_name=source.name)

        probe_url = _SOURCE_PROBE_URLS.get(source.name, f"https://{source.name}/")
        if self.is_rate_limited(source.name):
            return SourceResult(source_name=source.name, skipped_reason="http_429")
        if self.circuit_breaker.is_blocked(probe_url):
            return SourceResult(source_name=source.name, skipped_reason="host_circuit_open")

        try:
            self.quota_guard.acquire(source.name, probe_url)
            res = source.fetch(ctx)
            self.circuit_breaker.record_success(probe_url)
            if res.has_anything:
                res.meta.tag_source(source.name)
            return res
        except (QuotaExhaustedError, ApiRateLimitError) as exc:
            reason_code = getattr(exc, "reason_code", "http_429")
            if self.mark_rate_limited(source.name, reason_code):
                logger.warning(
                    "[%s] Quota/rate limit reached (%s) — skipping source for remaining items and marking not_collected.",
                    source.name,
                    exc,
                )
            return SourceResult(source_name=source.name, skipped_reason=reason_code)
        except HostCircuitOpenError:
            return SourceResult(source_name=source.name, skipped_reason="host_circuit_open")
        except requests.RequestException as exc:
            reason_code = classify_request_exception_reason(exc)
            if self.circuit_breaker.record_failure(probe_url, reason_code):
                logger.warning("[%s] Host circuit opened after repeated failures (%s).", source.name, reason_code)
            logger.debug("Source '%s' failed (DOI=%s): %s", source.name, target.cleaned_doi, exc)
            return SourceResult(source_name=source.name, skipped_reason=reason_code)
        except (ValueError, OSError) as exc:
            logger.debug("Source '%s' failed (DOI=%s): %s", source.name, target.cleaned_doi, exc)
            return SourceResult(source_name=source.name)

    def query_named(self, name: str, target: PublicationTarget) -> SourceResult:
        inst = self._instances.get(name)
        return self.query_source(inst, target) if inst else SourceResult(source_name=name)

    def discover(
        self,
        target: PublicationTarget,
        *,
        phase: str | None = "extended",
        only_sources: list[str] | None = None,
        exclude_sources: list[str] | None = None,
        include_heuristics: bool = False,
    ) -> CandidateBundle:
        bundle = CandidateBundle()
        if target.pmcid:
            bundle.meta.pmcid = target.pmcid

        pdfs: list[str] = []
        xmls: list[str] = []
        landings: list[str] = []

        for source in self.get_sources(phase=phase, only_names=only_sources, exclude_names=exclude_sources):
            res = self.query_source(source, target)
            if res.skipped_reason:
                bundle.skipped_sources.append((source.name, res.skipped_reason))
            for url in res.pdf_urls:
                pdfs.append(url)
                bundle.url_sources.setdefault(url, source.name)
            for url in res.xml_urls:
                xmls.append(url)
                bundle.url_sources.setdefault(url, source.name)
            for url in res.landing_urls:
                landings.append(url)
                bundle.url_sources.setdefault(url, source.name)

            bundle.meta.merge_from(res.meta)
            if bundle.meta.doi and not target.cleaned_doi:
                target.doi = bundle.meta.doi
            if bundle.meta.pmcid and not target.pmcid:
                target.pmcid = bundle.meta.pmcid

        if include_heuristics:
            h_pdfs, h_landings = derive_publisher_candidates(target.doi, landings)
            pdfs.extend(h_pdfs)
            landings.extend(h_landings)

        bundle.pdf_urls = list(dict.fromkeys(pdfs))
        bundle.xml_urls = list(dict.fromkeys(xmls))
        bundle.landing_urls = list(dict.fromkeys(landings))
        return bundle
