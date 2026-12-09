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
from faculty_collector.config import load_faculty_config
from faculty_collector.pipeline import FacultyPipeline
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

        with patch.object(dl.session, "get", side_effect=fake_get):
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
                cur = conn.execute(
                    """
                    INSERT INTO works (title, normalized_title, work_type, discovery_source, created_at, updated_at)
                    VALUES ('No URL Paper', 'no url paper', 'journal_article', 'openalex', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                    """
                )
                wid = int(cur.lastrowid or 0)

            summary = PublicationsPipeline(cfg).run()
            self.assertEqual(summary["processed_in_run"], 1)
            self.assertEqual(summary["metadata_only"], 1)
            self.assertEqual(summary["errors_count"], 0)
            with open_sqlite(cfg.paths.database) as conn:
                st = conn.execute("SELECT retrieval_status FROM works WHERE work_id = ?", (wid,)).fetchone()
            self.assertEqual(st["retrieval_status"], "metadata_only")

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
                cur = conn.execute(
                    """
                    INSERT INTO works (title, normalized_title, work_type, doi, discovery_source, created_at, updated_at)
                    VALUES ('Rate Limited Paper', 'rate limited paper', 'journal_article', '10.1000/rl', 'openalex', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                    """
                )
                wid = int(cur.lastrowid or 0)

            pipeline = PublicationsPipeline(cfg)
            resp_429 = MagicMock()
            resp_429.status_code = 429
            resp_429.headers = {}
            with patch("requests.Session.get", return_value=resp_429):
                summary = pipeline.run()
            self.assertEqual(summary["rate_limited_sources"], ["unpaywall"])
            self.assertEqual(summary["metadata_only"], 0)
            self.assertEqual(summary["not_collected_count"], 1)
            self.assertEqual(summary["not_collected"]["total_not_collected"], 1)
            self.assertTrue(summary["warnings"])
            with open_sqlite(cfg.paths.database) as conn:
                st = conn.execute("SELECT retrieval_status FROM works WHERE work_id = ?", (wid,)).fetchone()
                ct = conn.execute(
                    "SELECT status, reason_code FROM collection_tasks WHERE subject_id = ?",
                    (wid,),
                ).fetchone()
            self.assertEqual(st["retrieval_status"], "not_collected")
            self.assertEqual(ct["status"], "not_collected")
            self.assertEqual(ct["reason_code"], "http_429")


class TestCliSmoke(unittest.TestCase):
    def test_publications_cli_list_sources(self) -> None:
        buf = io.StringIO()
        root_cfg = str(Path(__file__).resolve().parent.parent / "config.toml")
        with redirect_stdout(buf):
            code = pubs_cli(["--config", root_cfg, "--list-sources"])
        self.assertEqual(code, 0)
        listed = json.loads(buf.getvalue())
        self.assertEqual(len(listed), 15)

    def test_faculty_pipeline_runs_fast_apis_before_slow_scrapers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = load_faculty_config(Path(__file__).resolve().parent.parent / "config.toml", ensure_dirs=False)
            cfg.paths.database = tmp_path / "db.sqlite"
            cfg.paths.http_cache_db = tmp_path / "http.sqlite"
            cfg.sources["enable_fea_profiles"] = False

            call_order: list[str] = []

            def _recorder(name: str, ret: dict[str, object]) -> MagicMock:
                def _fn(*_args: object, **_kwargs: object) -> dict[str, object]:
                    call_order.append(name)
                    return ret
                return MagicMock(side_effect=_fn)

            pipeline = FacultyPipeline(cfg, use_cache=False)
            with (
                patch("faculty_collector.pipeline.FeaPortalCollector") as fea_cls,
                patch("faculty_collector.pipeline.OrcidCollector") as orcid_cls,
                patch("faculty_collector.pipeline.OpenAlexFacultyCollector") as oa_cls,
                patch("faculty_collector.pipeline.UspBdpiFacultyCollector") as bdpi_cls,
                patch("faculty_collector.pipeline.JupiterWebCollector") as jup_cls,
                patch("faculty_collector.pipeline.JanusCollector") as janus_cls,
                patch("faculty_collector.pipeline.MentorshipCollector") as ment_cls,
            ):
                fea_cls.return_value.collect_faculty_directory = _recorder("fea_directory", {})
                fea_cls.return_value.collect_leadership_history = _recorder("fea_leadership", {})
                orcid_cls.return_value.collect_identities = _recorder("orcid_identities", {})
                orcid_cls.return_value.collect_works = _recorder("orcid_works", {})
                oa_cls.return_value.collect_author_profiles = _recorder("openalex_profiles", {})
                oa_cls.return_value.collect_publications = _recorder("openalex_works", {})
                oa_cls.return_value.collect_student_papers = _recorder("student_papers", {})
                bdpi_cls.return_value.collect = _recorder("usp_bdpi", {})
                jup_cls.return_value.collect = _recorder("jupiterweb", {})
                janus_cls.return_value.collect = _recorder("janus", {})
                ment_cls.return_value.collect = _recorder("mentorships", {})

                pipeline.run()

            self.assertEqual(
                call_order,
                [
                    "fea_directory",
                    "fea_leadership",
                    "orcid_identities",
                    "openalex_profiles",
                    "openalex_works",
                    "orcid_works",
                    "usp_bdpi",
                    "jupiterweb",
                    "janus",
                    "mentorships",
                    "student_papers",
                ],
            )

    def test_faculty_cli_missing_config_returns_exit_2(self) -> None:
        code = faculty_cli(["--config", "/nonexistent/config.toml"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
