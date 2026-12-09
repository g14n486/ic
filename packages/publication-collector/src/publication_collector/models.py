"""Cohesive domain models and unified metadata provenance merging for `collect-publications`."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from academic_core.text import clean_doi, merge_nested_dicts, merge_semicolon_values


@dataclass(slots=True)
class PublicationTarget:
    """Publication row selected from SQLite for full-text resolution."""

    publication_id: int
    title: str
    doi: str | None = None
    external_id: str | None = None
    publication_date: str | None = None
    work_type: str | None = None
    publication_category: str | None = None
    venue: str | None = None
    language: str | None = None
    authors: str | None = None
    publication_url: str | None = None
    pmcid: str | None = None
    prefetched_openalex_work: dict[str, Any] | None = None

    @property
    def cleaned_doi(self) -> str | None:
        return clean_doi(self.doi)

    @property
    def year_int(self) -> int | None:
        if self.publication_date and len(self.publication_date) >= 4 and self.publication_date[:4].isdigit():
            return int(self.publication_date[:4])
        return None

    @property
    def year_folder(self) -> str:
        return str(self.year_int) if self.year_int is not None else "unknown_year"


_FILL_IF_MISSING_ATTRS: tuple[str, ...] = (
    "doi",
    "isbn",
    "issn",
    "publisher",
    "primary_topic",
    "topics",
    "sdgs",
    "fwci",
    "reference_count",
    "referenced_works",
    "grants",
    "license",
    "oa_version",
    "tldr",
    "author_affiliations",
    "oa_url",
    "openalex_id",
    "pmcid",
    "arxiv_id",
)
_MERGE_SEMICOLON_ATTRS: tuple[str, ...] = ("keywords", "jel_codes")


@dataclass(slots=True)
class PublicationMetadata:
    """Unified bibliographic metadata + source provenance with non-destructive merging."""

    abstract: str | None = None
    abstract_source: str | None = None
    doi: str | None = None
    keywords: str | None = None
    isbn: str | None = None
    issn: str | None = None
    publisher: str | None = None
    primary_topic: str | None = None
    topics: str | None = None
    sdgs: str | None = None
    fwci: float | None = None
    reference_count: int | None = None
    referenced_works: str | None = None
    grants: str | None = None
    license: str | None = None
    oa_version: str | None = None
    tldr: str | None = None
    author_affiliations: str | None = None
    jel_codes: str | None = None
    language: str | None = None
    language_source: str | None = None
    is_oa: bool | None = None
    is_oa_source: str | None = None
    oa_status: str | None = None
    oa_status_source: str | None = None
    oa_url: str | None = None
    openalex_id: str | None = None
    pmcid: str | None = None
    arxiv_id: str | None = None
    biblio: dict[str, Any] = field(default_factory=dict)
    biblio_sources: list[str] = field(default_factory=list)
    sources_hit: list[str] = field(default_factory=list)

    def tag_source(self, source_name: str) -> None:
        """Assign `source_name` to any populated fields lacking explicit provenance."""
        if self.abstract and not self.abstract_source:
            self.abstract_source = source_name
        if self.language and not self.language_source:
            self.language_source = source_name
        if self.is_oa is not None and not self.is_oa_source:
            self.is_oa_source = source_name
        if self.oa_status and not self.oa_status_source:
            self.oa_status_source = source_name
        if self.biblio and source_name not in self.biblio_sources:
            self.biblio_sources.append(source_name)
        if source_name and source_name not in self.sources_hit:
            self.sources_hit.append(source_name)

    def merge_from(self, incoming: PublicationMetadata) -> None:
        """Fill missing fields from `incoming` without overwriting higher-priority values."""
        if not self.abstract and incoming.abstract:
            self.abstract = incoming.abstract
            self.abstract_source = incoming.abstract_source
        if not self.language and incoming.language:
            self.language = incoming.language
            self.language_source = incoming.language_source
        if self.is_oa is None and incoming.is_oa is not None:
            self.is_oa = incoming.is_oa
            self.is_oa_source = incoming.is_oa_source
        if not self.oa_status and incoming.oa_status:
            self.oa_status = incoming.oa_status
            self.oa_status_source = incoming.oa_status_source
        for attr in _FILL_IF_MISSING_ATTRS:
            if (getattr(self, attr) is None and getattr(incoming, attr) is not None) or (
                not getattr(self, attr) and getattr(incoming, attr)
            ):
                setattr(self, attr, getattr(incoming, attr))

        for attr in _MERGE_SEMICOLON_ATTRS:
            merged_val = merge_semicolon_values(getattr(self, attr), getattr(incoming, attr))
            if merged_val:
                setattr(self, attr, merged_val)

        if incoming.biblio:
            before = dict(self.biblio)
            merged = merge_nested_dicts(self.biblio, incoming.biblio)
            if merged != before:
                self.biblio = merged
                for src in incoming.biblio_sources:
                    if src not in self.biblio_sources:
                        self.biblio_sources.append(src)
        for src in incoming.sources_hit:
            if src not in self.sources_hit:
                self.sources_hit.append(src)

    def to_provenance_dict(self, *, download_source: str | None = None) -> dict[str, Any]:
        prov: dict[str, Any] = {}
        if self.abstract_source:
            prov["abstract"] = self.abstract_source
        if self.language_source:
            prov["language"] = self.language_source
        if self.is_oa_source:
            prov["is_oa"] = self.is_oa_source
        if self.oa_status_source:
            prov["oa_status"] = self.oa_status_source
        if self.biblio_sources:
            prov["biblio"] = list(self.biblio_sources)
        if download_source:
            prov["download"] = download_source
        if self.sources_hit:
            prov["sources_hit"] = list(self.sources_hit)
        return prov


@dataclass(slots=True)
class SourceResult:
    """Standardized output returned by any publication source plugin."""

    source_name: str
    pdf_urls: list[str] = field(default_factory=list)
    xml_urls: list[str] = field(default_factory=list)
    landing_urls: list[str] = field(default_factory=list)
    meta: PublicationMetadata = field(default_factory=PublicationMetadata)
    skipped_reason: str | None = None

    @property
    def has_anything(self) -> bool:
        return bool(
            self.pdf_urls
            or self.xml_urls
            or self.landing_urls
            or self.meta.doi
            or self.meta.abstract
            or self.meta.keywords
            or self.meta.isbn
            or self.meta.publisher
            or self.meta.tldr
            or self.meta.biblio
        )


@dataclass(slots=True)
class CandidateBundle:
    """Deduplicated URLs and merged metadata aggregated across multiple sources."""

    pdf_urls: list[str] = field(default_factory=list)
    xml_urls: list[str] = field(default_factory=list)
    landing_urls: list[str] = field(default_factory=list)
    url_sources: dict[str, str] = field(default_factory=dict)
    meta: PublicationMetadata = field(default_factory=PublicationMetadata)
    skipped_sources: list[tuple[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class AttemptLog:
    url: str
    phase: str
    outcome: str  # success | failed | rejected
    final_url: str | None = None
    http_status: int | None = None
    content_type: str | None = None
    detected_format: str | None = None
    bytes_received: int = 0
    reason: str | None = None


@dataclass(slots=True)
class DownloadResult:
    success: bool
    attempts: list[AttemptLog] = field(default_factory=list)
    final_url: str | None = None
    status_code: int | None = None
    content_type: str | None = None
    detected_format: str = "unknown"
    raw_bytes: bytes = b""
    byte_size: int = 0
    staging_path: Path | None = None
    sha256: str | None = None
    error: str | None = None
    rate_limited: bool = False
    skipped_sources: list[tuple[str, str]] = field(default_factory=list)
    download_source: str | None = None
    download_method: str | None = None
    discovered_landings: list[str] = field(default_factory=list)
    meta: PublicationMetadata = field(default_factory=PublicationMetadata)


def classify_download_method(attempts: list[AttemptLog], success: bool) -> str:
    """Map the winning attempt phase to a compact method label."""
    if not success:
        return "metadata_only"
    phase = next(((a.phase or "").strip().lower() for a in reversed(attempts) if a.outcome == "success"), "")
    if not phase:
        return "unknown"
    if phase.startswith("playwright"):
        return "playwright"
    if "content_negotiation" in phase:
        return "doi_negotiation"
    if phase in ("api_pdf", "api_xml"):
        return "api"
    if phase.startswith("curl_cffi_api_"):
        return "api_curl_cffi"
    if phase.startswith("curl_cffi_"):
        return "web_scraper_curl_cffi"
    if any(tok in phase for tok in ("scraper", "discovered_pdf", "landing", "meta_refresh")):
        return "web_scraper"
    return phase
