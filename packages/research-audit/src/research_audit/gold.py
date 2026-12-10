"""Gold-set tooling: draw a sample for manual annotation and score the result.

Without a hand-labelled reference there is no measured error rate for the
person resolution, only the pipeline's own confidence. See
docs/qualidade/protocolo_validacao.md for the annotation protocol.
"""

from __future__ import annotations

import csv
import math
import random
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .attribution import AttributionFinding

LABEL_CORRECT = "correct"
LABEL_INCORRECT = "incorrect"
LABEL_UNCERTAIN = "uncertain"
VALID_LABELS = frozenset({LABEL_CORRECT, LABEL_INCORRECT, LABEL_UNCERTAIN})

STRATUM_FLAGGED = "flagged_faculty"
STRATUM_BOTH_IDS = "orcid+openalex"
STRATUM_OPENALEX_ONLY = "openalex_only"
_STRATA = (STRATUM_FLAGGED, STRATUM_BOTH_IDS, STRATUM_OPENALEX_ONLY)

# The annotation sheet deliberately omits the stratum (it would reveal which rows the screen
# flagged); strata live in a separate key file that only the evaluation reads.
SAMPLE_COLUMNS = (
    "contribution_id", "person_id", "person_name", "work_id", "title",
    "publication_year", "doi", "work_topic", "match_method", "match_confidence",
    "label", "annotator", "notes",
)
KEY_COLUMNS = ("contribution_id", "stratum")
_WILSON_Z_95 = 1.959964


@dataclass(frozen=True)
class Proportion:
    successes: int
    total: int

    @property
    def estimate(self) -> float | None:
        return self.successes / self.total if self.total else None

    @property
    def wilson_95(self) -> tuple[float, float] | None:
        return wilson_interval(self.successes, self.total)


@dataclass(frozen=True)
class PrecisionReport:
    labeled: int
    unlabeled: int
    uncertain: int
    overall: Proportion
    lower_bound_if_uncertain_wrong: Proportion
    by_stratum: dict[str, Proportion]


def wilson_interval(successes: int, total: int) -> tuple[float, float] | None:
    """95% Wilson score interval; behaves well for small samples and extreme proportions."""
    if total == 0:
        return None
    p = successes / total
    z2 = _WILSON_Z_95**2
    denominator = 1 + z2 / total
    center = (p + z2 / (2 * total)) / denominator
    margin = _WILSON_Z_95 * math.sqrt(p * (1 - p) / total + z2 / (4 * total**2)) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


def _stratum_of(tier_both_ids: bool, flagged: bool) -> str:
    if flagged:
        return STRATUM_FLAGGED
    return STRATUM_BOTH_IDS if tier_both_ids else STRATUM_OPENALEX_ONLY


def key_path_for(sheet: Path) -> Path:
    return sheet.with_name(f"{sheet.stem}.key{sheet.suffix}")


def export_gold_sample(
    conn: sqlite3.Connection,
    output: Path,
    *,
    size: int,
    seed: int,
    flagged_person_ids: frozenset[int] = frozenset(),
) -> int:
    """Write a reproducible, stratified sample of resolved authorships for annotation.

    The same database and seed always yield the same rows, so two annotators
    receive the same sheet. Strata are sampled in equal shares so rare, risky
    groups are not drowned out by the large, mostly-correct ones. The sheet is
    blind to the strata; `key_path_for(output)` maps each row to its stratum.
    """
    rows = conn.execute(
        """
        SELECT c.contribution_id, c.person_id, p.full_name, p.orcid IS NOT NULL AND p.openalex_id IS NOT NULL AS both_ids,
               w.work_id, w.title, w.publication_year, w.doi, w.primary_topic, c.match_method, c.match_confidence
        FROM work_contributions c
        JOIN persons p ON p.person_id = c.person_id
        JOIN works w ON w.work_id = c.work_id
        WHERE p.is_fea_faculty = 1 AND c.role = 'author'
        ORDER BY c.contribution_id
        """
    ).fetchall()
    by_stratum: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        by_stratum[_stratum_of(bool(row["both_ids"]), int(row["person_id"]) in flagged_person_ids)].append(row)

    rng = random.Random(seed)
    per_stratum = max(1, size // len(_STRATA))
    chosen: list[tuple[str, sqlite3.Row]] = []
    for stratum in _STRATA:
        pool = by_stratum.get(stratum, [])
        chosen.extend((stratum, row) for row in rng.sample(pool, min(per_stratum, len(pool))))

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(SAMPLE_COLUMNS)
        for _, row in chosen:
            writer.writerow([
                row["contribution_id"], row["person_id"], row["full_name"], row["work_id"],
                row["title"], row["publication_year"], row["doi"], row["primary_topic"],
                row["match_method"], row["match_confidence"], "", "", "",
            ])
    with key_path_for(output).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(KEY_COLUMNS)
        writer.writerows((row["contribution_id"], stratum) for stratum, row in chosen)
    return len(chosen)


def _read_strata(key_csv: Path) -> dict[str, str]:
    with key_csv.open(newline="", encoding="utf-8") as handle:
        return {row["contribution_id"]: row["stratum"] for row in csv.DictReader(handle)}


def evaluate_precision(annotated_csv: Path, key_csv: Path) -> PrecisionReport:
    """Score an annotated sample: precision of the attributions with Wilson intervals.

    `uncertain` rows are excluded from the point estimate but reported, and a
    pessimistic lower bound counts them all as wrong, so doubt is never hidden.
    """
    strata = _read_strata(key_csv)
    labeled = unlabeled = uncertain = 0
    correct = incorrect = 0
    stratum_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    with annotated_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            label = (row.get("label") or "").strip().lower()
            if not label:
                unlabeled += 1
                continue
            if label not in VALID_LABELS:
                raise ValueError(f"Invalid label {label!r} for contribution {row.get('contribution_id')}")
            labeled += 1
            if label == LABEL_UNCERTAIN:
                uncertain += 1
                continue
            stratum = strata.get(row["contribution_id"])
            if stratum is None:
                raise ValueError(f"Contribution {row['contribution_id']} is not in the key file {key_csv}")
            counts = stratum_counts[stratum]
            counts[1] += 1
            if label == LABEL_CORRECT:
                correct += 1
                counts[0] += 1
            else:
                incorrect += 1
    return PrecisionReport(
        labeled=labeled,
        unlabeled=unlabeled,
        uncertain=uncertain,
        overall=Proportion(correct, correct + incorrect),
        lower_bound_if_uncertain_wrong=Proportion(correct, correct + incorrect + uncertain),
        by_stratum={name: Proportion(c[0], c[1]) for name, c in sorted(stratum_counts.items())},
    )


def flagged_ids(findings: list[AttributionFinding]) -> frozenset[int]:
    return frozenset(f.person_id for f in findings if f.needs_review)
