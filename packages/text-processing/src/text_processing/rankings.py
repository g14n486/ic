"""Local Qualis CAPES and Scimago SJR journal ranking lookup by normalized ISSN."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from academic_core.text import clean_text, normalize_issn


@dataclass(slots=True)
class JournalRanking:
    """Combined Qualis CAPES and Scimago SJR metrics for a single ISSN."""

    qualis_stratum: str | None = None
    sjr_quartile: str | None = None
    sjr_score: float | None = None


def _open_csv_rows(path: Path) -> list[dict[str, str]]:
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            with path.open("r", encoding=encoding, newline="") as fh:
                sample = fh.readline()
                if not sample:
                    return []
                delim = ";" if sample.count(";") >= sample.count(",") else ","
                fh.seek(0)
                return [
                    {str(k).strip().lower(): clean_text(v) for k, v in row.items() if k is not None}
                    for row in csv.DictReader(fh, delimiter=delim)
                ]
        except UnicodeDecodeError:
            continue
    return []


def _parse_float_pt_or_en(raw: str | None) -> float | None:
    cleaned = clean_text(raw).replace(",", ".")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _split_issns(raw: str | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for token in re.split(r"[,;/\s]+", raw):
        if norm := normalize_issn(token):
            out.append(norm)
    return list(dict.fromkeys(out))


class JournalRankingLookup:
    """Indexes Qualis CAPES and Scimago SJR tables keyed by normalized `XXXX-XXXX` ISSN."""

    def __init__(self, entries: dict[str, JournalRanking] | None = None) -> None:
        self._entries: dict[str, JournalRanking] = entries or {}

    @classmethod
    def from_files(
        cls,
        *,
        qualis_csv: Path | None = None,
        sjr_csv: Path | None = None,
    ) -> JournalRankingLookup:
        entries: dict[str, JournalRanking] = {}

        if qualis_csv and qualis_csv.exists():
            for row in _open_csv_rows(qualis_csv):
                stratum = clean_text(row.get("estrato") or row.get("qualis") or row.get("stratum"))
                if not stratum:
                    continue
                for issn in _split_issns(row.get("issn")):
                    item = entries.setdefault(issn, JournalRanking())
                    if not item.qualis_stratum:
                        item.qualis_stratum = stratum.upper()

        if sjr_csv and sjr_csv.exists():
            for row in _open_csv_rows(sjr_csv):
                quartile = clean_text(row.get("sjr best quartile") or row.get("quartile") or row.get("sjr_quartile"))
                score = _parse_float_pt_or_en(row.get("sjr") or row.get("sjr_score"))
                if not quartile and score is None:
                    continue
                for issn in _split_issns(row.get("issn")):
                    item = entries.setdefault(issn, JournalRanking())
                    if quartile and not item.sjr_quartile:
                        item.sjr_quartile = quartile.upper()
                    if score is not None and item.sjr_score is None:
                        item.sjr_score = score

        return cls(entries)

    def get(self, issn: str | None) -> JournalRanking | None:
        norm = normalize_issn(issn)
        return self._entries.get(norm) if norm else None

    def __len__(self) -> int:
        return len(self._entries)
