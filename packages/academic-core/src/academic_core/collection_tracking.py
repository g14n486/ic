"""Auditable tracking for collection runs, `not_collected` persistence, and end-of-run warnings."""

from __future__ import annotations

import logging
import sqlite3
import sys
import threading
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .db import sqlite_unit_of_work, utc_now_iso
from .domain_mappings import normalize_not_collected_reason

logger = logging.getLogger(__name__)


def _infer_subject_type(task_type_code: str, entity_id: int | None) -> str | None:
    if entity_id is None:
        return None
    if task_type_code == "work_fulltext":
        return "work"
    return "person"


@dataclass(frozen=True, slots=True)
class TaskOutcome:
    """Immutable collection task outcome ready for batch SQLite persistence."""

    source_system_code: str
    task_type_code: str
    status: str
    entity_id: int | None = None
    target_key: str | None = None
    reason_code: str | None = None
    detail: str | None = None
    label: str | None = None


class CollectionRunTracker:
    """Persists `collection_tasks`, enabling fast resume and consolidated warning summaries."""

    def __init__(self, db_path: Path, pipeline_stage: str, *, cli_arguments: str | None = None) -> None:
        self.db_path = db_path
        self.pipeline_stage = pipeline_stage
        self.cli_arguments = cli_arguments
        self.run_id: int | None = None
        self._lock = threading.Lock()
        self._not_collected_counts: dict[tuple[str, str, str], int] = defaultdict(int)
        self._not_collected_samples: dict[tuple[str, str, str], list[str]] = defaultdict(list)

    def start(self, *, conn: sqlite3.Connection | None = None) -> int:
        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            row = active_conn.execute("SELECT COALESCE(MAX(run_id), 0) + 1 FROM collection_tasks").fetchone()
            with self._lock:
                self.run_id = int(row[0] or 1)
                return self.run_id

    def finish(self, run_status: str = "completed", *, conn: sqlite3.Connection | None = None) -> None:
        _ = (run_status, conn)

    def _ensure_run_id(self, *, conn: sqlite3.Connection | None = None) -> int:
        with self._lock:
            if self.run_id is not None:
                return self.run_id
        return self.start(conn=conn)

    def _record_warning_sample(
        self,
        *,
        source_system_code: str,
        task_type_code: str,
        reason_code: str,
        sample: str,
    ) -> None:
        key = (source_system_code, task_type_code, reason_code)
        with self._lock:
            self._not_collected_counts[key] += 1
            samples = self._not_collected_samples[key]
            if sample and len(samples) < 5 and sample not in samples:
                samples.append(sample)

    def record_tasks_batch(
        self,
        tasks: Sequence[TaskOutcome],
        *,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """Persist multiple `TaskOutcome` rows in a single `executemany` transaction."""
        if not tasks:
            return 0
        now = utc_now_iso()
        rows: list[tuple[Any, ...]] = []
        warning_samples: list[tuple[str, str, str, str]] = []

        with sqlite_unit_of_work(conn if conn is not None else self.db_path) as active_conn:
            run_id = self._ensure_run_id(conn=active_conn)
            for item in tasks:
                if (item.entity_id is None) == (item.target_key is None):
                    continue
                eff_reason: str | None = None
                if item.status == "not_collected":
                    eff_reason = normalize_not_collected_reason(
                        item.reason_code, fallback="endpoint_unavailable"
                    )
                    sample = (
                        item.label
                        or item.target_key
                        or (f"entity:{item.entity_id}" if item.entity_id is not None else "")
                    )
                    warning_samples.append(
                        (item.source_system_code, item.task_type_code, eff_reason, sample)
                    )
                rows.append(
                    (
                        run_id,
                        self.pipeline_stage,
                        item.source_system_code,
                        item.task_type_code,
                        _infer_subject_type(item.task_type_code, item.entity_id),
                        item.entity_id,
                        item.target_key,
                        item.status,
                        eff_reason,
                        item.detail,
                        now,
                    )
                )
            if rows:
                active_conn.executemany(
                    """
                    INSERT OR REPLACE INTO collection_tasks (
                        run_id, pipeline_stage, source_system, task_type,
                        subject_type, subject_id, target_key, status, reason_code, detail, attempted_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

        for src, ttype, reason, sample in warning_samples:
            self._record_warning_sample(
                source_system_code=src,
                task_type_code=ttype,
                reason_code=reason,
                sample=sample,
            )
        return len(rows)

    def record_task(
        self,
        *,
        source_system_code: str,
        task_type_code: str,
        status: str,
        entity_id: int | None = None,
        target_key: str | None = None,
        reason_code: str | None = None,
        detail: str | None = None,
        label: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self.record_tasks_batch(
            [
                TaskOutcome(
                    source_system_code=source_system_code,
                    task_type_code=task_type_code,
                    status=status,
                    entity_id=entity_id,
                    target_key=target_key,
                    reason_code=reason_code,
                    detail=detail,
                    label=label,
                )
            ],
            conn=conn,
        )

    def mark_remaining_not_collected(
        self,
        *,
        source_system_code: str,
        task_type_code: str,
        targets: Sequence[tuple[int | None, str | None, str]],
        reason_code: str,
        detail: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """Batch-mark remaining unprocessed targets as `not_collected` and move on immediately."""
        if not targets:
            return 0
        outcomes = [
            TaskOutcome(
                source_system_code=source_system_code,
                task_type_code=task_type_code,
                status="not_collected",
                entity_id=entity_id,
                target_key=target_key,
                reason_code=reason_code,
                detail=detail,
                label=label,
            )
            for entity_id, target_key, label in targets
            if (entity_id is None) != (target_key is None)
        ]
        return self.record_tasks_batch(outcomes, conn=conn)

    def already_collected_entities(
        self,
        *,
        source_system_code: str,
        task_type_code: str,
        ttl_hours: int = 168,
    ) -> set[int]:
        """Return `subject_id`s whose latest status is `collected` or `no_data` within `ttl_hours`."""
        cutoff = (datetime.now(UTC) - timedelta(hours=ttl_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with sqlite_unit_of_work(self.db_path) as conn:
            rows = conn.execute(
                """
                WITH ranked AS (
                    SELECT subject_id, status, attempted_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY subject_id
                               ORDER BY attempted_at DESC, task_id DESC
                           ) AS rn
                    FROM collection_tasks
                    WHERE source_system = ?
                      AND task_type = ?
                      AND subject_id IS NOT NULL
                )
                SELECT subject_id
                FROM ranked
                WHERE rn = 1
                  AND status IN ('collected', 'no_data')
                  AND attempted_at >= ?
                """,
                (source_system_code, task_type_code, cutoff),
            ).fetchall()
        return {int(r[0]) for r in rows}

    def already_collected_keys(
        self,
        *,
        source_system_code: str,
        task_type_code: str,
        ttl_hours: int = 168,
    ) -> set[str]:
        """Return `target_key`s whose latest status is `collected` or `no_data` within `ttl_hours`."""
        cutoff = (datetime.now(UTC) - timedelta(hours=ttl_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with sqlite_unit_of_work(self.db_path) as conn:
            rows = conn.execute(
                """
                WITH ranked AS (
                    SELECT target_key, status, attempted_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY target_key
                               ORDER BY attempted_at DESC, task_id DESC
                           ) AS rn
                    FROM collection_tasks
                    WHERE source_system = ?
                      AND task_type = ?
                      AND target_key IS NOT NULL
                )
                SELECT target_key
                FROM ranked
                WHERE rn = 1
                  AND status IN ('collected', 'no_data')
                  AND attempted_at >= ?
                """,
                (source_system_code, task_type_code, cutoff),
            ).fetchall()
        return {str(r[0]) for r in rows}

    def build_end_of_run_warnings(self) -> dict[str, Any]:
        """Aggregate all `not_collected` outcomes from this run into an auditable summary."""
        by_source: list[dict[str, Any]] = []
        messages: list[str] = []
        total = 0
        with self._lock:
            items = sorted(self._not_collected_counts.items())
            samples_map = {k: list(v) for k, v in self._not_collected_samples.items()}

        for (src, ttype, reason), cnt in items:
            total += cnt
            samples = samples_map.get((src, ttype, reason), [])
            by_source.append(
                {
                    "source": src,
                    "task_type": ttype,
                    "reason_code": reason,
                    "count": cnt,
                    "examples": samples,
                }
            )
            ex_txt = f" (ex.: {', '.join(samples[:3])})" if samples else ""
            messages.append(
                f"{src} [{ttype}]: {cnt} itens marcados como 'not_collected' ({reason}){ex_txt}"
            )
        return {
            "total_not_collected": total,
            "by_source": by_source,
            "messages": messages,
        }

    def emit_warnings(self, *, to_stderr: bool = True) -> dict[str, Any]:
        """Log and optionally print consolidated end-of-run `[WARNING]` lines."""
        summary = self.build_end_of_run_warnings()
        if summary["total_not_collected"] > 0:
            header = f"[WARNING] {summary['total_not_collected']} itens ficaram como 'not_collected' nesta execução:"
            logger.warning(header)
            if to_stderr:
                print(header, file=sys.stderr)
            for msg in summary["messages"]:
                logger.warning("  - %s", msg)
                if to_stderr:
                    print(f"  - {msg}", file=sys.stderr)
        return summary
