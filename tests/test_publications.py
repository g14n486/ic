"""Tests for publication_collector: models, validation, storage, sources, repository, and downloader."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from academic_core.db import ensure_schema, open_sqlite
from publication_collector.config import (
    PubHttpSettings,
    PublicationFilters,
    load_publications_config,
)
from publication_collector.downloader import ArticleDownloader
from publication_collector.models import (
    AttemptLog,
    DownloadResult,
    PublicationMetadata,
    PublicationTarget,
    classify_download_method,
)
from publication_collector.repository import PublicationRepository
from publication_collector.sources import SourceRegistry, derive_publisher_candidates
from publication_collector.sources.capes import (
    CapesCatalogCache,
    CapesCatalogSource,
    _build_year_index,
)
from publication_collector.storage import (
    make_doi_filename_stem,
    normalize_category_folder,
    save_raw_publication,
)
from publication_collector.validation import (
    detect_format,
    extract_meta_refresh_url,
    extract_pdf_links,
    has_captcha_challenge,
    sanitize_url,
    validate_article_html,
    validate_xml_or_txt,
)


class TestModelsAndMetadata(unittest.TestCase):
    def test_metadata_merge_preserves_higher_priority_and_tracks_provenance(self) -> None:
        primary = PublicationMetadata(
            abstract="OpenAlex abstract text.",
            abstract_source="openalex",
            biblio={"volume": "10"},
            biblio_sources=["openalex"],
            sources_hit=["openalex"],
        )
        secondary = PublicationMetadata(
            abstract="Crossref abstract text.",
            abstract_source="crossref",
            language="en",
            language_source="crossref",
            is_oa=True,
            is_oa_source="unpaywall",
            biblio={"volume": "99", "issue": "2"},
            biblio_sources=["crossref"],
            sources_hit=["crossref"],
        )
        primary.merge_from(secondary)
        self.assertEqual(primary.abstract, "OpenAlex abstract text.")
        self.assertEqual(primary.abstract_source, "openalex")
        self.assertEqual(primary.language, "en")
        self.assertEqual(primary.language_source, "crossref")
        self.assertEqual(primary.biblio, {"volume": "10", "issue": "2"})
        self.assertEqual(primary.biblio_sources, ["openalex", "crossref"])
        self.assertEqual(primary.sources_hit, ["openalex", "crossref"])

    def test_classify_download_method(self) -> None:
        self.assertEqual(classify_download_method([], False), "metadata_only")
        self.assertEqual(classify_download_method([AttemptLog("u", "api_pdf", "success")], True), "api")
        self.assertEqual(classify_download_method([AttemptLog("u", "curl_cffi_api_pdf", "success")], True), "api_curl_cffi")
        self.assertEqual(classify_download_method([AttemptLog("u", "playwright_pdf", "success")], True), "playwright")
        self.assertEqual(classify_download_method([AttemptLog("u", "content_negotiation", "success")], True), "doi_negotiation")


class TestValidationAndStorage(unittest.TestCase):
    def test_format_detection_and_url_sanitization(self) -> None:
        self.assertEqual(detect_format("application/pdf", "https://x/a", b"%PDF-1.7 body"), "pdf")
        self.assertEqual(detect_format("text/html", "https://x/a", b"<!DOCTYPE html><html></html>"), "html")
        self.assertEqual(sanitize_url("http://https://example.org/a.pdf", "https://base.org"), "https://example.org/a.pdf")
        self.assertIsNone(sanitize_url("javascript:void(0)", "https://base.org"))

    def test_html_extractors_and_anti_stub_validation(self) -> None:
        refresh_html = b'<html><head><meta http-equiv="Refresh" content="0; url=/real/article"></head></html>'
        self.assertEqual(extract_meta_refresh_url(refresh_html, "https://pub.org/r"), "https://pub.org/real/article")
        self.assertFalse(validate_article_html(refresh_html, "https://pub.org/r")[0])

        page_html = (
            b'<html><head><meta name="citation_pdf_url" content="/paper.pdf"></head>'
            b'<body><a href="/privacy.pdf">Privacy</a><a href="/article/download/1/2">Baixar PDF</a></body></html>'
        )
        links = extract_pdf_links(page_html, "https://journal.org/issue")
        self.assertIn("https://journal.org/paper.pdf", links)
        self.assertIn("https://journal.org/article/download/1/2", links)
        self.assertFalse(any("privacy" in u for u in links))

        long_body = ("economics empirical findings regression model " * 80).encode("utf-8")
        full_html = b"<html><body><article>" + long_body + b"</article></body></html>"
        self.assertTrue(validate_article_html(full_html, "https://journal.org/a")[0])

        paywall_html = (b"<html><body><article>Purchase PDF to read. " + b"word " * 260 + b"</article></body></html>")
        self.assertFalse(validate_article_html(paywall_html, "https://journal.org/a")[0])
        self.assertTrue(validate_xml_or_txt(b"<article>" + long_body + b"</article>", "xml")[0])
        self.assertIsNotNone(has_captcha_challenge("Please verify you are human via cf-turnstile", "Just a moment"))

    def test_storage_naming_and_saving(self) -> None:
        self.assertEqual(make_doi_filename_stem("https://doi.org/10.1590/0103-6351/9027"), "10.1590_0103-6351_9027")
        self.assertEqual(normalize_category_folder("journal-article"), "article")
        self.assertEqual(normalize_category_folder("working-paper"), "working_paper")
        with tempfile.TemporaryDirectory() as tmp:
            path = save_raw_publication(
                publication_id=7,
                doi="10.1016/j.strueco.2026.09.006",
                openalex_id="W7",
                year_folder="2026",
                publication_category="journal-article",
                detected_format="pdf",
                raw_bytes=b"%PDF-1.7 sample",
                raw_cache_dir=Path(tmp),
            )
            self.assertIsNotNone(path)
            self.assertEqual(path.relative_to(tmp), Path("2026/article/10.1016_j.strueco.2026.09.006.pdf"))


class TestSourcesAndRepository(unittest.TestCase):
    def test_registry_discovers_all_sources_in_credibility_order_and_publisher_heuristics(self) -> None:
        cfg = load_publications_config(Path(__file__).resolve().parent.parent / "config.toml", ensure_dirs=False)
        registry = SourceRegistry(MagicMock(), cfg.http, sources_cfg=cfg.sources)
        described = registry.describe_sources()
        names_in_order = [row["name"] for row in described]
        self.assertEqual(
            names_in_order,
            ["openalex", "unpaywall", "crossref", "usp_bdpi", "capes", "semantic_scholar", "openaire", "core", "web_scraper"],
        )
        for removed in ("europepmc", "arxiv", "openalex_title"):
            self.assertNotIn(removed, names_in_order)

        pdfs, landings = derive_publisher_candidates("10.48550/arXiv.2401.12345", ["https://ojs.example/article/view/42"])
        self.assertIn("https://arxiv.org/pdf/2401.12345.pdf", pdfs)
        self.assertIn("https://ojs.example/article/download/42", pdfs)
        self.assertIn("https://arxiv.org/abs/2401.12345", landings)

    def test_usp_bdpi_rejects_unrelated_bitstream_on_title_only_query(self) -> None:
        from publication_collector.sources.base import SourceContext
        from publication_collector.sources.usp_bdpi import UspBdpiSource

        html_body = (
            b'<html><body>'
            b'<div class="record"><a href="/item/123">Completely Different Title About Chemistry</a>'
            b'<a href="/bitstream/123/1/paper.pdf">PDF</a></div>'
            b'</body></html>'
        )
        fake_resp = MagicMock(status_code=200, content=html_body)
        session = MagicMock()
        session.get.return_value = fake_resp
        ctx = SourceContext(
            target=PublicationTarget(publication_id=1, title="Monetary Policy and Inflation in Brazil"),
            session=session,
            http_cfg=PubHttpSettings(user_agent="test"),
        )
        res = UspBdpiSource().fetch(ctx)
        self.assertEqual(res.pdf_urls, [])
        self.assertEqual(res.landing_urls, [])

    def test_capes_year_index_matches_title_and_author(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "capes_2022.csv"
            csv_path.write_text(
                "TituloTese;Autor;ResumoTese;Idioma;URLTextoCompleto;SiglaIes\n"
                "Desigualdade regional e crescimento economico no Brasil;Carlos Silva;"
                "Resumo detalhado sobre desigualdade regional e crescimento economico.;Português;"
                "https://teses.usp.br/tese.pdf;USP\n",
                encoding="utf-8",
            )
            idx = _build_year_index(csv_path)
            match = idx.search("Desigualdade regional e crescimento econômico no Brasil", authors="Carlos Silva")
            self.assertIsNotNone(match)
            self.assertEqual(match.ies, "USP")
            self.assertIsInstance(CapesCatalogSource(cache=CapesCatalogCache()), CapesCatalogSource)

    def test_repository_selects_and_updates_non_destructively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fea.sqlite"
            ensure_schema(db_path)
            with open_sqlite(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO faculty (
                        normalized_name, full_name, departamento, display_name_alternatives, consistency_score, updated_at
                    ) VALUES (
                        'danilo camargo igliori',
                        'Danilo Camargo Igliori',
                        'Economia',
                        'Danilo Igliori; D. C. Igliori',
                        0.95,
                        '2026-01-01T00:00:00Z'
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO publications (
                        dedup_key, faculty_id, title, doi, publication_date, work_type,
                        abstract, abstract_source, updated_at
                    ) VALUES (
                        'k1', 1, 'Macro Paper', 'https://doi.org/10.1000/abc', '2025-02-01',
                        'article', 'Existing abstract text here.', 'openalex', '2026-01-01T00:00:00Z'
                    )
                    """
                )

            repo = PublicationRepository(db_path, cache_dir=Path(tmp) / "cache")
            targets = repo.select_targets(
                PublicationFilters(doi_filter="https://doi.org/10.1000/abc", min_year=2024)
            )
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0].title, "Macro Paper")
            self.assertEqual(
                len(repo.select_targets(PublicationFilters(faculty_name_contains="Danilo Igliori"))),
                1,
            )
            self.assertEqual(
                len(repo.select_targets(PublicationFilters(faculty_name_contains="Danílo Camargo"))),
                1,
            )

            res = DownloadResult(
                success=True,
                attempts=[AttemptLog("https://ex.org/a.pdf", "api_pdf", "success", http_status=200, detected_format="pdf", bytes_received=5000)],
                final_url="https://ex.org/a.pdf",
                status_code=200,
                content_type="application/pdf",
                detected_format="pdf",
                raw_bytes=b"%PDF-1.7" + b"0" * 5000,
                sha256="deadbeef",
                download_source="unpaywall",
                download_method="api",
                meta=PublicationMetadata(
                    abstract="Should not overwrite existing abstract.",
                    abstract_source="crossref",
                    language="en",
                    language_source="crossref",
                    biblio={"volume": "10", "issue": "2", "first_page": "101", "last_page": "125"},
                    sources_hit=["unpaywall", "crossref"],
                ),
            )
            repo.save_outcome(targets[0], res, raw_path=Path(tmp) / "a.pdf", mark_final=True)

            with open_sqlite(db_path) as conn:
                row = conn.execute(
                    """
                    SELECT abstract, abstract_source, download_status, download_source,
                           download_method, consistency_score, quality_flags,
                           volume, issue, first_page, last_page,
                           metadata_sources, fea_authors, fea_authors_normalized
                    FROM publications WHERE id = 1
                    """
                ).fetchone()

            self.assertEqual(row["abstract"], "Existing abstract text here.")
            self.assertEqual(row["abstract_source"], "openalex")
            self.assertEqual(row["download_status"], "downloaded")
            self.assertEqual(row["download_source"], "unpaywall")
            self.assertEqual(row["download_method"], "api")
            self.assertGreaterEqual(row["consistency_score"], 0.9)
            self.assertIsNone(row["quality_flags"])
            self.assertEqual((row["volume"], row["issue"], row["first_page"], row["last_page"]), ("10", "2", "101", "125"))
            self.assertIn("sources_hit=unpaywall,crossref", row["metadata_sources"])
            cached_meta = json.loads((Path(tmp) / "cache" / "metadata" / "1.json").read_text(encoding="utf-8"))
            self.assertEqual(cached_meta["biblio"]["volume"], "10")
            self.assertEqual(row["fea_authors"], "Danilo Camargo Igliori")
            self.assertEqual(row["fea_authors_normalized"], "danilo camargo igliori")
            self.assertNotIn("attempts_by_outcome", repo.summary_stats())

            # Verify fallback scraper + missing DOI triggers moderate score and quality flags
            with open_sqlite(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO publications (dedup_key, faculty_id, title, updated_at)
                    VALUES ('k2', 1, 'Working Paper Without DOI', '2026-01-01T00:00:00Z')
                    """
                )
            no_doi_target = PublicationTarget(publication_id=2, title="Working Paper Without DOI")
            fallback_res = DownloadResult(
                success=True,
                attempts=[AttemptLog("https://site.org/p.pdf", "scraper_landing", "success")],
                final_url="https://site.org/p.pdf",
                status_code=200,
                content_type="application/pdf",
                detected_format="pdf",
                raw_bytes=b"%PDF-1.7" + b"0" * 5000,
                sha256="cafe",
                download_source="web_scraper",
                download_method="web_scraper",
            )
            repo.save_outcome(no_doi_target, fallback_res, raw_path=Path(tmp) / "p.pdf", mark_final=True)
            with open_sqlite(db_path) as conn:
                flagged = conn.execute("SELECT consistency_score, quality_flags FROM publications WHERE id = 2").fetchone()
            self.assertGreater(flagged["consistency_score"], 0.0)
            self.assertLess(flagged["consistency_score"], 0.7)
            self.assertIn("no_doi", flagged["quality_flags"])
            self.assertIn("fallback_scraper", flagged["quality_flags"])

            # Verify discretionary filters (corpus_roles, degree_levels, student_department, mentor, min_consistency_score)
            with open_sqlite(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO faculty (normalized_name, full_name, departamento, updated_at)
                    VALUES ('ana costa', 'Ana Costa', 'Economia', '2026-01-01T00:00:00Z'),
                           ('bruno lima', 'Bruno Lima', 'Administração', '2026-01-01T00:00:00Z')
                    """
                )
                conn.execute(
                    """
                    INSERT INTO publications (
                        dedup_key, title, is_faculty_work, consistency_score, updated_at
                    ) VALUES
                        ('k3', 'Economia Thesis', 0, 0.85, '2026-01-01T00:00:00Z'),
                        ('k4', 'Admin Paper', 0, 0.25, '2026-01-01T00:00:00Z')
                    """
                )
                conn.execute(
                    """
                    INSERT INTO mentorship_links (
                        publication_id, mentor_faculty_id, mentor_name, student_name,
                        student_normalized_name, student_department, degree_level,
                        relation_type, updated_at
                    ) VALUES
                        (3, 2, 'Ana Costa', 'Aluno A', 'aluno a', 'Economia', 'mestrado', 'student_thesis', '2026-01-01T00:00:00Z'),
                        (4, 3, 'Bruno Lima', 'Aluno B', 'aluno b', 'Administração', 'doutorado', 'student_paper', '2026-01-01T00:00:00Z')
                    """
                )
            self.assertEqual(len(repo.select_targets(PublicationFilters(corpus_roles=["fea_student_thesis"]))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(degree_levels=["mestrado"]))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(student_department_contains="Administra"))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(mentor_name_contains="Ana Costa"))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(min_consistency_score=0.8))), 1)

    def test_downloader_succeeds_on_direct_pdf_without_fallback(self) -> None:
        http_cfg = PubHttpSettings(
            user_agent="test",
            timeout_seconds=5,
            max_retries=1,
            retry_backoff_seconds=0.0,
            request_delay_seconds=0.0,
            use_curl_cffi_fallback=False,
            use_extended_sources=False,
        )
        downloader = ArticleDownloader(http_cfg)
        fake_pdf = b"%PDF-1.7 " + b"x" * 5000

        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.status_code = 200
        fake_resp.url = "https://repo.org/paper.pdf"
        fake_resp.headers = {"Content-Type": "application/pdf"}
        fake_resp.iter_content.return_value = [fake_pdf]
        downloader.session.get = MagicMock(return_value=fake_resp)

        target = PublicationTarget(publication_id=1, title="Test Paper", doi="10.1000/xyz")
        result = downloader.download(
            target,
            pdf_candidates=["https://repo.org/paper.pdf"],
            landing_candidates=[],
            url_sources={"https://repo.org/paper.pdf": "openalex"},
            run_apis=True,
            run_fallback=False,
        )
        downloader.close()

        self.assertTrue(result.success)
        self.assertEqual(result.detected_format, "pdf")
        self.assertEqual(result.download_source, "openalex")
        self.assertEqual(result.download_method, "api")


if __name__ == "__main__":
    unittest.main()
