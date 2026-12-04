"""Stage 1 collector package: FEA-USP faculty, history, disciplines, and works."""

from .config import FacultyConfig, SearchFilter, load_faculty_config
from .pipeline import FacultyPipeline
from .repository import FacultyRepository

__all__ = [
    "FacultyConfig",
    "FacultyPipeline",
    "FacultyRepository",
    "SearchFilter",
    "load_faculty_config",
]
