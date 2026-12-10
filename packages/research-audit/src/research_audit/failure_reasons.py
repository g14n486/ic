"""Meaning of `collection_tasks.reason_code` values for research inference.

A failed collection attempt says nothing about the work unless we know *why* it
failed. Treating every `not_collected` as "unavailable" turns our own rate
limiting into a property of the literature.
"""

from __future__ import annotations

from enum import StrEnum


class FailureNature(StrEnum):
    TRANSIENT = "transient"  # retrying later may succeed (our limits, network)
    PERMANENT = "permanent"  # the remote side answered definitively
    DEFECT = "defect"  # our parser/extractor failed; says nothing about the work


_TRANSIENT_REASONS = frozenset(
    {"http_429", "host_circuit_open", "connect_timeout", "read_timeout", "rate_limit_preventive"}
)
_PERMANENT_REASONS = frozenset({"http_error", "endpoint_unavailable"})
_DEFECT_REASONS = frozenset({"parse_error"})


def classify_failure(reason_code: str) -> FailureNature:
    """Classify a reason code; unknown codes are treated as defects so they get investigated."""
    if reason_code in _TRANSIENT_REASONS:
        return FailureNature.TRANSIENT
    if reason_code in _PERMANENT_REASONS:
        return FailureNature.PERMANENT
    if reason_code in _DEFECT_REASONS:
        return FailureNature.DEFECT
    return FailureNature.DEFECT


class FulltextOutcome(StrEnum):
    DOWNLOADED = "downloaded"
    RETRYABLE = "retryable"  # at least one source failed transiently
    DEFECTIVE = "defective"  # a source failed because of our own parsing, none transient
    EXHAUSTED = "exhausted"  # every attempted source answered definitively
    UNTRIED = "untried"  # no recorded attempt


def classify_fulltext_outcome(is_downloaded: bool, reason_codes: frozenset[str]) -> FulltextOutcome:
    """Summarize all recorded attempts for one work into what a researcher may conclude."""
    if is_downloaded:
        return FulltextOutcome.DOWNLOADED
    if not reason_codes:
        return FulltextOutcome.UNTRIED
    natures = {classify_failure(code) for code in reason_codes}
    if FailureNature.TRANSIENT in natures:
        return FulltextOutcome.RETRYABLE
    if FailureNature.DEFECT in natures:
        return FulltextOutcome.DEFECTIVE
    return FulltextOutcome.EXHAUSTED
