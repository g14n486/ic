"""CLI entry point for `audit-research`."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from academic_core.config import load_base_config

from . import attribution, coverage, gold, identity, rescore
from .database import file_sha256, open_readonly
from .gates import GateThresholds, evaluate_gates
from .report import (
    render_attribution_report,
    render_coverage_report,
    render_identity_report,
    render_precision_report,
    render_rescore_report,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_GATE_FAILED = 3


def _add_db_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default=None, help="Path to config.toml (defaults to workspace root config.toml).")
    parser.add_argument("--db", default=None, help="SQLite database to audit (defaults to the configured database).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="audit-research", description="Research-quality audits. Read-only, except `rescore --apply`.")
    commands = parser.add_subparsers(dest="command", required=True)

    cov = commands.add_parser("coverage", help="Coverage, bias indicators and data-quality report.")
    _add_db_arguments(cov)
    cov.add_argument("--output", default=None, help="Write the Markdown report here (default: stdout).")
    cov.add_argument("--min-openalex-recall", type=float, default=None, help="Gate: minimum recall vs OpenAlex (0-1).")
    cov.add_argument("--max-retryable-share", type=float, default=None, help="Gate: maximum share of works with only transient failures (0-1).")
    cov.add_argument("--max-defective-works", type=int, default=None, help="Gate: maximum works that failed through our own parser.")

    att = commands.add_parser("attribution", help="Screen faculty for works that may belong to a homonym.")
    _add_db_arguments(att)
    att.add_argument("--output", default=None, help="Write the Markdown report here (default: stdout).")
    att.add_argument("--contamination-threshold", type=float, default=attribution.DEFAULT_CONTAMINATION_THRESHOLD)
    att.add_argument("--identity-threshold", type=float, default=attribution.DEFAULT_IDENTITY_THRESHOLD)

    ident = commands.add_parser("identity", help="Evidence for/against each faculty's ORCID/OpenAlex identity.")
    _add_db_arguments(ident)
    ident.add_argument("--output", default=None, help="Write the Markdown report here (default: stdout).")
    ident.add_argument("--review-sheet", default=None, help="Write a CSV with blank decision columns for the flagged cases.")

    resc = commands.add_parser("rescore", help="Recompute consistency scores from audit evidence (dry run unless --apply).")
    _add_db_arguments(resc)
    resc.add_argument("--output", default=None, help="Write the Markdown report here (default: stdout).")
    resc.add_argument("--apply", action="store_true", help="Back up the database, then write the new scores.")

    sample = commands.add_parser("gold-sample", help="Draw a reproducible sample of attributions to annotate by hand.")
    _add_db_arguments(sample)
    sample.add_argument("--output", required=True, help="CSV file to create (keep it outside version control if it contains sensitive notes).")
    sample.add_argument("--size", type=int, default=200)
    sample.add_argument("--seed", type=int, required=True, help="Required: the seed is part of the research record.")

    evaluate = commands.add_parser("gold-evaluate", help="Compute attribution precision from an annotated sample.")
    evaluate.add_argument("annotated_csv")
    evaluate.add_argument("--key", default=None, help="Stratum key file (default: <annotated>.key.csv written by gold-sample).")
    return parser


def _resolve_database(args: argparse.Namespace) -> tuple[Path, Path]:
    paths, _, _ = load_base_config(args.config, ensure_dirs=False)
    db_path = Path(args.db) if args.db else paths.database
    return db_path, paths.root


def _db_label(db_path: Path, root: Path) -> str:
    try:
        return str(db_path.resolve().relative_to(root))
    except ValueError:
        return db_path.name


def _emit(markdown: str, output: str | None) -> None:
    if output is None:
        sys.stdout.write(markdown)
        return
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(markdown, encoding="utf-8")
    print(f"Wrote {target}", file=sys.stderr)


def _now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_coverage(args: argparse.Namespace) -> int:
    db_path, root = _resolve_database(args)
    thresholds = GateThresholds(args.min_openalex_recall, args.max_retryable_share, args.max_defective_works)
    gates_requested = any(v is not None for v in (thresholds.min_openalex_recall, thresholds.max_retryable_share, thresholds.max_defective_works))
    with open_readonly(db_path) as conn:
        recall = coverage.openalex_recall(conn)
        outcomes = coverage.fulltext_outcomes(conn)
        violations = evaluate_gates(thresholds, recall=recall, outcomes=outcomes) if gates_requested else None
        markdown = render_coverage_report(
            generated_at=_now_utc(),
            db_label=_db_label(db_path, root),
            db_sha256=file_sha256(db_path),
            panel=coverage.faculty_panel(conn),
            tiers=coverage.coverage_by_id_tier(conn),
            recall=recall,
            decades=coverage.coverage_by_decade(conn),
            work_types=coverage.work_type_distribution(conn),
            outcomes=outcomes,
            failures=coverage.source_failures(conn),
            quality=coverage.data_quality(conn, reference_year=datetime.now(UTC).year),
            violations=violations,
        )
    _emit(markdown, args.output)
    if violations:
        for violation in violations:
            print(f"[GATE FAILED] {violation}", file=sys.stderr)
        return EXIT_GATE_FAILED
    return EXIT_OK


def _run_attribution(args: argparse.Namespace) -> int:
    db_path, root = _resolve_database(args)
    with open_readonly(db_path) as conn:
        findings = attribution.audit_faculty_attribution(
            conn,
            contamination_threshold=args.contamination_threshold,
            identity_threshold=args.identity_threshold,
        )
    markdown = render_attribution_report(
        generated_at=_now_utc(),
        db_label=_db_label(db_path, root),
        db_sha256=file_sha256(db_path),
        findings=findings,
        contamination_threshold=args.contamination_threshold,
        identity_threshold=args.identity_threshold,
    )
    _emit(markdown, args.output)
    return EXIT_OK


def _run_identity(args: argparse.Namespace) -> int:
    db_path, root = _resolve_database(args)
    with open_readonly(db_path) as conn:
        assessments = identity.audit_identities(conn)
    markdown = render_identity_report(
        generated_at=_now_utc(),
        db_label=_db_label(db_path, root),
        db_sha256=file_sha256(db_path),
        assessments=assessments,
    )
    _emit(markdown, args.output)
    if args.review_sheet:
        written = identity.export_review_sheet(assessments, Path(args.review_sheet))
        print(f"Review sheet: {written} cases -> {args.review_sheet}", file=sys.stderr)
    return EXIT_OK


def _run_rescore(args: argparse.Namespace) -> int:
    db_path, root = _resolve_database(args)
    db_sha256 = file_sha256(db_path)
    with open_readonly(db_path) as conn:
        plan = rescore.plan_rescore(conn)
    backup = rescore.apply_rescore(db_path, plan) if args.apply else None
    if backup:
        print(f"Backup: {backup}", file=sys.stderr)
    _emit(
        render_rescore_report(
            generated_at=_now_utc(),
            db_label=_db_label(db_path, root),
            db_sha256=db_sha256,
            plan=plan,
            backup_name=backup.name if backup else None,
        ),
        args.output,
    )
    return EXIT_OK


def _run_gold_sample(args: argparse.Namespace) -> int:
    db_path, _ = _resolve_database(args)
    with open_readonly(db_path) as conn:
        flagged = gold.flagged_ids(attribution.audit_faculty_attribution(conn))
        written = gold.export_gold_sample(conn, Path(args.output), size=args.size, seed=args.seed, flagged_person_ids=flagged)
    print(
        f"Wrote {written} rows to {args.output} and the stratum key to {gold.key_path_for(Path(args.output))} "
        f"(seed={args.seed}, db sha256={file_sha256(db_path)}). Do not show the key to annotators.",
        file=sys.stderr,
    )
    return EXIT_OK


def _run_gold_evaluate(args: argparse.Namespace) -> int:
    annotated = Path(args.annotated_csv)
    key = Path(args.key) if args.key else gold.key_path_for(annotated)
    sys.stdout.write(render_precision_report(gold.evaluate_precision(annotated, key)))
    return EXIT_OK


_COMMANDS = {
    "coverage": _run_coverage,
    "attribution": _run_attribution,
    "identity": _run_identity,
    "rescore": _run_rescore,
    "gold-sample": _run_gold_sample,
    "gold-evaluate": _run_gold_evaluate,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _COMMANDS[args.command](args)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return EXIT_USAGE
    except sqlite3.Error as exc:
        print(f"[ERROR] SQLite error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
