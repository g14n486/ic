"""CLI entry point for `process-texts` (Stage 3 local text extraction & journal rankings)."""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from academic_core.config import load_base_config
from academic_core.logging import configure_logging

from .pipeline import TextProcessingPipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract metadata from archived publications and apply Qualis/SJR rankings.")
    parser.add_argument("--config", default=None, help="Path to config.toml (defaults to workspace root config.toml).")
    parser.add_argument("--qualis-csv", default=None, help="Path to local Qualis CAPES CSV/TSV file.")
    parser.add_argument("--sjr-csv", default=None, help="Path to local Scimago SJR CSV/TSV file.")
    parser.add_argument("--limit", type=int, default=0, help="Maximum downloaded publications to process (0 = all).")
    parser.add_argument("--workers", type=int, default=4, help="Worker threads for parallel text extraction (default: 4).")
    parser.add_argument("--reprocess", action="store_true", help="Re-extract files already marked as processed.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log_file: Path | None = None
    try:
        paths, _, _ = load_base_config(args.config)
        log_file = configure_logging(paths.logs_dir, "text_processing")
        qualis_path = Path(args.qualis_csv) if args.qualis_csv else None
        sjr_path = Path(args.sjr_csv) if args.sjr_csv else None
        summary = TextProcessingPipeline(
            paths.database,
            qualis_csv=qualis_path,
            sjr_csv=sjr_path,
            limit=max(0, args.limit),
            reprocess=args.reprocess,
            workers=max(1, args.workers),
        ).run()
        summary["log_file"] = str(log_file)
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        print("\n[WARN] Interrupted by user.", file=sys.stderr)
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
