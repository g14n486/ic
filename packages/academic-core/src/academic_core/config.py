"""Shared TOML configuration loader and workspace path resolution."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .text import normalize_name


@dataclass(slots=True)
class WorkspacePaths:
    root: Path
    cache_dir: Path
    data_dir: Path
    logs_dir: Path
    http_cache_db: Path
    database: Path
    publications_cache_dir: Path
    publications_raw_dir: Path
    faculty_overrides: Path = field(default_factory=lambda: Path("faculty_overrides.toml"))

    def ensure_dirs(self) -> None:
        dirs = (
            self.cache_dir,
            self.data_dir,
            self.logs_dir,
            self.database.parent,
            self.publications_cache_dir,
            self.publications_raw_dir,
        )
        try:
            for directory in dirs:
                directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(
                f"Could not create workspace directories under '{self.root}': {exc}"
            ) from exc


@dataclass(slots=True)
class HttpSettings:
    user_agent: str
    timeout_seconds: int = 20
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 15.0
    max_retries: int = 1
    retry_backoff_seconds: float = 0.5
    request_delay_seconds: float = 0.25
    cache_ttl_hours: int = 168
    max_cache_body_bytes: int = 1_500_000
    safety_reserve_remaining: int = 5
    max_requests_per_source: int = 0
    mailto: str = "pesquisa-fea@usp.br"


@dataclass(slots=True)
class EntityResolutionSettings:
    fuzzy_threshold: float = 0.85
    runner_up_margin: float = 0.10
    year_window: int = 10


def find_config_file(config_path: str | Path | None = None) -> Path:
    """Resolve an explicit config path or walk up from cwd to locate `config.toml`."""
    if config_path is not None:
        candidate = Path(config_path).expanduser().resolve()
        if not candidate.exists():
            raise FileNotFoundError(f"Config file not found: '{candidate}'.")
        return candidate

    for parent in (Path.cwd(), *Path.cwd().parents):
        candidate = parent / "config.toml"
        if candidate.exists():
            return candidate

    raise FileNotFoundError(
        "Could not locate 'config.toml' in the current directory or its parents. "
        "Pass --config <path> explicitly."
    )


def load_toml(config_path: str | Path | None = None) -> tuple[Path, dict[str, Any]]:
    cfg_file = find_config_file(config_path)
    try:
        with cfg_file.open("rb") as fh:
            return cfg_file, tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML syntax in '{cfg_file}': {exc}") from exc
    except OSError as exc:
        raise OSError(f"Could not read '{cfg_file}': {exc}") from exc


def load_base_config(
    config_path: str | Path | None = None,
    *,
    ensure_dirs: bool = True,
) -> tuple[WorkspacePaths, HttpSettings, dict[str, Any]]:
    """Load shared `[paths]` and `[http]` sections alongside the full raw TOML mapping."""
    cfg_file, raw = load_toml(config_path)
    root = cfg_file.parent.resolve()

    try:
        p = raw["paths"]
        paths = WorkspacePaths(
            root=root,
            cache_dir=root / p["cache_dir"],
            data_dir=root / p["data_dir"],
            logs_dir=root / p.get("logs_dir", "logs"),
            http_cache_db=root / p["http_cache_db"],
            database=root / p["database"],
            publications_cache_dir=root / p["publications_cache_dir"],
            publications_raw_dir=root / p["publications_raw_dir"],
            faculty_overrides=root / p.get("faculty_overrides", "faculty_overrides.toml"),
        )
        if ensure_dirs:
            paths.ensure_dirs()

        h = raw["http"]
        timeout_sec = int(h.get("timeout_seconds", 20))
        http = HttpSettings(
            user_agent=str(h["user_agent"]),
            timeout_seconds=timeout_sec,
            connect_timeout_seconds=float(h.get("connect_timeout_seconds", min(5.0, float(timeout_sec)))),
            read_timeout_seconds=float(h.get("read_timeout_seconds", min(15.0, float(timeout_sec)))),
            max_retries=int(h.get("max_retries", 1)),
            retry_backoff_seconds=float(h.get("retry_backoff_seconds", 0.5)),
            request_delay_seconds=float(h.get("request_delay_seconds", 0.25)),
            cache_ttl_hours=int(h.get("cache_ttl_hours", 168)),
            max_cache_body_bytes=int(h.get("max_cache_body_bytes", 1_500_000)),
            safety_reserve_remaining=max(0, int(h.get("safety_reserve_remaining", 5))),
            max_requests_per_source=max(0, int(h.get("max_requests_per_source", 0))),
            mailto=str(h.get("mailto", "pesquisa-fea@usp.br")),
        )
    except KeyError as exc:
        raise ValueError(f"Missing required key {exc} in '{cfg_file}'.") from exc
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid configuration value in '{cfg_file}': {exc}") from exc

    return paths, http, raw


def load_entity_resolution_settings(raw: dict[str, Any]) -> EntityResolutionSettings:
    """Parse optional `[entity_resolution]` tuning parameters from loaded TOML."""
    er = raw.get("entity_resolution") or {}
    return EntityResolutionSettings(
        fuzzy_threshold=float(er.get("fuzzy_threshold", 0.85)),
        runner_up_margin=float(er.get("runner_up_margin", 0.10)),
        year_window=int(er.get("year_window", 10)),
    )


@dataclass(slots=True)
class FacultyOverrides:
    """Curated alias mappings and deterministic API ID pins for faculty resolution."""

    aliases: dict[str, str] = field(default_factory=dict)
    pins: dict[str, dict[str, str]] = field(default_factory=dict)

    def canonicalize_name(self, name: str) -> str:
        norm = normalize_name(name)
        seen: set[str] = set()
        while norm in self.aliases and norm not in seen:
            seen.add(norm)
            norm = normalize_name(self.aliases[norm])
        return norm

    def get_pin(self, name: str) -> dict[str, str]:
        return dict(self.pins.get(self.canonicalize_name(name), {}))


def load_faculty_overrides(path: Path | None) -> FacultyOverrides:
    """Load curated faculty aliases and ID pins from TOML, returning empty overrides if absent."""
    if path is None or not path.exists():
        return FacultyOverrides()
    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise ValueError(f"Could not load faculty overrides from '{path}': {exc}") from exc

    aliases = {
        normalize_name(str(k)): normalize_name(str(v))
        for k, v in (raw.get("aliases") or {}).items()
        if normalize_name(str(k)) and normalize_name(str(v))
    }
    pins: dict[str, dict[str, str]] = {}
    for raw_name, pin_data in (raw.get("pins") or {}).items():
        if not isinstance(pin_data, dict):
            continue
        norm_key = normalize_name(str(raw_name))
        if norm_key:
            pins[norm_key] = {str(k): str(v).strip() for k, v in pin_data.items() if v}
    return FacultyOverrides(aliases=aliases, pins=pins)
