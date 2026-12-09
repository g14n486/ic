"""Guards documented counts in README against the code they describe."""

import re
from pathlib import Path

from academic_core import sql_schema
from publication_collector.sources.registry import discover_sources

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _documented_count(pattern: str) -> int:
    match = re.search(pattern, README)
    assert match, f"README no longer mentions {pattern!r}"
    return int(match.group(1))


def test_readme_table_count_matches_schema():
    schema_sql = Path(sql_schema.__file__).read_text(encoding="utf-8")
    assert _documented_count(r"(\d+)-table") == schema_sql.count("CREATE TABLE")


def test_readme_source_count_matches_registry():
    assert _documented_count(r"(\d+)-source") == len(discover_sources())
