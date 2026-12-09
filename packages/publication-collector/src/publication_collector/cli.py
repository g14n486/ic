"""CLI entry point for `collect-publications`."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

import requests
from academic_core.logging import configure_logging

from .config import load_publications_config
from .pipeline import PublicationsPipeline
from .sources import SourceRegistry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Resolve and archive full-text FEA-USP scientific publications.")
    parser.add_argument("--config", default=None, help="Path to config.toml (defaults to workspace root config.toml).")
    parser.add_argument("--list-sources", action="store_true", help="List all discovered publication sources and exit.")
    parser.add_argument("--min-year", type=int, default=None, help="Minimum publication year.")
    parser.add_argument("--max-year", type=int, default=None, help="Maximum publication year.")
    parser.add_argument("--docente", default=None, help="Filter by faculty or co-author substring.")
    parser.add_argument("--departamento", default=None, help="Filter by department substring.")
    parser.add_argument("--doi", default=None, help="Filter by DOI substring.")
    parser.add_argument("--only-with-doi", action="store_true", help="Restrict to publications with a DOI.")
    parser.add_argument("--category", action="append", default=None, help="Filter by publication_category (repeatable).")
    parser.add_argument("--corpus-role", action="append", default=None, help="Filter by corpus_role: faculty, fea_student_thesis, fea_student_paper (repeatable).")
    parser.add_argument("--degree-level", action="append", default=None, help="Filter by degree_level: graduacao_tcc, mestrado, doutorado, livre_docencia (repeatable).")
    parser.add_argument("--student-department", default=None, help="Filter by student_department substring (e.g. Economia, Administração).")
    parser.add_argument("--mentor", default=None, help="Filter by mentor_name substring.")
    parser.add_argument("--min-consistency-score", type=float, default=None, help="Minimum consistency_score in [-1.0, 1.0].")
    parser.add_argument("--only-sources", default=None, help="Comma-separated list of sources to run exclusively.")
    parser.add_argument("--exclude-sources", default=None, help="Comma-separated list of sources to skip.")
    parser.add_argument("--retry-metadata-only", action="store_true", help="Reprocess only `metadata_only` publications.")
    parser.add_argument("--retry-not-collected", action="store_true", help="Reprocess only `not_collected` publications.")
    parser.add_argument("--redownload", action="store_true", help="Reprocess already-downloaded publications too.")
    parser.add_argument("--no-playwright", action="store_true", help="Disable Playwright browser fallback.")
    parser.add_argument("--workers", type=int, default=None, help="Override API worker thread count.")
    parser.add_argument("--limit", type=int, default=None, help="Maximum publications to process.")
    return parser


def _split_csv(raw: str | None) -> list[str]:
    return [part.strip().lower() for part in (raw or "").split(",") if part.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log_file: Path | None = None
    try:
        cfg = load_publications_config(args.config, ensure_dirs=not args.list_sources)
        if args.list_sources:
            with requests.Session() as session:
                rows = SourceRegistry(session, cfg.http, sources_cfg=cfg.sources).describe_sources()
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return 0

        log_file = configure_logging(cfg.paths.logs_dir, "publication_collector")
        fl = cfg.filters
        if args.min_year is not None:
            fl.min_year = args.min_year
        if args.max_year is not None:
            fl.max_year = args.max_year
        if args.docente is not None:
            fl.faculty_name_contains = args.docente
        if args.departamento is not None:
            fl.departamento_contains = args.departamento
        if args.doi is not None:
            fl.doi_filter = args.doi
        if args.only_with_doi:
            fl.only_with_doi = True
        if args.category:
            fl.publication_categories = [c.strip().lower() for c in args.category if c.strip()]
        if args.corpus_role:
            fl.corpus_roles = [c.strip().lower() for c in args.corpus_role if c.strip()]
        if args.degree_level:
            fl.degree_levels = [d.strip().lower() for d in args.degree_level if d.strip()]
        if args.student_department is not None:
            fl.student_department_contains = args.student_department
        if args.mentor is not None:
            fl.mentor_name_contains = args.mentor
        if args.min_consistency_score is not None:
            fl.min_consistency_score = args.min_consistency_score
        if args.only_sources:
            fl.only_sources = _split_csv(args.only_sources)
        if args.exclude_sources:
            fl.exclude_sources = _split_csv(args.exclude_sources)
        if args.retry_metadata_only:
            fl.only_metadata_only = True
            fl.only_missing = True
        if args.retry_not_collected:
            fl.only_not_collected = True
            fl.only_missing = True
        if args.redownload:
            fl.only_missing = False
        if args.no_playwright:
            cfg.playwright.enabled = False
        if args.workers is not None:
            cfg.http.max_workers = max(1, args.workers)
        if args.limit is not None:
            fl.max_publications = max(0, args.limit)

        summary = PublicationsPipeline(cfg).run()
        summary["log_file"] = str(log_file)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        print("\n[WARN] Interrupted by user. Completed items were saved.", file=sys.stderr)
        return 130
    except (FileNotFoundError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        if log_file:
            logging.getLogger(__name__).exception("SQLite error: %s", exc)
        print(f"[ERROR] SQLite error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        if log_file:
            logging.getLogger(__name__).exception("Unexpected error: %s", exc)
            print(f"[ERROR] {exc} (details in {log_file})", file=sys.stderr)
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
