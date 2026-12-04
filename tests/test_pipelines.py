"""Integration-level tests for layered fallback download, pipelines, and CLIs."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from academic_core.db import ensure_schema, open_sqlite
from faculty_collector.cli import main as faculty_cli
from publication_collector.cli import main as pubs_cli
from publication_collector.config import PubHttpSettings, load_publications_config
from publication_collector.downloader import ArticleDownloader
from publication_collector.models import PublicationTarget
from publication_collector.pipeline import PublicationsPipeline


class TestDownloaderAndPipelineFlows(unittest.TestCase):
    def test_downloader_follows_meta_refresh_and_discovers_embedded_pdf(self) -> None:
        http_cfg = PubHttpSettings(
            user_agent="test", timeout_seconds=5, max_retries=1,
            retry_backoff_seconds=0.0, request_delay_seconds=0.0,
            use_curl_cffi_fallback=False, use_extended_sources=False,
        )
        dl = ArticleDownloader(http_cfg)
        pdf_bytes = b"%PDF-1.7 " + b"A" * 5000

        responses = {
            "https://redirect.org/start": (200, "text/html", b'<html><head><meta http-equiv="refresh" content="0;url=https://journal.org/paper"></head></html>'),
            "https://journal.org/paper": (200, "text/html", b'<html><head><meta name="citation_pdf_url" content="https://journal.org/paper.pdf"></head><body>abstract</body></html>'),
            "https://journal.org/paper.pdf": (200, "application/pdf", pdf_bytes),
        }

        def fake_get(url: str, **_: object) -> MagicMock:
            status, ct, body = responses[url]
            resp = MagicMock()
            resp.__enter__.return_value = resp
            resp.status_code = status
            resp.url = url
            resp.headers = {"Content-Type": ct}
            resp.iter_content.return_value = [body]
            return resp

        dl.session.get = MagicMock(side_effect=fake_get)
        target = PublicationTarget(publication_id=1, title="Test Paper", doi="10.1000/test")
        res = dl.download(target, pdf_candidates=[], landing_candidates=["https://redirect.org/start"], run_apis=False, run_fallback=True)
        dl.close()

        self.assertTrue(res.success)
        self.assertEqual(res.detected_format, "pdf")
        self.assertEqual(res.download_method, "web_scraper")

    def test_publications_pipeline_marks_metadata_only_when_no_sources_succeed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = load_publications_config(Path(__file__).resolve().parent.parent / "config.toml", ensure_dirs=False)
            cfg.paths.database = tmp_path / "db.sqlite"
            cfg.paths.publications_cache_dir = tmp_path / "cache"
            cfg.paths.publications_raw_dir = tmp_path / "raw"
            cfg.filters.resolve_openalex_oa_pdf = False
            cfg.filters.exclude_sources = ["web_scraper"]
            cfg.http.use_extended_sources = False
            cfg.http.use_curl_cffi_fallback = False
            cfg.playwright.enabled = False

            ensure_schema(cfg.paths.database)
            with open_sqlite(cfg.paths.database) as conn:
                conn.execute(
                    "INSERT INTO publications (dedup_key, title, updated_at) VALUES ('k1', 'No URL Paper', '2026-01-01T00:00:00Z')"
                )

            summary = PublicationsPipeline(cfg).run()
            self.assertEqual(summary["processed_in_run"], 1)
            self.assertEqual(summary["metadata_only"], 1)
            self.assertEqual(summary["errors_count"], 0)

    def test_publications_pipeline_handles_429_without_saving_error_as_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = load_publications_config(Path(__file__).resolve().parent.parent / "config.toml", ensure_dirs=False)
            cfg.paths.database = tmp_path / "db.sqlite"
            cfg.paths.publications_cache_dir = tmp_path / "cache"
            cfg.paths.publications_raw_dir = tmp_path / "raw"
            cfg.filters.only_sources = ["unpaywall"]
            cfg.http.use_extended_sources = False
            cfg.http.use_curl_cffi_fallback = False
            cfg.playwright.enabled = False

            ensure_schema(cfg.paths.database)
            with open_sqlite(cfg.paths.database) as conn:
                conn.execute(
                    "INSERT INTO publications (dedup_key, title, doi, updated_at) VALUES ('k1', 'Rate Limited Paper', '10.1000/rl', '2026-01-01T00:00:00Z')"
                )

            pipeline = PublicationsPipeline(cfg)
            resp_429 = MagicMock()
            resp_429.status_code = 429
            with patch("requests.Session.get", return_value=resp_429):
                summary = pipeline.run()
            self.assertEqual(summary["rate_limited_sources"], ["unpaywall"])
            self.assertEqual(summary["metadata_only"], 0)
            with open_sqlite(cfg.paths.database) as conn:
                row = conn.execute("SELECT download_status, error_message, http_status FROM publications WHERE id = 1").fetchone()
            self.assertEqual(row["download_status"], "pending")
            self.assertIsNone(row["error_message"])
            self.assertIsNone(row["http_status"])


class TestCliSmoke(unittest.TestCase):
    def test_publications_cli_list_sources(self) -> None:
        buf = io.StringIO()
        root_cfg = str(Path(__file__).resolve().parent.parent / "config.toml")
        with redirect_stdout(buf):
            code = pubs_cli(["--config", root_cfg, "--list-sources"])
        self.assertEqual(code, 0)
        listed = json.loads(buf.getvalue())
        self.assertEqual(len(listed), 9)

    def test_faculty_cli_missing_config_returns_exit_2(self) -> None:
        code = faculty_cli(["--config", "/nonexistent/config.toml"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
