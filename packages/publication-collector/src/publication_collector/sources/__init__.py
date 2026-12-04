"""Pluggable publication sources with automatic discovery and prioritized resolution."""

from .base import BaseSource, SourceContext, derive_publisher_candidates, safe_json
from .registry import SourceRegistry, discover_sources, register_source

__all__ = [
    "BaseSource",
    "SourceContext",
    "SourceRegistry",
    "derive_publisher_candidates",
    "discover_sources",
    "register_source",
    "safe_json",
]
