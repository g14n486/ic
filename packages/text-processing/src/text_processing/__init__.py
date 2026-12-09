"""Stage 3 text processing package: local full-text extraction and journal ranking enrichment."""

from .extractor import ExtractedDocumentMetadata, extract_document_metadata, extract_text_from_file
from .pipeline import TextProcessingPipeline
from .rankings import JournalRanking, JournalRankingLookup

__all__ = [
    "ExtractedDocumentMetadata",
    "JournalRanking",
    "JournalRankingLookup",
    "TextProcessingPipeline",
    "extract_document_metadata",
    "extract_text_from_file",
]
