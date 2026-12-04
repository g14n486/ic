"""Stage 2 collector package: multi-source full-text publication resolver and archiver."""

from .config import (
    PlaywrightSettings,
    PubHttpSettings,
    PublicationFilters,
    PublicationsConfig,
    load_publications_config,
)
from .pipeline import PublicationsPipeline
from .repository import PublicationRepository

__all__ = [
    "PlaywrightSettings",
    "PubHttpSettings",
    "PublicationFilters",
    "PublicationRepository",
    "PublicationsConfig",
    "PublicationsPipeline",
    "load_publications_config",
]
