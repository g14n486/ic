"""Tests for publication_collector: models, validation, storage, sources, repository, and downloader."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from academic_core.db import ensure_schema, open_sqlite
from academic_core.person_resolution import PersonResolver, add_person_alias
from academic_core.text import extract_publication_year, normalize_ascii, normalize_name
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
    extract_html_metadata,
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
            keywords="Inflation; Monetary Policy",
            publisher="Elsevier",
            fwci=1.7,
            biblio={"volume": "10"},
            biblio_sources=["openalex"],
            sources_hit=["openalex"],
        )
        secondary = PublicationMetadata(
            abstract="Crossref abstract text.",
            abstract_source="crossref",
            keywords="Monetary policy; Brazil",
            publisher="Other Publisher",
            isbn="978-0-12-345678-9",
            issn="0101-4161",
            tldr="Short TLDR summary.",
            reference_count=20,
            jel_codes="E52; E58",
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
        self.assertEqual(primary.keywords, "Inflation; Monetary Policy; Brazil")
        self.assertEqual(primary.publisher, "Elsevier")
        self.assertEqual(primary.isbn, "978-0-12-345678-9")
        self.assertEqual(primary.issn, "0101-4161")
        self.assertEqual(primary.tldr, "Short TLDR summary.")
        self.assertEqual(primary.reference_count, 20)
        self.assertEqual(primary.jel_codes, "E52; E58")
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

    def test_extract_html_metadata_reads_meta_tags_and_jsonld(self) -> None:
        html_bytes = (
            b"<html><head>"
            b'<meta name="citation_abstract" content="This empirical paper studies inflation targeting in Brazil. JEL Classification: E52, C22">'
            b'<meta name="citation_keywords" content="Inflation; Central Bank">'
            b'<meta name="citation_isbn" content="978-85-359-0277-8">'
            b'<meta name="citation_issn" content="0101-4161">'
            b'<meta name="citation_publisher" content="FEA-USP Press">'
            b'<script type="application/ld+json">{"@type":"Book","keywords":["Monetary Theory","Brazil"]}</script>'
            b"</head><body>Purchase PDF to read</body></html>"
        )
        meta = extract_html_metadata(html_bytes)
        self.assertIn("inflation targeting in Brazil", meta["abstract"])
        self.assertEqual(meta["keywords"], "Inflation; Central Bank; Monetary Theory; Brazil")
        self.assertEqual(meta["isbn"], "978-85-359-0277-8")
        self.assertEqual(meta["issn"], "0101-4161")
        self.assertEqual(meta["publisher"], "FEA-USP Press")
        self.assertEqual(meta["jel_codes"], "E52; C22")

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
            assert path is not None
            self.assertEqual(path.relative_to(tmp), Path("2026/article/10.1016_j.strueco.2026.09.006.pdf"))


class TestSourcesAndRepository(unittest.TestCase):
    def test_registry_discovers_all_sources_in_credibility_order_and_publisher_heuristics(self) -> None:
        cfg = load_publications_config(Path(__file__).resolve().parent.parent / "config.toml", ensure_dirs=False)
        registry = SourceRegistry(MagicMock(), cfg.http, sources_cfg=cfg.sources)
        described = registry.describe_sources()
        names_in_order = [row["name"] for row in described]
        self.assertEqual(
            names_in_order,
            [
                "openalex",
                "unpaywall",
                "crossref_title",
                "crossref",
                "scielo",
                "usp_bdpi",
                "capes",
                "repec",
                "semantic_scholar",
                "openaire",
                "core",
                "doab",
                "google_books",
                "open_library",
                "web_scraper",
            ],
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
            assert match is not None
            self.assertEqual(match.ies, "USP")
            self.assertIsInstance(CapesCatalogSource(cache=CapesCatalogCache()), CapesCatalogSource)

    def test_capes_can_handle_skips_non_thesis_categories(self) -> None:
        from publication_collector.sources.base import SourceContext

        capes = CapesCatalogSource(cache=CapesCatalogCache())
        for skipped_cat in (
            "journal-article",
            "book",
            "book-chapter",
            "working-paper",
            "conference-paper",
            "editorial-and-review",
            "news-and-bulletin",
            "white-paper",
            "dataset-and-software",
        ):
            ctx = SourceContext(
                target=PublicationTarget(
                    publication_id=1,
                    title="A Sufficiently Long Academic Title Here",
                    publication_date="2020",
                    publication_category=skipped_cat,
                ),
                session=MagicMock(),
                http_cfg=PubHttpSettings(user_agent="test"),
            )
            self.assertFalse(capes.can_handle(ctx), f"CAPES should skip {skipped_cat}")

        for allowed_cat in ("thesis-dissertation", "repository-paper", "other", None):
            ctx = SourceContext(
                target=PublicationTarget(
                    publication_id=1,
                    title="A Sufficiently Long Academic Title Here",
                    publication_date="2020",
                    publication_category=allowed_cat,
                ),
                session=MagicMock(),
                http_cfg=PubHttpSettings(user_agent="test"),
            )
            self.assertTrue(capes.can_handle(ctx), f"CAPES should handle {allowed_cat}")

    def test_api_and_book_sources_extract_rich_metadata_and_validate_books(self) -> None:
        from publication_collector.sources.apis import (
            CrossrefSource,
            OpenAlexSource,
            SemanticScholarSource,
        )
        from publication_collector.sources.base import SourceContext
        from publication_collector.sources.books import (
            DoabSource,
            GoogleBooksSource,
            OpenLibrarySource,
        )

        # OpenAlexSource rich fields
        oa_resp = MagicMock(status_code=200)
        oa_resp.json.return_value = {
            "id": "https://openalex.org/W42",
            "language": "en",
            "abstract_inverted_index": {"Monetary": [0], "policy": [1], "rules": [2], "in": [3], "emerging": [4], "economies.": [5]},
            "keywords": [{"display_name": "Monetary Policy"}],
            "primary_topic": {"display_name": "Central Banking"},
            "topics": [{"display_name": "Central Banking"}],
            "fwci": 2.1,
            "referenced_works_count": 15,
            "referenced_works": ["https://openalex.org/W10"],
            "grants": [{"funder_display_name": "FAPESP"}],
            "primary_location": {"source": {"issn_l": "0101-4161", "host_organization_name": "USP"}},
            "best_oa_location": {"license": "cc-by", "version": "publishedVersion"},
        }
        oa_session = MagicMock()
        oa_session.get.return_value = oa_resp
        oa_res = OpenAlexSource().fetch(
            SourceContext(
                target=PublicationTarget(publication_id=1, title="Monetary Policy Rules", doi="10.1000/oa"),
                session=oa_session,
                http_cfg=PubHttpSettings(user_agent="test"),
            )
        )
        self.assertEqual(oa_res.meta.keywords, "Monetary Policy")
        self.assertEqual(oa_res.meta.primary_topic, "Central Banking")
        self.assertEqual(oa_res.meta.grants, "FAPESP")
        self.assertEqual(oa_res.meta.license, "cc-by")

        # CrossrefSource rich fields
        cr_resp = MagicMock(status_code=200)
        cr_resp.json.return_value = {
            "message": {
                "abstract": "<jats:p>A long Crossref abstract describing economic cycles in Latin America.</jats:p>",
                "subject": ["Economics", "Finance"],
                "publisher": "Oxford University Press",
                "ISBN": ["9780198800000"],
                "ISSN": ["0033-5533"],
                "funder": [{"name": "CNPq", "award": ["400/2022"]}],
                "references-count": 44,
                "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
            }
        }
        cr_session = MagicMock()
        cr_session.get.return_value = cr_resp
        cr_res = CrossrefSource().fetch(
            SourceContext(
                target=PublicationTarget(publication_id=2, title="Cycles", doi="10.1000/cr"),
                session=cr_session,
                http_cfg=PubHttpSettings(user_agent="test"),
            )
        )
        self.assertEqual(cr_res.meta.keywords, "Economics; Finance")
        self.assertEqual(cr_res.meta.publisher, "Oxford University Press")
        self.assertEqual(cr_res.meta.isbn, "9780198800000")
        self.assertEqual(cr_res.meta.reference_count, 44)
        self.assertEqual(cr_res.meta.grants, "CNPq (400/2022)")

        # SemanticScholarSource rich fields
        s2_resp = MagicMock(status_code=200)
        s2_resp.json.return_value = {
            "title": "Cycles",
            "abstract": "Detailed abstract about fiscal policy and growth in Brazil.",
            "tldr": {"text": "Fiscal multipliers in Brazil."},
            "fieldsOfStudy": ["Economics"],
            "s2FieldsOfStudy": [{"category": "Macroeconomics"}],
            "referenceCount": 31,
        }
        s2_session = MagicMock()
        s2_session.get.return_value = s2_resp
        s2_res = SemanticScholarSource().fetch(
            SourceContext(
                target=PublicationTarget(publication_id=3, title="Cycles", doi="10.1000/s2"),
                session=s2_session,
                http_cfg=PubHttpSettings(user_agent="test"),
            )
        )
        self.assertEqual(s2_res.meta.tldr, "Fiscal multipliers in Brazil.")
        self.assertEqual(s2_res.meta.keywords, "Economics; Macroeconomics")
        self.assertEqual(s2_res.meta.reference_count, 31)

        # Book sources: DOAB, Google Books, Open Library
        book_target = PublicationTarget(
            publication_id=4,
            title="História Econômica do Brasil Contemporâneo",
            authors="Carlos Azzoni",
            publication_category="book",
        )
        non_book_target = PublicationTarget(
            publication_id=5,
            title="Journal Article Title",
            publication_category="journal-article",
        )

        # DOAB matches OA book and rejects non-book
        doab_source = DoabSource()
        self.assertFalse(doab_source.can_handle(SourceContext(target=non_book_target, session=MagicMock(), http_cfg=PubHttpSettings(user_agent="test"))))
        doab_resp = MagicMock(status_code=200)
        doab_resp.json.return_value = [
            {
                "name": "História Econômica do Brasil Contemporâneo",
                "metadata": [
                    {"key": "dc.contributor.author", "value": "Carlos Azzoni"},
                    {"key": "dc.description.abstract", "value": "Análise histórica abrangente do desenvolvimento econômico brasileiro."},
                    {"key": "dc.subject", "value": "História Econômica; Brasil"},
                    {"key": "dc.identifier.isbn", "value": "978-85-314-0000-1"},
                    {"key": "dc.publisher", "value": "Edusp"},
                ],
                "bitstreams": [{"retrieveLink": "/bitstream/handle/20.500.12854/1/book.pdf", "mimeType": "application/pdf"}],
            }
        ]
        doab_sess = MagicMock()
        doab_sess.get.return_value = doab_resp
        doab_res = doab_source.fetch(SourceContext(target=book_target, session=doab_sess, http_cfg=PubHttpSettings(user_agent="test")))
        self.assertIn("https://directory.doabooks.org/bitstream/handle/20.500.12854/1/book.pdf", doab_res.pdf_urls)
        self.assertIn("desenvolvimento econômico brasileiro", doab_res.meta.abstract or "")
        self.assertEqual(doab_res.meta.isbn, "978-85-314-0000-1")
        self.assertEqual(doab_res.meta.publisher, "Edusp")

        # Google Books rejects unrelated title and accepts matching title + author
        gb_resp = MagicMock(status_code=200)
        gb_resp.json.return_value = {
            "items": [
                {
                    "volumeInfo": {
                        "title": "Completely Unrelated Cooking Book",
                        "authors": ["Someone Else"],
                        "description": "Cooking recipes that should never match.",
                    }
                },
                {
                    "volumeInfo": {
                        "title": "História Econômica do Brasil Contemporâneo",
                        "authors": ["Carlos Roberto Azzoni"],
                        "description": "Obra de referência sobre economia regional e desenvolvimento do Brasil.",
                        "categories": ["Business & Economics"],
                        "publisher": "Atlas",
                        "language": "pt",
                        "pageCount": 320,
                        "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9788522400001"}],
                    }
                },
            ]
        }
        gb_sess = MagicMock()
        gb_sess.get.return_value = gb_resp
        gb_res = GoogleBooksSource().fetch(SourceContext(target=book_target, session=gb_sess, http_cfg=PubHttpSettings(user_agent="test")))
        self.assertIn("economia regional", gb_res.meta.abstract or "")
        self.assertEqual(gb_res.meta.keywords, "Business & Economics")
        self.assertEqual(gb_res.meta.isbn, "9788522400001")
        self.assertEqual(gb_res.meta.publisher, "Atlas")
        self.assertEqual(gb_res.meta.biblio["page_count"], 320)

        # Open Library extracts description, subjects, and table of contents
        ol_search_resp = MagicMock(status_code=200)
        ol_search_resp.json.return_value = {
            "docs": [
                {
                    "key": "/works/OL123W",
                    "title": "História Econômica do Brasil Contemporâneo",
                    "author_name": ["Carlos Azzoni"],
                    "isbn": ["9788522400001"],
                    "publisher": ["Atlas"],
                    "subject": ["Economic history", "Brazil"],
                }
            ]
        }
        ol_work_resp = MagicMock(status_code=200)
        ol_work_resp.json.return_value = {
            "description": {"value": "Livro clássico sobre economia brasileira contemporânea."},
            "table_of_contents": [{"title": "Capítulo 1: Industrialização"}],
        }
        ol_sess = MagicMock()
        ol_sess.get.side_effect = [ol_search_resp, ol_work_resp]
        ol_res = OpenLibrarySource().fetch(SourceContext(target=book_target, session=ol_sess, http_cfg=PubHttpSettings(user_agent="test")))
        self.assertIn("economia brasileira contemporânea", ol_res.meta.abstract or "")
        self.assertEqual(ol_res.meta.keywords, "Economic history; Brazil")
        self.assertEqual(ol_res.meta.isbn, "9788522400001")
        self.assertIn("Capítulo 1: Industrialização", ol_res.meta.biblio["table_of_contents"])

    def test_crossref_title_scielo_and_repec_sources_and_doi_propagation(self) -> None:
        from publication_collector.sources.base import SourceContext
        from publication_collector.sources.doi_resolver import CrossrefTitleDoiSource
        from publication_collector.sources.economics import RepecSource
        from publication_collector.sources.scielo import ScieloSource

        # 1. CrossrefTitleDoiSource skips items with DOI and resolves missing DOI strictly
        cr_title = CrossrefTitleDoiSource()
        has_doi_ctx = SourceContext(
            target=PublicationTarget(publication_id=10, title="Existing DOI Paper", doi="10.1000/already"),
            session=MagicMock(),
            http_cfg=PubHttpSettings(user_agent="test"),
        )
        self.assertFalse(cr_title.can_handle(has_doi_ctx))

        no_doi_target = PublicationTarget(
            publication_id=11,
            title="Monetary Policy and Fiscal Rules in Brazil",
            authors="Ana Costa",
            publication_date="2023-01-01",
        )
        cr_search_resp = MagicMock(status_code=200)
        cr_search_resp.json.return_value = {
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/wrong",
                        "title": ["Totally Unrelated Biology Paper"],
                        "author": [{"family": "Smith"}],
                        "issued": {"date-parts": [[2023]]},
                    },
                    {
                        "DOI": "10.1590/1234-5678-90",
                        "title": ["Monetary Policy and Fiscal Rules in Brazil"],
                        "author": [{"family": "Costa"}],
                        "issued": {"date-parts": [[2023]]},
                        "publisher": "SciELO",
                        "subject": ["Macroeconomics"],
                    },
                ]
            }
        }
        cr_sess = MagicMock()
        cr_sess.get.return_value = cr_search_resp
        cr_res = cr_title.fetch(SourceContext(target=no_doi_target, session=cr_sess, http_cfg=PubHttpSettings(user_agent="test")))
        self.assertEqual(cr_res.meta.doi, "10.1590/1234-5678-90")
        self.assertEqual(cr_res.meta.publisher, "SciELO")
        self.assertEqual(cr_res.meta.keywords, "Macroeconomics")

        # 2. SourceRegistry.discover propagates resolved DOI to target.doi for downstream DOI-requiring sources
        cfg = load_publications_config(Path(__file__).resolve().parent.parent / "config.toml", ensure_dirs=False)
        called_sources: list[str] = []

        class _MockDoiResolver:
            name = "crossref_title"
            priority = 18
            tier = "free_api"
            phase = "extended"
            requires_doi = False
            description = ""

            def is_enabled(self, _cfg):
                return True

            def can_handle(self, ctx):
                return not ctx.cleaned_doi

            def fetch(self, _ctx):
                from publication_collector.models import SourceResult
                r = SourceResult(source_name="crossref_title")
                r.meta.doi = "10.1590/1234-5678-90"
                return r

        class _MockNeedDoi:
            name = "crossref"
            priority = 20
            tier = "free_api"
            phase = "extended"
            requires_doi = True
            description = ""

            def is_enabled(self, _cfg):
                return True

            def can_handle(self, ctx):
                return bool(ctx.cleaned_doi)

            def fetch(self, ctx):
                from publication_collector.models import SourceResult
                called_sources.append(ctx.cleaned_doi or "")
                return SourceResult(source_name="crossref", pdf_urls=["https://example.org/p.pdf"])

        registry = SourceRegistry(MagicMock(), cfg.http, sources_cfg=cfg.sources)
        registry._instances = {"crossref_title": _MockDoiResolver(), "crossref": _MockNeedDoi()}  # type: ignore[dict-item]
        bundle = registry.discover(PublicationTarget(publication_id=12, title="Monetary Policy and Fiscal Rules in Brazil"), only_sources=["crossref_title", "crossref"])
        self.assertEqual(bundle.meta.doi, "10.1590/1234-5678-90")
        self.assertEqual(called_sources, ["10.1590/1234-5678-90"])
        self.assertEqual(bundle.pdf_urls, ["https://example.org/p.pdf"])

        # 3. SciELO extracts bilingual abstracts, keywords, ISSN, and PDF/XML URLs
        scielo = ScieloSource()
        scielo_resp = MagicMock(status_code=200)
        scielo_resp.json.return_value = {
            "code": "S0101-41612023000100100",
            "article": {
                "v83": [{"_": "Resumo em português sobre política monetária e inflação.", "l": "pt"}],
                "v85": [{"_": "inflação"}, {"_": "juros"}],
                "v35": [{"_": "0101-4161"}],
                "v480": [{"_": "Estudos Econômicos"}],
                "v880": [{"_": "S0101-41612023000100100"}],
            },
            "fulltext_urls": {
                "pdf": {"pt": "https://www.scielo.br/j/ee/a/xyz/?format=pdf&lang=pt"},
                "xml": "https://www.scielo.br/j/ee/a/xyz/?format=xml",
            },
        }
        sc_sess = MagicMock()
        sc_sess.get.return_value = scielo_resp
        sc_res = scielo.fetch(
            SourceContext(
                target=PublicationTarget(publication_id=13, title="Política Monetária", doi="10.1590/0101-4161531100"),
                session=sc_sess,
                http_cfg=PubHttpSettings(user_agent="test"),
            )
        )
        self.assertIn("política monetária", sc_res.meta.abstract or "")
        self.assertEqual(sc_res.meta.keywords, "inflação; juros")
        self.assertEqual(sc_res.meta.issn, "0101-4161")
        self.assertIn("https://www.scielo.br/j/ee/a/xyz/?format=pdf&lang=pt", sc_res.pdf_urls)
        self.assertIn("https://www.scielo.br/j/ee/a/xyz/?format=xml", sc_res.xml_urls)

        # 4. RePEc extracts JEL codes, abstract, keywords, and PDF link for matching working papers
        repec = RepecSource()
        search_html = b'<html><body><a href="/paper/feawp/2023-05.htm">Credit Cycles and Growth in Brazil</a></body></html>'
        detail_html = (
            b"<html><head>"
            b'<meta name="citation_pdf_url" content="https://econpapers.repec.org/scripts/redir.pf?u=https://fea.usp.br/td05.pdf">'
            b"</head><body>"
            b"<h1>Credit Cycles and Growth in Brazil</h1>"
            b"<p>Abstract: This working paper analyzes credit cycles in Brazil over 2000-2022.</p>"
            b"<p>JEL-codes: E44; G21</p>"
            b"<p>Keywords: credit cycles; banking; Brazil</p>"
            b"</body></html>"
        )
        rep_sess = MagicMock()
        rep_sess.get.side_effect = [
            MagicMock(status_code=200, content=search_html),
            MagicMock(status_code=200, content=detail_html),
        ]
        rep_res = repec.fetch(
            SourceContext(
                target=PublicationTarget(
                    publication_id=14,
                    title="Credit Cycles and Growth in Brazil",
                    authors="Ana Costa",
                    publication_category="working-paper",
                ),
                session=rep_sess,
                http_cfg=PubHttpSettings(user_agent="test"),
            )
        )
        self.assertIn("credit cycles in Brazil", rep_res.meta.abstract or "")
        self.assertEqual(rep_res.meta.jel_codes, "E44; G21")
        self.assertIn("credit cycles", rep_res.meta.keywords or "")
        self.assertTrue(any("td05.pdf" in u for u in rep_res.pdf_urls))

    def test_repository_selects_and_updates_non_destructively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fea.sqlite"
            ensure_schema(db_path)
            now = "2026-01-01T00:00:00Z"

            def _seed_work(
                conn: object,
                title: str,
                *,
                doi: str | None = None,
                oa_id: str | None = None,
                pub_date: str | None = None,
                date_prec: str | None = None,
                work_type: str = "journal_article",
                oa_status: str = "unknown",
                abstract: str | None = None,
                abstract_src: str | None = None,
                is_faculty_attributed: int = 1,
                consistency_score: float = 0.90,
                author_person_id: int | None = None,
                author_name: str | None = None,
                degree_level: str | None = None,
                program_name: str | None = None,
                defense_date: str | None = None,
            ) -> int:
                _ = date_prec
                assert hasattr(conn, "execute")
                eff_abs_src = abstract_src if abstract else None
                pub_year = extract_publication_year(pub_date)
                norm_doi = doi.replace("https://doi.org/", "").lower() if doi else None
                norm_oa = oa_id.rsplit("/", 1)[-1].upper() if oa_id else None
                cur = conn.execute(
                    """
                    INSERT INTO works (
                        title, normalized_title, work_type, publication_year, publication_date,
                        doi, openalex_id, oa_status, abstract, abstract_source, degree_level, program_name, defense_date,
                        discovery_source, is_faculty_work,
                        consistency_score, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'openalex', ?, ?, ?, ?)
                    """,
                    (
                        title,
                        normalize_ascii(title),
                        work_type,
                        pub_year,
                        pub_date,
                        norm_doi,
                        norm_oa,
                        oa_status,
                        abstract,
                        eff_abs_src,
                        degree_level,
                        program_name,
                        defense_date,
                        is_faculty_attributed,
                        consistency_score,
                        now,
                        now,
                    ),
                )
                wid = int(cur.lastrowid or 0)
                if author_person_id is not None or author_name:
                    a_name = author_name or "Author"
                    conn.execute(
                        """
                        INSERT INTO work_contributions (
                            work_id, person_id, role, position, raw_person_name,
                            normalized_person_name, match_method, match_confidence, source_system
                        ) VALUES (?, ?, 'author', 1, ?, ?, ?, ?, 'openalex')
                        """,
                        (
                            wid,
                            author_person_id,
                            a_name,
                            normalize_name(a_name) or "author",
                            "exact_name_context" if author_person_id is not None else None,
                            0.95 if author_person_id is not None else None,
                        ),
                    )
                return wid

            resolver = PersonResolver()
            with open_sqlite(db_path) as conn:
                danilo_id = resolver.resolve_person(
                    conn,
                    raw_name="Danilo Camargo Igliori",
                    source_system="fea_portal",
                    department_code="usp.fea.eae",
                    now_iso=now,
                ).person_id
                assert danilo_id is not None
                add_person_alias(
                    conn,
                    person_id=danilo_id,
                    raw_name="Danilo Igliori",
                    source_system="fea_portal",
                    alias_kind="display_alternative",
                )
                w1 = _seed_work(
                    conn,
                    "Macro Paper",
                    doi="10.1000/abc",
                    pub_date="2025-02-01",
                    abstract="Existing abstract text here.",
                    abstract_src="openalex",
                    author_person_id=danilo_id,
                    author_name="Danilo Camargo Igliori",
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
                sha256="a" * 64,
                download_source="unpaywall",
                download_method="api",
                meta=PublicationMetadata(
                    abstract="Should not overwrite existing abstract.",
                    abstract_source="crossref",
                    keywords="Inflation; Brazil",
                    isbn="978-0-00-000001-0",
                    issn="0101-4161",
                    publisher="Oxford University Press",
                    primary_topic="Macroeconomics",
                    topics="Macroeconomics; Monetary Policy",
                    sdgs="Decent work and economic growth",
                    fwci=1.9,
                    reference_count=22,
                    referenced_works="W1; W2",
                    grants="FAPESP",
                    license="cc-by",
                    oa_version="publishedVersion",
                    tldr="Short summary of inflation in Brazil.",
                    author_affiliations="USP (BR)",
                    jel_codes="E52",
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
                    SELECT w.abstract, w.abstract_source, w.volume, w.issue, w.first_page, w.last_page,
                           w.tldr, w.oa_version, w.license_url, w.consistency_score, w.retrieval_status,
                           w.keywords, w.jel_codes, w.sdgs, w.grants, w.referenced_works,
                           w.reference_count, w.fwci, w.isbn,
                           wf.file_format, wf.source_system, wf.retrieval_method
                    FROM works w
                    JOIN work_files wf ON wf.work_id = w.work_id
                    WHERE w.work_id = ?
                    """,
                    (w1,),
                ).fetchone()

            self.assertEqual(row["abstract"], "Existing abstract text here.")
            self.assertEqual(row["abstract_source"], "openalex")
            self.assertEqual(row["retrieval_status"], "downloaded")
            self.assertEqual(row["source_system"], "unpaywall")
            self.assertEqual(row["retrieval_method"], "api")
            self.assertGreaterEqual(row["consistency_score"], 0.85)
            self.assertEqual((row["volume"], row["issue"], row["first_page"], row["last_page"]), ("10", "2", "101", "125"))
            cached_meta = json.loads((Path(tmp) / "cache" / "metadata" / f"{w1}.json").read_text(encoding="utf-8"))
            self.assertEqual(cached_meta["biblio"]["volume"], "10")
            self.assertEqual({t.strip() for t in row["keywords"].split(";")}, {"Inflation", "Brazil"})
            self.assertEqual(row["jel_codes"], "E52")
            self.assertEqual(row["sdgs"], "Decent work and economic growth")
            self.assertEqual(row["grants"], "FAPESP")
            self.assertEqual(sorted(t.strip() for t in row["referenced_works"].split(";")), ["W1", "W2"])
            self.assertEqual(row["reference_count"], 22)
            self.assertAlmostEqual(row["fwci"], 1.9)
            self.assertEqual(row["isbn"], "9780000000010")
            self.assertEqual(row["oa_version"], "publishedVersion")
            self.assertEqual(row["tldr"], "Short summary of inflation in Brazil.")

            # Verify discretionary filters (corpus_roles, degree_levels, student_department, mentor, min_consistency_score)
            with open_sqlite(db_path) as conn:
                ana_id = resolver.resolve_person(conn, raw_name="Ana Costa", source_system="fea_portal", department_code="usp.fea.eae", now_iso=now).person_id
                bruno_id = resolver.resolve_person(conn, raw_name="Bruno Lima", source_system="fea_portal", department_code="usp.fea.ead", now_iso=now).person_id
                stu_a = resolver.resolve_person(conn, raw_name="Aluno A", source_system="capes", is_fea_faculty=False, now_iso=now).person_id
                stu_b = resolver.resolve_person(conn, raw_name="Aluno B", source_system="openalex", is_fea_faculty=False, now_iso=now).person_id
                w_thesis = _seed_work(
                    conn,
                    "Economia Thesis",
                    work_type="thesis",
                    pub_date="2022-01-01",
                    is_faculty_attributed=0,
                    consistency_score=0.85,
                    author_person_id=stu_a,
                    author_name="Aluno A",
                    degree_level="masters",
                    program_name="Economia",
                    defense_date="2022-05-01",
                )
                conn.execute(
                    "INSERT INTO work_contributions (work_id, person_id, role, raw_person_name, normalized_person_name, match_method, match_confidence, source_system) VALUES (?, ?, 'advisor', 'Ana Costa', 'ana costa', 'exact_name_context', 0.95, 'capes')",
                    (w_thesis, ana_id),
                )

                w_b_thesis = _seed_work(
                    conn,
                    "Admin Thesis",
                    work_type="thesis",
                    pub_date="2020-01-01",
                    is_faculty_attributed=0,
                    consistency_score=0.25,
                    author_person_id=stu_b,
                    author_name="Aluno B",
                    degree_level="doctorate",
                    program_name="Administração",
                    defense_date="2020-06-01",
                )
                conn.execute(
                    "INSERT INTO work_contributions (work_id, person_id, role, raw_person_name, normalized_person_name, match_method, match_confidence, source_system) VALUES (?, ?, 'advisor', 'Bruno Lima', 'bruno lima', 'exact_name_context', 0.95, 'capes')",
                    (w_b_thesis, bruno_id),
                )
                _w_b_paper = _seed_work(
                    conn,
                    "Admin Paper",
                    work_type="journal_article",
                    pub_date="2023-01-01",
                    is_faculty_attributed=0,
                    consistency_score=0.25,
                    author_person_id=stu_b,
                    author_name="Aluno B",
                )

                w_old = _seed_work(conn, "No Identifiers Old", pub_date="2026-01-01", consistency_score=0.20)
                w_doi = _seed_work(conn, "Has DOI Only", doi="10.1000/doi-only", pub_date="2020-01-01", consistency_score=0.20)
                w_oa = _seed_work(conn, "Known OA Older", doi="10.1000/oa-old", oa_id="W3", pub_date="2018-01-01", oa_status="gold", consistency_score=0.20)
                w_oa_only = _seed_work(conn, "OpenAlex Only", oa_id="W4", pub_date="2025-01-01", consistency_score=0.20)

            ordered_ids = [
                t.publication_id
                for t in repo.select_targets(PublicationFilters(only_missing=True))
                if t.title in ("No Identifiers Old", "Has DOI Only", "Known OA Older", "OpenAlex Only")
            ]
            self.assertEqual(ordered_ids, [w_oa, w_doi, w_oa_only, w_old])
            self.assertEqual(len(repo.select_targets(PublicationFilters(corpus_roles=["fea_student_thesis"]))), 2)
            self.assertEqual(len(repo.select_targets(PublicationFilters(corpus_roles=["fea_student_paper"]))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(degree_levels=["mestrado"]))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(student_department_contains="Administra"))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(mentor_name_contains="Ana Costa"))), 1)
            self.assertEqual(len(repo.select_targets(PublicationFilters(min_consistency_score=0.8))), 1)

    def test_stage2_per_publication_skipped_sources_isolation(self) -> None:
        http_cfg = PubHttpSettings(
            user_agent="test",
            timeout_seconds=5,
            connect_timeout_seconds=2.0,
            read_timeout_seconds=5.0,
            max_retries=1,
            retry_backoff_seconds=0.0,
            request_delay_seconds=0.0,
            use_curl_cffi_fallback=False,
            use_extended_sources=True,
        )
        dl = ArticleDownloader(http_cfg, sources_cfg={"semantic_scholar": {"enabled": True}})
        # Trip semantic_scholar via shared QuotaGuard before running publications
        dl.registry.mark_rate_limited("semantic_scholar", "http_429")

        # Publication A: PDF resolves cleanly via direct candidate even though semantic_scholar is limited
        fake_pdf = b"%PDF-1.7 " + b"x" * 5000
        ok_resp = MagicMock()
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.status_code = 200
        ok_resp.url = "https://repo.org/open.pdf"
        ok_resp.headers = {"Content-Type": "application/pdf"}
        ok_resp.iter_content.return_value = [fake_pdf]
        with patch.object(dl.session, "get", return_value=ok_resp):
            res_a = dl.download(
                PublicationTarget(publication_id=1, title="Open Access Paper", doi="10.1000/oa"),
                pdf_candidates=["https://repo.org/open.pdf"],
                landing_candidates=[],
                only_sources=["semantic_scholar"],
                run_apis=True,
                run_fallback=False,
            )
        self.assertTrue(res_a.success)
        self.assertFalse(res_a.rate_limited)
        self.assertEqual(res_a.skipped_sources, [])

        # Publication B: applicable semantic_scholar skipped and no PDF found -> not_collected
        res_b = dl.download(
            PublicationTarget(publication_id=2, title="Skipped Applicable Paper With Long Title", doi="10.1000/miss"),
            pdf_candidates=[],
            landing_candidates=[],
            only_sources=["semantic_scholar"],
            run_apis=True,
            run_fallback=False,
        )
        self.assertFalse(res_b.success)
        self.assertTrue(res_b.rate_limited)
        self.assertEqual(res_b.skipped_sources, [("semantic_scholar", "http_429")])

        # Publication C: excluded/non-applicable skipped sources + clean no-PDF -> metadata_only (NOT poisoned)
        res_c = dl.download(
            PublicationTarget(publication_id=3, title="Cleanly Checked Paywalled Paper", doi="10.1000/paywall"),
            pdf_candidates=[],
            landing_candidates=[],
            only_sources=["capes"],  # CAPES not applicable to journal article without thesis category
            run_apis=True,
            run_fallback=False,
        )
        dl.close()
        self.assertFalse(res_c.success)
        self.assertFalse(res_c.rate_limited)
        self.assertEqual(res_c.skipped_sources, [])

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
        with patch.object(downloader.session, "get", return_value=fake_resp):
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

    def test_downloader_retains_html_metadata_even_on_paywalled_page(self) -> None:
        http_cfg = PubHttpSettings(
            user_agent="test",
            timeout_seconds=5,
            max_retries=1,
            retry_backoff_seconds=0.0,
            request_delay_seconds=0.0,
            use_curl_cffi_fallback=False,
            use_extended_sources=False,
        )
        dl = ArticleDownloader(http_cfg)
        paywall_html = (
            b"<html><head>"
            b'<meta name="citation_abstract" content="Abstract recovered from paywalled landing page. JEL: G12">'
            b'<meta name="citation_keywords" content="Asset Pricing; Risk">'
            b'<meta name="citation_publisher" content="Academic Press">'
            b"</head><body>Purchase PDF to read. " + b"word " * 260 + b"</body></html>"
        )
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.status_code = 200
        fake_resp.url = "https://publisher.org/book"
        fake_resp.headers = {"Content-Type": "text/html"}
        fake_resp.iter_content.return_value = [paywall_html]
        with patch.object(dl.session, "get", return_value=fake_resp):
            target = PublicationTarget(publication_id=9, title="Paywalled Book")
            result = dl.download(
                target,
                pdf_candidates=[],
                landing_candidates=["https://publisher.org/book"],
                run_apis=False,
                run_fallback=True,
            )
        dl.close()

        self.assertFalse(result.success)
        self.assertIn("Abstract recovered from paywalled landing page", result.meta.abstract or "")
        self.assertEqual(result.meta.keywords, "Asset Pricing; Risk")
        self.assertEqual(result.meta.publisher, "Academic Press")
        self.assertEqual(result.meta.jel_codes, "G12")

    def test_select_targets_explain_query_plan_has_zero_correlated_subqueries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "eqp.sqlite"
            ensure_schema(db_path)
            repo = PublicationRepository(db_path)
            filter_sets = [
                PublicationFilters(only_missing=True),
                PublicationFilters(
                    departamento_contains="Economia",
                    faculty_name_contains="Ana",
                    only_with_doi=True,
                    doi_filter="10.1000",
                    corpus_roles=["fea_student_paper"],
                    student_department_contains="Economia",
                    mentor_name_contains="Ana",
                    only_missing=False,
                ),
            ]
            with open_sqlite(db_path) as conn:
                for filters in filter_sets:
                    sql, params = repo._build_select_targets_query(conn, filters)
                    plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
                    details = [str(r[3]) for r in plan_rows]
                    self.assertFalse(
                        any("CORRELATED SCALAR SUBQUERY" in d for d in details),
                        f"Unexpected correlated scalar subquery in plan: {details}",
                    )

    def test_capes_source_usp_jsonl_fast_path_and_streaming_non_usp_fallback(self) -> None:
        from publication_collector.sources.base import SourceContext

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "pub_cache"
            capes_dir = cache_dir / "capes"
            capes_dir.mkdir(parents=True, exist_ok=True)
            pad_abs = "Resumo detalhado sobre crescimento economico e produtividade industrial no Brasil " * 12
            csv_path = capes_dir / "capes_2021.csv"
            csv_path.write_text(
                "TituloTese;Autor;ResumoTese;Idioma;URLTextoCompleto;SiglaIes;NomeIes;NomePrograma;Nivel;NM_ORIENTADOR\n"
                f"Crescimento economico e produtividade industrial no Brasil;Carlos Silva;{pad_abs};Portugues;https://teses.usp.br/tese_usp.pdf;USP;Universidade de Sao Paulo;Economia;Mestrado;Maria Souza\n"
                f"Estabilidade financeira e bancos centrais na America Latina;Joao Lima;{pad_abs};Portugues;https://unicamp.br/tese_uni.pdf;UNICAMP;Universidade Estadual de Campinas;Economia;Doutorado;Pedro Dias\n",
                encoding="utf-8",
            )

            cache = CapesCatalogCache()
            source = CapesCatalogSource(cache=cache)

            # 1. USP query uses capes_usp_2021.jsonl fast-path without caching nationwide _year_indices
            ctx_usp = SourceContext(
                target=PublicationTarget(
                    publication_id=10,
                    title="Crescimento economico e produtividade industrial no Brasil",
                    publication_date="2021",
                    publication_category="thesis-dissertation",
                    authors="Carlos Silva",
                ),
                session=MagicMock(),
                http_cfg=PubHttpSettings(user_agent="test"),
                source_cfg={"ies_filter": "USP", "usp_only": True},
                cache_dir=cache_dir,
            )
            res_usp = source.fetch(ctx_usp)
            self.assertTrue((capes_dir / "usp_filtered" / "capes_usp_2021.jsonl").exists())
            self.assertEqual(res_usp.pdf_urls, ["https://teses.usp.br/tese_usp.pdf"])
            self.assertIn("produtividade industrial", res_usp.meta.abstract or "")
            self.assertNotIn(2021, cache._year_indices)

            # 2. Non-USP query falls back cleanly to O(1) CSV streaming scan
            ctx_uni = SourceContext(
                target=PublicationTarget(
                    publication_id=11,
                    title="Estabilidade financeira e bancos centrais na America Latina",
                    publication_date="2021",
                    publication_category="thesis-dissertation",
                    authors="Joao Lima",
                ),
                session=MagicMock(),
                http_cfg=PubHttpSettings(user_agent="test"),
                source_cfg={"ies_filter": "UNICAMP", "usp_only": False},
                cache_dir=cache_dir,
            )
            res_uni = source.fetch(ctx_uni)
            self.assertEqual(res_uni.pdf_urls, ["https://unicamp.br/tese_uni.pdf"])
            self.assertNotIn(2021, cache._year_indices)

    def test_streaming_pdf_staging_incremental_sha256_and_size_limit_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "pub.sqlite"
            raw_dir = tmp_path / "raw"
            staging_dir = raw_dir / ".staging"
            ensure_schema(db_path)
            repo = PublicationRepository(db_path)

            with open_sqlite(db_path) as conn:
                for wid in (101, 102):
                    conn.execute(
                        "INSERT INTO works (work_id, title, normalized_title, work_type, discovery_source, created_at, updated_at) "
                        "VALUES (?, ?, ?, 'journal_article', 'openalex', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                        (wid, f"Work {wid}", f"work {wid}"),
                    )

            pdf_bytes = b"%PDF-1.5\n" + (b"0123456789ABCDEF" * 400)  # 6,409 bytes
            oversized_bytes = b"%PDF-1.5\n" + (b"Z" * 20_000)

            def _mock_stream(payload: bytes, status: int = 200):
                resp = MagicMock()
                resp.status_code = status
                resp.url = "https://example.org/paper.pdf"
                resp.headers = {"Content-Type": "application/pdf"}
                chunk_size = 2048
                resp.iter_content.return_value = [payload[i : i + chunk_size] for i in range(0, len(payload), chunk_size)]
                resp.__enter__ = MagicMock(return_value=resp)
                resp.__exit__ = MagicMock(return_value=False)
                return resp

            cfg = PubHttpSettings(
                user_agent="test",
                max_download_bytes=16_384,
                request_delay_seconds=0.0,
                use_extended_sources=False,
                use_curl_cffi_fallback=False,
            )
            dl = ArticleDownloader(cfg, staging_dir=staging_dir)

            target_ok = PublicationTarget(publication_id=101, title="Streaming PDF", publication_date="2024", publication_category="article", doi="10.1000/stream1")
            with patch.object(dl.session, "get", return_value=_mock_stream(pdf_bytes)):
                res_ok = dl.download(target_ok, pdf_candidates=["https://example.org/ok.pdf"], landing_candidates=[], run_apis=True, run_fallback=False)

            self.assertTrue(res_ok.success)
            self.assertIsNotNone(res_ok.staging_path)
            assert res_ok.staging_path is not None
            self.assertTrue(res_ok.staging_path.exists())
            self.assertEqual(res_ok.raw_bytes, b"")
            self.assertEqual(res_ok.byte_size, len(pdf_bytes))
            self.assertEqual(res_ok.sha256, hashlib.sha256(pdf_bytes).hexdigest())

            saved_path = save_raw_publication(
                publication_id=target_ok.publication_id,
                doi=target_ok.doi,
                openalex_id=None,
                year_folder="2024",
                publication_category="article",
                detected_format=res_ok.detected_format,
                raw_bytes=res_ok.raw_bytes,
                staging_path=res_ok.staging_path,
                raw_cache_dir=raw_dir,
                save_raw=True,
            )
            self.assertIsNotNone(saved_path)
            assert saved_path is not None
            self.assertFalse(res_ok.staging_path.exists())
            self.assertEqual(saved_path.read_bytes(), pdf_bytes)

            repo.save_outcome(target_ok, res_ok, raw_path=saved_path, mark_final=True)
            with open_sqlite(db_path) as conn:
                wf = conn.execute("SELECT byte_size, sha256 FROM work_files WHERE work_id = 101").fetchone()
                self.assertEqual(wf["byte_size"], len(pdf_bytes))
                self.assertEqual(wf["sha256"], res_ok.sha256)

            # Exceeding max_download_bytes leaves zero .part staging leftovers
            target_big = PublicationTarget(publication_id=102, title="Oversized PDF", publication_date="2024", publication_category="article", doi="10.1000/big")
            with patch.object(dl.session, "get", return_value=_mock_stream(oversized_bytes)):
                res_big = dl.download(target_big, pdf_candidates=["https://example.org/big.pdf"], landing_candidates=[], run_apis=True, run_fallback=False)
            self.assertFalse(res_big.success)
            self.assertEqual(list(staging_dir.glob("*.part")), [])
            dl.close()


if __name__ == "__main__":
    unittest.main()
