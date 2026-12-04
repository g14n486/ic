"""Shared console (INFO) + timestamped file (DEBUG) logging setup."""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path


def configure_logging(logs_dir: Path, app_name: str) -> Path:
    """Configure root logging to write INFO to stdout and DEBUG to `logs/<app>_<ts>.log`."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / f"{app_name}_{datetime.now():%Y%m%d_%H%M%S}.log"

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    )

    root.addHandler(console)
    root.addHandler(file_handler)
    return log_file
