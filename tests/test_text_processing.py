"""Tests for Stage 3 `text-processing` package and monorepo package-boundary isolation."""

from __future__ import annotations

import ast
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from academic_core.db import ensure_schema, open_sqlite


class TestTextProcessing(unittest.TestCase):
    def test_extract_document_metadata_from_english_and_portuguese_text(self) -> None:
        from text_processing.extractor import extract_document_metadata

        en_text = (
            "Monetary Policy in Emerging Markets\n"
            "Abstract\n"
            "This paper studies inflation targeting rules and central bank credibility across Latin America.\n"
            "Keywords: Inflation targeting; Central banks; Monetary policy\n"
            "JEL Classification: E52, E58, C23\n"
            "1. Introduction\n"
            "Monetary policy frameworks evolved rapidly."
        )
        meta_en = extract_document_metadata(en_text, page_count=18)
        self.assertIn("inflation targeting rules", meta_en.abstract or "")
        self.assertEqual(meta_en.keywords, "Inflation targeting; Central banks; Monetary policy")
        self.assertEqual(meta_en.jel_codes, "E52; E58; C23")
        self.assertEqual(meta_en.page_count, 18)
        self.assertGreater(meta_en.word_count, 20)

        pt_text = (
            "Desigualdade Regional no Brasil\n"
            "Resumo\n"
            "Analisamos a convergência de renda entre estados brasileiros nas últimas três décadas.\n"
            "Palavras-chave: desigualdade regional; convergência; crescimento\n"
            "Classificação JEL: R11; O47\n"
            "Introdução\n"
            "O debate regional brasileiro."
        )
        meta_pt = extract_document_metadata(pt_text)
        self.assertIn("convergência de renda", meta_pt.abstract or "")
        self.assertEqual(meta_pt.keywords, "desigualdade regional; convergência; crescimento")
        self.assertEqual(meta_pt.jel_codes, "R11; O47")

    def test_extract_text_from_html_xml_txt_and_pdf(self) -> None:
        from text_processing.extractor import extract_text_from_file

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            html_file = tmp_path / "paper.html"
            html_file.write_text(
                "<html><body><script>bad()</script><article><p>Abstract: Economic growth study over fifty years.</p></article></body></html>",
                encoding="utf-8",
            )
            html_text, _ = extract_text_from_file(html_file, "html")
            self.assertIn("Economic growth study", html_text)
            self.assertNotIn("bad()", html_text)

            xml_file = tmp_path / "paper.xml"
            xml_file.write_text("<article><front><abstract><p>JATS XML abstract content.</p></abstract></front></article>", encoding="utf-8")
            xml_text, _ = extract_text_from_file(xml_file, "xml")
            self.assertIn("JATS XML abstract content", xml_text)

            txt_file = tmp_path / "paper.txt"
            txt_file.write_text("Plain text research paper body.", encoding="utf-8")
            txt_text, _ = extract_text_from_file(txt_file, "txt")
            self.assertEqual(txt_text, "Plain text research paper body.")

            pdf_file = tmp_path / "paper.pdf"
            pdf_file.write_bytes(b"%PDF-1.7 dummy")
            with patch("text_processing.extractor._extract_pdf_via_pdftotext", return_value=("Extracted PDF text.", 12)):
                pdf_text, pages = extract_text_from_file(pdf_file, "pdf")
            self.assertEqual(pdf_text, "Extracted PDF text.")
            self.assertEqual(pages, 12)

    def test_journal_ranking_lookup_loads_qualis_and_sjr_with_multi_issn(self) -> None:
        from text_processing.rankings import JournalRankingLookup

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            qualis_csv = tmp_path / "qualis.csv"
            qualis_csv.write_text(
                "ISSN;Título;Estrato\n"
                "0101-4161;Estudos Econômicos;A2\n"
                "0022-3808;Journal of Political Economy;A1\n",
                encoding="utf-8",
            )
            sjr_csv = tmp_path / "sjr.csv"
            sjr_csv.write_text(
                'Title;Issn;SJR;SJR Best Quartile\n'
                '"Estudos Economicos";"01014161, 19805357";"0,452";Q3\n'
                '"Journal of Political Economy";"00223808";"6,120";Q1\n',
                encoding="utf-8",
            )
            lookup = JournalRankingLookup.from_files(qualis_csv=qualis_csv, sjr_csv=sjr_csv)
            r1 = lookup.get("1980-5357")
            assert r1 is not None
            self.assertEqual(r1.sjr_quartile, "Q3")
            self.assertAlmostEqual(r1.sjr_score or 0.0, 0.452)

            r2 = lookup.get("01014161")
            assert r2 is not None
            self.assertEqual(r2.qualis_stratum, "A2")
            self.assertEqual(r2.sjr_quartile, "Q3")

    def test_pipeline_updates_missing_metadata_non_destructively_and_applies_rankings(self) -> None:
        from academic_core.person_resolution import resolve_or_create_venue
        from text_processing.cli import main as text_cli
        from text_processing.pipeline import TextProcessingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "db.sqlite"
            ensure_schema(db_path)

            txt1 = tmp_path / "p1.txt"
            txt1.write_text(
                "Abstract\n"
                "This paper investigates Brazilian trade liberalization and productivity gains.\n"
                "Keywords: Trade; Productivity; Brazil\n"
                "JEL Classification: F14; D24\n"
                + ("word " * 40),
                encoding="utf-8",
            )
            txt2 = tmp_path / "p2.txt"
            txt2.write_text(
                "Abstract\n"
                "A different abstract that must not overwrite the existing one.\n",
                encoding="utf-8",
            )
            qualis_csv = tmp_path / "qualis.csv"
            qualis_csv.write_text("ISSN;Estrato\n0101-4161;A2\n", encoding="utf-8")

            now = "2026-01-01T00:00:00Z"
            with open_sqlite(db_path) as conn:
                vid = resolve_or_create_venue(
                    conn,
                    venue_name="Estudos Economicos",
                    issn="0101-4161",
                    venue_type="journal",
                    source_system="openalex",
                    now_iso=now,
                )
                assert vid is not None
                wids: list[int] = []
                for title, txt_path, existing_abs, abs_src, sha in (
                    ("Trade Paper", txt1, None, None, "a" * 64),
                    ("Existing Abstract Paper", txt2, "Already populated abstract text.", "openalex", "b" * 64),
                ):
                    cur = conn.execute(
                        """
                        INSERT INTO works (
                            title, normalized_title, work_type, venue_id, abstract, abstract_source,
                            discovery_source, created_at, updated_at
                        ) VALUES (?, ?, 'journal_article', ?, ?, ?, 'openalex', ?, ?)
                        """,
                        (title, title.lower(), vid, existing_abs, abs_src, now, now),
                    )
                    wid = int(cur.lastrowid or 0)
                    wids.append(wid)
                    conn.execute(
                        """
                        INSERT INTO work_files (
                            work_id, file_format, sha256, byte_size, storage_path,
                            source_url, source_system, retrieval_method, retrieved_at
                        ) VALUES (?, 'txt', ?, ?, ?, 'https://example.org/p.txt', 'openalex', 'api', ?)
                        """,
                        (wid, sha, txt_path.stat().st_size, str(txt_path), now),
                    )

            summary = TextProcessingPipeline(db_path, qualis_csv=qualis_csv, workers=2).run()
            self.assertEqual(summary["processed_files"], 2)
            self.assertEqual(summary["abstracts_filled"], 1)
            self.assertEqual(summary["rankings_updated"], 1)

            with open_sqlite(db_path) as conn:
                r1 = conn.execute("SELECT * FROM works WHERE work_id = ?", (wids[0],)).fetchone()
                r2 = conn.execute("SELECT * FROM works WHERE work_id = ?", (wids[1],)).fetchone()
                wf1 = conn.execute("SELECT * FROM work_files WHERE work_id = ?", (wids[0],)).fetchone()
                ven = conn.execute("SELECT qualis_stratum FROM venues WHERE venue_id = ?", (vid,)).fetchone()
                sr = conn.execute("SELECT source_system FROM source_records WHERE subject_type = 'work' AND subject_id = ? AND source_system = 'local_fulltext'", (wids[0],)).fetchone()

            self.assertIn("Brazilian trade liberalization", r1["abstract"])
            self.assertEqual(r1["abstract_source"], "local_fulltext")
            self.assertEqual({t.strip() for t in r1["keywords"].split(";")}, {"Trade", "Productivity", "Brazil"})
            self.assertEqual(sorted(t.strip() for t in r1["jel_codes"].split(";")), ["D24", "F14"])
            self.assertEqual(ven["qualis_stratum"], "A2")
            self.assertIsNotNone(sr)
            self.assertIsNotNone(wf1["text_extracted_at"])
            self.assertGreater(wf1["extracted_word_count"], 40)

            self.assertEqual(r2["abstract"], "Already populated abstract text.")
            self.assertEqual(r2["abstract_source"], "openalex")

            cfg_file = tmp_path / "config.toml"
            cfg_file.write_text(
                f'[paths]\ncache_dir = "cache"\ndata_dir = "data"\nlogs_dir = "{tmp_path / "logs"}"\n'
                f'http_cache_db = "cache/http_cache.sqlite"\ndatabase = "{db_path}"\n'
                'publications_cache_dir = "cache/pubs"\n'
                'publications_raw_dir = "cache/pubs/raw"\n'
                '[http]\nuser_agent = "test"\nmailto = "a@b.c"\n',
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                exit_code = text_cli(["--config", str(cfg_file), "--qualis-csv", str(qualis_csv), "--workers", "2"])
            self.assertEqual(exit_code, 0)
            raw_out = buf.getvalue()
            cli_out = json.loads(raw_out[raw_out.index("{\n"):])
            self.assertEqual(cli_out["processed_files"], 0)

    def test_select_downloaded_targets_deduplicates_per_work_before_limit_and_lean_tuples(self) -> None:
        from text_processing.repository import TextProcessingRepository

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "tp_dedup.sqlite"
            ensure_schema(db_path)
            with open_sqlite(db_path) as conn:
                for wid in (110, 120):
                    conn.execute(
                        "INSERT INTO works (work_id, title, normalized_title, work_type, discovery_source, created_at, updated_at) "
                        "VALUES (?, ?, ?, 'journal_article', 'openalex', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                        (wid, f"Paper {wid}", f"paper {wid}"),
                    )
                conn.execute(
                    "INSERT INTO work_files (work_file_id, work_id, file_format, sha256, byte_size, storage_path, source_url, source_system, retrieval_method, retrieved_at) "
                    "VALUES (1, 110, 'pdf', ?, 100, '/tmp/w110_a.pdf', 'https://example.org/a.pdf', 'openalex', 'api', '2026-01-01T00:00:00Z')",
                    ("a" * 64,),
                )
                conn.execute(
                    "INSERT INTO work_files (work_file_id, work_id, file_format, sha256, byte_size, storage_path, source_url, source_system, retrieval_method, retrieved_at) "
                    "VALUES (2, 110, 'html', ?, 120, '/tmp/w110_b.html', 'https://example.org/b.html', 'openalex', 'api', '2026-01-01T00:00:00Z')",
                    ("b" * 64,),
                )
                conn.execute(
                    "INSERT INTO work_files (work_file_id, work_id, file_format, sha256, byte_size, storage_path, source_url, source_system, retrieval_method, retrieved_at) "
                    "VALUES (3, 120, 'pdf', ?, 200, '/tmp/w120.pdf', 'https://example.org/c.pdf', 'openalex', 'api', '2026-01-01T00:00:00Z')",
                    ("c" * 64,),
                )

            repo = TextProcessingRepository(db_path)
            rows = repo.select_downloaded_targets(limit=2)
            self.assertEqual([r["id"] for r in rows], [110, 120])
            self.assertEqual(rows[0]["work_file_id"], 1)

            tuples = repo.select_downloaded_target_tuples(limit=2)
            self.assertEqual(tuples, [(110, 1, "/tmp/w110_a.pdf", "pdf"), (120, 3, "/tmp/w120.pdf", "pdf")])


class TestPackageBoundaries(unittest.TestCase):
    def test_packages_respect_strict_clean_code_layer_boundaries(self) -> None:
        root = Path(__file__).resolve().parent.parent / "packages"
        rules = {
            "academic-core": {"faculty_collector", "publication_collector", "text_processing", "research_audit"},
            "faculty-collector": {"publication_collector", "text_processing", "research_audit"},
            "publication-collector": {"faculty_collector", "text_processing", "research_audit"},
            "text-processing": {"faculty_collector", "publication_collector", "research_audit"},
            "research-audit": {"faculty_collector", "publication_collector", "text_processing"},
        }
        for pkg_dir_name, forbidden_tops in rules.items():
            pkg_src = root / pkg_dir_name / "src"
            self.assertTrue(pkg_src.exists(), f"Missing src dir for {pkg_dir_name}")
            for py_file in pkg_src.rglob("*.py"):
                tree = ast.parse(py_file.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, forbidden_tops, f"{py_file} must not import {node.module}")
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertNotIn(top, forbidden_tops, f"{py_file} must not import {alias.name}")


if __name__ == "__main__":
    unittest.main()
