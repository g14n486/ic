"""Quality gates: turn coverage numbers into a pass/fail a pipeline can act on."""

from __future__ import annotations

from dataclasses import dataclass

from .coverage import OpenAlexRecall
from .failure_reasons import FulltextOutcome


@dataclass(frozen=True)
class GateThresholds:
    min_openalex_recall: float | None = None
    max_retryable_share: float | None = None
    max_defective_works: int | None = None


def evaluate_gates(
    thresholds: GateThresholds,
    *,
    recall: OpenAlexRecall,
    outcomes: dict[FulltextOutcome, int],
) -> list[str]:
    """Return one human-readable violation per failed gate (empty list = all passed)."""
    violations: list[str] = []
    if thresholds.min_openalex_recall is not None:
        observed = recall.recall
        if observed is None:
            violations.append("OpenAlex recall could not be computed (no faculty with a declared works count)")
        elif observed < thresholds.min_openalex_recall:
            violations.append(f"OpenAlex recall {observed:.1%} is below the required {thresholds.min_openalex_recall:.1%}")
    total_works = sum(outcomes.values())
    if thresholds.max_retryable_share is not None and total_works:
        share = outcomes[FulltextOutcome.RETRYABLE] / total_works
        if share > thresholds.max_retryable_share:
            violations.append(
                f"{share:.1%} of works have only transient full-text failures (limit {thresholds.max_retryable_share:.1%}); retry before concluding anything"
            )
    if thresholds.max_defective_works is not None:
        defective = outcomes[FulltextOutcome.DEFECTIVE]
        if defective > thresholds.max_defective_works:
            violations.append(f"{defective} works failed because of our own parsing (limit {thresholds.max_defective_works})")
    return violations
