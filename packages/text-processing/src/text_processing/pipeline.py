"""Stage 3 orchestration pipeline: extract local full-text metadata and enrich journal rankings."""

from __future__ import annotations

import logging
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from academic_core.db import checkpoint_wal, sqlite_unit_of_work

from .extractor import ExtractedDocumentMetadata, extract_document_metadata, extract_text_from_file
from .rankings import JournalRankingLookup
from .repository import TextProcessingRepository

logger = logging.getLogger(__name__)


def _process_target_tuple(
    item: tuple[int, int, str, str | None],
) -> tuple[int, ExtractedDocumentMetadata] | None:
    work_id, _work_file_id, raw_file_path, detected_format = item
    raw_path = Path(raw_file_path)
    if not raw_path.exists():
        return None
    text, page_count = extract_text_from_file(raw_path, detected_format)
    extracted = extract_document_metadata(text, page_count=page_count)
    return work_id, extracted


def _process_single_row(row: dict[str, Any]) -> tuple[int, ExtractedDocumentMetadata] | None:
    return _process_target_tuple(
        (
            int(row["id"]),
            int(row.get("work_file_id") or 0),
            str(row["raw_file_path"]),
            row.get("detected_format"),
        )
    )


class TextProcessingPipeline:
    """Processes locally downloaded publication files in parallel and applies Qualis/SJR rankings."""

    def __init__(
        self,
        db_path: Path,
        *,
        qualis_csv: Path | None = None,
        sjr_csv: Path | None = None,
        limit: int = 0,
        reprocess: bool = False,
        workers: int = 4,
    ) -> None:
        self.repo = TextProcessingRepository(db_path)
        self.qualis_csv = qualis_csv
        self.sjr_csv = sjr_csv
        self.limit = limit
        self.reprocess = reprocess
        self.workers = max(1, int(workers))

    def _extract_parallel(
        self,
        targets: list[tuple[int, int, str, str | None]],
    ) -> list[tuple[int, ExtractedDocumentMetadata] | None]:
        worker_count = min(self.workers, len(targets))
        if worker_count <= 1:
            return [_process_target_tuple(item) for item in targets]
        try:
            with ProcessPoolExecutor(max_workers=worker_count) as pool:
                return list(pool.map(_process_target_tuple, targets))
        except (PermissionError, OSError, NotImplementedError):
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                return list(pool.map(_process_target_tuple, targets))

    def run(self) -> dict[str, Any]:
        targets = self.repo.select_downloaded_target_tuples(limit=self.limit, reprocess=self.reprocess)
        extracted_batch: list[tuple[int, ExtractedDocumentMetadata]] = []
        missing_files = 0
        try:
            if targets:
                for item in self._extract_parallel(targets):
                    if item is None:
                        missing_files += 1
                    else:
                        extracted_batch.append(item)

            lookup = (
                JournalRankingLookup.from_files(qualis_csv=self.qualis_csv, sjr_csv=self.sjr_csv)
                if (self.qualis_csv or self.sjr_csv)
                else None
            )
            with sqlite_unit_of_work(self.repo.db_path) as conn:
                batch_stats = self.repo.save_extracted_metadata_batch(extracted_batch, conn=conn)
                rankings_updated = (
                    self.repo.apply_journal_rankings(lookup, conn=conn)
                    if lookup is not None
                    else 0
                )
        finally:
            checkpoint_wal(self.repo.db_path)

        summary = {
            "selected_targets": len(targets),
            "processed_files": batch_stats["processed"],
            "missing_files": missing_files,
            "abstracts_filled": batch_stats["abstracts_filled"],
            "keywords_filled": batch_stats["keywords_filled"],
            "jel_filled": batch_stats["jel_filled"],
            "rankings_updated": rankings_updated,
        }
        logger.info("[Stage 3] Text processing summary: %s", summary)
        return summary
