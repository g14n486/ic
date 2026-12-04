"""Data source collectors for `collect-faculty`."""

from .fea_portal import FeaPortalCollector
from .janus import JanusCollector
from .jupiterweb import JupiterWebCollector
from .mentorships import MentorshipCollector
from .openalex import OpenAlexFacultyCollector
from .orcid import OrcidCollector
from .usp_bdpi import UspBdpiFacultyCollector

__all__ = [
    "FeaPortalCollector",
    "JanusCollector",
    "JupiterWebCollector",
    "MentorshipCollector",
    "OpenAlexFacultyCollector",
    "OrcidCollector",
    "UspBdpiFacultyCollector",
]
