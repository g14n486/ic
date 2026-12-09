"""CLI entry point for `collect-faculty`."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from academic_core.logging import configure_logging

from .config import load_faculty_config
from .pipeline import FacultyPipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect FEA-USP faculty, history, disciplines, and OpenAlex works.")
    parser.add_argument("--config", default=None, help="Path to config.toml (defaults to workspace root config.toml).")
    parser.add_argument("--departamento-slug", default=None, help="Override target department slug (e.g. economia, fea).")
    parser.add_argument("--departamento-nome", default=None, help="Override department display name.")
    parser.add_argument("--prefixo-jupiter", default=None, help="Override JúpiterWeb prefix (e.g. EAE, EAD, EAC).")
    parser.add_argument("--nome-filtro", default=None, help="Filter faculty by name substring.")
    parser.add_argument("--no-cache", action="store_true", help="Bypass local SQLite HTTP cache.")
    parser.add_argument("--skip-publications", action="store_true", help="Skip publication collection stages.")
    parser.add_argument("--skip-orcid-works", action="store_true", help="Skip ORCID works collection.")
    parser.add_argument("--skip-bdpi", action="store_true", help="Skip USP BDPI works collection.")
    parser.add_argument("--skip-mentorships", action="store_true", help="Skip FEA-USP mentor-student thesis collection.")
    parser.add_argument("--skip-student-papers", action="store_true", help="Skip mentored students' subsequent papers.")
    parser.add_argument("--degree-level", action="append", default=None, help="Filter mentorship collection by degree level (graduacao_tcc, mestrado, doutorado, livre_docencia).")
    parser.add_argument("--skip-jupiterweb", action="store_true", help="Skip JúpiterWeb disciplines.")
    parser.add_argument("--skip-janus", action="store_true", help="Skip Janus postgraduate disciplines.")
    parser.add_argument("--max-pub-authors", type=int, default=None, help="Cap faculty queried in OpenAlex.")
    parser.add_argument("--recollect-all", action="store_true", help="Force re-collection even for targets already marked collected.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log_file: Path | None = None
    try:
        cfg = load_faculty_config(args.config)
        log_file = configure_logging(cfg.paths.logs_dir, "faculty_collector")
        if args.departamento_slug:
            cfg.search.departamento_slug = args.departamento_slug
        if args.departamento_nome:
            cfg.search.departamento_nome = args.departamento_nome
        if args.prefixo_jupiter:
            cfg.search.departamento_prefixo_jupiter = args.prefixo_jupiter
        if args.nome_filtro is not None:
            cfg.search.servidores_nome_filtro = args.nome_filtro

        summary = FacultyPipeline(cfg, use_cache=not args.no_cache).run(
            skip_publications=args.skip_publications,
            skip_orcid_works=args.skip_orcid_works,
            skip_bdpi=args.skip_bdpi,
            skip_mentorships=args.skip_mentorships,
            skip_student_papers=args.skip_student_papers,
            degree_levels=args.degree_level,
            skip_jupiterweb=args.skip_jupiterweb,
            skip_janus=args.skip_janus,
            max_publication_authors=args.max_pub_authors,
            recollect_all=args.recollect_all,
        )
        summary["log_file"] = str(log_file)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        print("\n[WARN] Interrupted by user. Saved rows were preserved.", file=sys.stderr)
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
