"""Tests for faculty_collector repository, config filters, and HTML/API collectors."""

from __future__ import annotations

import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from academic_core.config import FacultyOverrides
from academic_core.db import open_sqlite
from academic_core.http import CachedResponse
from faculty_collector.collectors.fea_portal import FeaPortalCollector
from faculty_collector.collectors.janus import JanusCollector
from faculty_collector.collectors.jupiterweb import JupiterWebCollector
from faculty_collector.collectors.mentorships import MentorshipCollector
from faculty_collector.collectors.openalex import OpenAlexFacultyCollector
from faculty_collector.collectors.orcid import OrcidCollector
from faculty_collector.collectors.usp_bdpi import UspBdpiFacultyCollector
from faculty_collector.config import load_faculty_config
from faculty_collector.models import (
    DisciplineRecord,
    FacultyUpsert,
    HistoricalEntry,
    PublicationStub,
)
from faculty_collector.repository import FacultyRepository


def _resp(url: str, text: str, status: int = 200) -> CachedResponse:
    return CachedResponse(url=url, final_url=url, status_code=status, text=text, content_type="text/html", from_cache=False)


class TestFacultyRepository(unittest.TestCase):
    def test_upsert_merges_faculty_links_disciplines_and_publications(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = FacultyRepository(Path(tmp) / "fea.sqlite")

            fid1 = repo.upsert_faculty(
                FacultyUpsert(
                    full_name="Prof. Dr. Carlos Jose Azzoni",
                    departamento="Economia",
                    seen_year=2020,
                    awards_count=2,
                    display_name_alternatives=["C. J. Azzoni"],
                )
            )
            fid2 = repo.upsert_faculty(
                FacultyUpsert(
                    full_name="Carlos José Azzoni",
                    email="azzoni@usp.br",
                    seen_year=1990,
                    topics=[{"id": "https://openalex.org/T1", "display_name": "Regional Economics", "count": 5}],
                )
            )
            self.assertEqual(fid1, fid2)

            repo.add_link(fid1, "orcid", "https://orcid.org/0000-0001-0002-0003")
            repo.add_historical_record(
                HistoricalEntry(
                    faculty_id=fid1,
                    source_name="fea_portal:chefes",
                    source_url="https://fea.usp.br/chefes",
                    record_type="Chefe de Departamento",
                    period_label="1998-2002",
                )
            )
            disc_id = repo.upsert_discipline(
                DisciplineRecord(
                    code="eae0541",
                    version="1",
                    raw_name="EAE0541 - Econometria I",
                    activated_date="01/02/2010",
                    source_url="https://uspdigital.usp.br/jupiterweb/obterDisciplina?sgldis=EAE0541",
                )
            )
            self.assertIsNotNone(disc_id)

            pid1 = repo.upsert_publication(
                PublicationStub(
                    faculty_id=fid1,
                    title="Regional Inequality in Brazil",
                    external_id="https://openalex.org/W123",
                    publication_year=2024,
                    work_type="article",
                    venue="World Development",
                    language="en",
                    authors=["Carlos Azzoni"],
                )
            )
            pid2 = repo.upsert_publication(
                PublicationStub(
                    faculty_id=fid1,
                    title="Regional Inequality in Brazil",
                    external_id="https://openalex.org/W123",
                    authors=["Carlos Azzoni", "Maria Silva"],
                )
            )
            self.assertEqual(pid1, pid2)

            faculty = repo.list_faculty()
            self.assertEqual(len(faculty), 1)
            self.assertEqual(faculty[0]["full_name"], "Carlos Jose Azzoni")
            self.assertEqual(faculty[0]["first_seen_year"], 1990)
            self.assertEqual(faculty[0]["last_seen_year"], 2020)
            self.assertEqual(faculty[0]["orcid_url"], "https://orcid.org/0000-0001-0002-0003")
            self.assertEqual(faculty[0]["awards_count"], 2)
            self.assertEqual(faculty[0]["display_name_alternatives"], "C. J. Azzoni")
            self.assertEqual(faculty[0]["primary_topic"], "Regional Economics")
            self.assertEqual(faculty[0]["topics_summary"], "Regional Economics (5)")

            counts = repo.summary_counts()
            self.assertEqual(counts["disciplines"], 1)
            self.assertEqual(counts["publications"], 1)
            self.assertEqual(counts["historical_records"], 5)
            self.assertNotIn("faculty_disciplines", counts)
            self.assertNotIn("portal_transparencia_servidores", counts)
            self.assertNotIn("portal_transparencia_catalog", counts)

            with open_sqlite(repo.db_path) as conn:
                hist_rows = conn.execute(
                    "SELECT faculty_name, faculty_normalized_name, date FROM historical_records ORDER BY date"
                ).fetchall()
                pub_row = conn.execute(
                    "SELECT publication_category, fea_authors, fea_authors_normalized FROM publications WHERE id = ?",
                    (pid1,),
                ).fetchone()
            self.assertEqual([r["date"] for r in hist_rows], ["1998", "1999", "2000", "2001", "2002"])
            self.assertTrue(all(r["faculty_normalized_name"] == "carlos jose azzoni" for r in hist_rows))
            self.assertEqual(pub_row["publication_category"], "journal-article")
            self.assertEqual(pub_row["fea_authors"], "Carlos Jose Azzoni")
            self.assertEqual(pub_row["fea_authors_normalized"], "carlos jose azzoni")

    def test_upsert_deduplicates_variants_ids_and_merges_faculty_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overrides = FacultyOverrides(
                aliases={"juan herstajn moldau": "juan hersztajn moldau"},
                pins={},
            )
            repo = FacultyRepository(Path(tmp) / "dedup.sqlite", overrides=overrides)

            fid_main = repo.upsert_faculty(
                FacultyUpsert(
                    full_name="Eleutério Fernando da Silva Prado",
                    orcid_url="https://orcid.org/0000-0002-1111-2222",
                )
            )
            fid_variant = repo.upsert_faculty(FacultyUpsert(full_name="Eleutério F. da Silva Prado"))
            fid_by_orcid = repo.upsert_faculty(
                FacultyUpsert(full_name="E. F. S. Prado", orcid_url="https://orcid.org/0000-0002-1111-2222")
            )
            self.assertEqual(fid_main, fid_variant)
            self.assertEqual(fid_main, fid_by_orcid)

            fid_juan = repo.upsert_faculty(FacultyUpsert(full_name="Juan Hersztajn Moldau"))
            fid_juan_typo = repo.upsert_faculty(FacultyUpsert(full_name="Juan Herstajn Moldau"))
            self.assertEqual(fid_juan, fid_juan_typo)

            # Also verify co-authored FEA faculty resolution and explicit merge_faculty_records
            repo.upsert_publication(
                PublicationStub(
                    faculty_id=fid_main,
                    title="Joint Economic Study",
                    external_id="https://openalex.org/W777",
                    authors=["Eleutério F. da Silva Prado", "Juan Hersztajn Moldau", "External Coauthor"],
                )
            )
            with open_sqlite(repo.db_path) as conn:
                pub = conn.execute("SELECT fea_authors, fea_authors_normalized FROM publications").fetchone()
            self.assertEqual(pub["fea_authors"], "Eleutério Fernando da Silva Prado; Juan Hersztajn Moldau")
            self.assertEqual(pub["fea_authors_normalized"], "eleuterio fernando da silva prado; juan hersztajn moldau")

            # Explicit merge of two rows
            with open_sqlite(repo.db_path) as conn:
                cur = conn.execute(
                    "INSERT INTO faculty (normalized_name, full_name, updated_at) VALUES ('dup name', 'Dup Name', '2026-01-01T00:00:00Z')"
                )
                dup_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO historical_records (faculty_id, faculty_name, source_name, source_url, record_type, date) VALUES (?, 'Dup Name', 'src', 'u', 't', '2020')",
                    (dup_id,),
                )
            repo.merge_faculty_records(dup_id, fid_main)
            with open_sqlite(repo.db_path) as conn:
                self.assertIsNone(conn.execute("SELECT id FROM faculty WHERE id = ?", (dup_id,)).fetchone())
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM historical_records WHERE faculty_id = ?", (fid_main,)).fetchone()[0],
                    1,
                )


class TestFacultyCollectors(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        root_cfg = Path(__file__).resolve().parent.parent / "config.toml"
        self.cfg = load_faculty_config(root_cfg, ensure_dirs=False)
        self.cfg.paths.database = self.tmp_dir / "test.sqlite"
        self.repo = FacultyRepository(self.cfg.paths.database)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fea_portal_parses_person_and_head_cards(self) -> None:
        person_html = """
        <div class="fea-person-card">
          <div class="fea-person-name"><a href="/pessoas/docente/ana">Profa. Dra. Ana Costa</a></div>
          <p>Titulação: Livre-Docente</p>
          <p>Departamento: Economia</p>
          <a href="mailto:ana@usp.br">Email</a>
          <a href="http://lattes.cnpq.br/1234567890123456">Lattes</a>
        </div>
        """
        head_html = """
        <article class="fea-head-card">
          <span class="fea-head-card__department">Economia</span>
          <div class="fea-head-card__name">João Pereira</div>
          <div class="fea-head-card__mandate">Mandato 2018 - 2022</div>
          <div class="fea-head-card__vice">Vice-chefia: Maria Souza</div>
        </article>
        """
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, head_html if "chefes" in url else person_html)

        self.cfg.sources["fea_portal"] = {
            "base_url": "https://fea.usp.br",
            "endpoints_departamento": [
                {"key": "corpo_docente", "path": "/economia/pessoas/corpo-docente", "categoria": "Docente Ativo"},
                {"key": "chefes_historicos", "path": "/economia/historia-do-departamento/chefes", "categoria": "Chefe Histórico"},
            ],
            "endpoints_unidade": [],
        }

        collector = FeaPortalCollector(self.cfg, client, self.repo)
        dir_stats = collector.collect_faculty_directory()
        self.assertEqual(dir_stats, {"corpo_docente": 1})
        self.assertEqual({row["full_name"] for row in self.repo.list_faculty()}, {"Ana Costa"})
        with open_sqlite(self.repo.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM historical_records").fetchone()[0], 0)

        head_stats = collector.collect_leadership_history()
        self.assertEqual(head_stats, {"chefes_historicos": 2})
        names = {row["full_name"] for row in self.repo.list_faculty()}
        self.assertEqual(names, {"Ana Costa", "João Pereira", "Maria Souza"})

        with open_sqlite(self.repo.db_path) as conn:
            rows = conn.execute(
                "SELECT faculty_name, source_name, date FROM historical_records ORDER BY faculty_name, date"
            ).fetchall()
        self.assertEqual(len(rows), 10)  # 2 heads * 5 years (2018..2022)
        self.assertFalse(any(r["source_name"] == "fea_portal:corpo_docente" or r["date"] == "" for r in rows))
        self.assertEqual({r["faculty_name"] for r in rows}, {"João Pereira", "Maria Souza"})
        self.assertEqual({r["date"] for r in rows}, {"2018", "2019", "2020", "2021", "2022"})

    def test_fea_portal_filters_unit_emeritos_by_profile_url_department(self) -> None:
        unit_html = """
        <div class="fea-person-card">
          <div class="fea-person-name"><a href="/economia/pessoas/professores-emeritos/alice-canabrava">Alice Piffer Canabrava</a></div>
        </div>
        <div class="fea-person-card">
          <div class="fea-person-name"><a href="/administracao/pessoas/professores-s/adalberto-fischmann">Adalberto Americo Fischmann</a></div>
        </div>
        <div class="fea-person-card">
          <div class="fea-person-name"><a href="/contabilidade-e-atuaria/pessoas/professores-s/armando-catelli">Armando Catelli</a></div>
        </div>
        <div class="fea-person-card">
          <div class="fea-person-name"><a href="/fea/pessoas/professores-emeritos/eliseu-martins">Eliseu Martins</a></div>
        </div>
        """
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, unit_html)

        self.cfg.sources["fea_portal"] = {
            "base_url": "https://fea.usp.br",
            "endpoints_departamento": [],
            "endpoints_unidade": [
                {"key": "fea_emeritos", "path": "/fea/pessoas/professores-emeritos", "categoria": "Professor Emérito"},
            ],
        }

        stats = FeaPortalCollector(self.cfg, client, self.repo).collect_faculty_directory()
        self.assertEqual(stats, {"fea_emeritos": 1})
        rows = self.repo.list_faculty()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["full_name"], "Alice Piffer Canabrava")
        self.assertEqual(rows[0]["departamento"], "Economia")

    def test_jupiterweb_parses_versions_extinct_codes_and_turmas(self) -> None:
        list_html = '<a href="obterDisciplina?sgldis=EAE0101&verdis=3">EAE0101</a>'
        detail_v1 = """
        <html><body>
        Disciplina: EAE0101 - Introdução à Economia
        Créditos Aula: 4
        Ativação: 01/01/2008
        Desativação: 31/12/2010
        Docente(s) Responsável(eis)
        12345 - Ana Costa
        Bibliografia
        Mankiw
        </body></html>
        """
        detail_v2 = """
        <html><body>
        Disciplina: EAE0101 - Introdução à Economia
        Créditos Aula: 4
        Ativação: 01/01/2011
        Desativação: 31/12/2014
        Docente(s) Responsável(eis)
        12345 - Ana Costa
        Bibliografia
        Mankiw
        </body></html>
        """
        detail_v3 = """
        <html><body>
        Disciplina: EAE0101 - Introdução à Economia
        Introduction to Economics
        Créditos Aula: 4
        Créditos Trabalho: 0
        Carga Horária Total: 60
        Ativação: 01/01/2015
        Objetivos
        Apresentar conceitos básicos.
        Docente(s) Responsável(eis)
        12345 - Ana Costa
        67890 - Pedro Lima
        Bibliografia
        Mankiw
        </body></html>
        """
        detail_extinct = """
        <html><body>
        Disciplina: EAE0999 - História Econômica Antiga
        Créditos Aula: 4
        Ativação: 01/01/1995
        Desativação: 31/12/2000
        Docente(s) Responsável(eis)
        99999 - Carlos Silva
        Bibliografia
        Furtado
        </body></html>
        """
        turma_html = """
        <html><body>
        Código da Turma: 2024101
        Início: 26/02/2024
        Fim: 29/06/2024
        Docente(s)
        Maria Souza
        </body></html>
        """
        self.cfg.sources["jupiterweb"]["extra_codes"] = ["EAE0999"]
        called_urls: list[str] = []

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            called_urls.append(url)
            if "obterTurma" in url:
                return _resp(url, turma_html)
            if "obterDisciplina" in url:
                if "sgldis=EAE0999" in url:
                    return _resp(url, detail_extinct if "verdis=1" in url else "<html><body>Disciplina não encontrada</body></html>")
                if "verdis=1" in url:
                    return _resp(url, detail_v1)
                if "verdis=2" in url:
                    return _resp(url, detail_v2)
                return _resp(url, detail_v3)
            return _resp(url, list_html)

        client = MagicMock()
        client.get.side_effect = fake_get

        stats = JupiterWebCollector(self.cfg, client, self.repo).collect()
        self.assertFalse(any("web.archive.org" in u or "fea.usp.br" in u for u in called_urls))
        self.assertEqual(stats["versions_saved"], 4)
        self.assertEqual(stats["extinct_codes_found"], 1)
        self.assertEqual(stats["turma_assignments_saved"], 1)
        self.assertEqual(self.repo.summary_counts()["disciplines"], 4)

        with open_sqlite(self.repo.db_path) as conn:
            disc_rows = conn.execute("SELECT code, version, level FROM disciplines ORDER BY code, version").fetchall()
            turma_rows = conn.execute(
                "SELECT faculty_name, date, role_or_title FROM historical_records WHERE source_name = 'jupiterweb:turmas'"
            ).fetchall()

        self.assertEqual(
            [(r["code"], r["version"], r["level"]) for r in disc_rows],
            [
                ("EAE0101", "1", "graduacao"),
                ("EAE0101", "2", "graduacao"),
                ("EAE0101", "3", "graduacao"),
                ("EAE0999", "1", "graduacao"),
            ],
        )
        self.assertEqual(len(turma_rows), 1)
        self.assertEqual(turma_rows[0]["faculty_name"], "Maria Souza")
        self.assertEqual(turma_rows[0]["date"], "2024-02-26")

    def test_janus_collector_parses_postgrad_versions_and_teachers(self) -> None:
        self.cfg.sources["janus"] = {
            "base_url": "https://uspdigital.usp.br/janus",
            "catalog_url": "https://uspdigital.usp.br/janus/catalogoDisciplinasInicial",
            "offerings_url": "https://uspdigital.usp.br/janus/disciplinasOferecidasInicial",
            "area_codes": ["12131"],
            "prefixes": ["EAE5", "EAE6", "ECO5"],
            "collect_turmas": True,
        }
        janus_list = """
        <html><body>
        <a href="DisciplinaAux?sgldis=EAE5801&verdis=2">EAE5801 - Econometria Avançada</a>
        <a href="DisciplinaAux?sgldis=ECO5001&verdis=1">ECO5001 - Economia das Instituições</a>
        </body></html>
        """
        janus_v1 = """
        <html><body>
        Disciplina: EAE5801 - Econometria Avançada
        Créditos: 8
        Ativação: 01/03/2018
        Desativação: 01/03/2021
        Docente(s) Responsável(eis)
        11111 - Ana Costa
        Bibliografia
        Wooldridge
        </body></html>
        """
        janus_v2 = """
        <html><body>
        Disciplina: EAE5801 - Econometria Avançada II
        Créditos: 8
        Ativação: 02/03/2021
        Docente(s) Responsável(eis)
        11111 - Ana Costa
        Bibliografia
        Hansen
        </body></html>
        """
        janus_eco = """
        <html><body>
        Disciplina: ECO5001 - Economia das Instituições
        Créditos: 8
        Ativação: 01/03/2020
        Docente(s) Responsável(eis)
        22222 - Pedro Lima
        Bibliografia
        North
        </body></html>
        """
        janus_turma = """
        <html><body>
        Código da Turma: 2024101
        Início: 04/03/2024
        Fim: 28/06/2024
        Docente(s)
        Ana Costa
        </body></html>
        """

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if "disciplinasOferecidasInicial" in url:
                return _resp(url, janus_turma if (params or {}).get("sgldis") == "EAE5801" else "")
            if "sgldis=ECO5001" in url:
                return _resp(url, janus_eco)
            if "verdis=1" in url:
                return _resp(url, janus_v1)
            if "verdis=2" in url:
                return _resp(url, janus_v2)
            return _resp(url, janus_list)

        client = MagicMock()
        client.get.side_effect = fake_get

        stats = JanusCollector(self.cfg, client, self.repo).collect()
        self.assertEqual(stats["disciplines_found"], 2)
        self.assertEqual(stats["versions_saved"], 3)
        self.assertGreaterEqual(stats["teacher_links"], 3)
        self.assertEqual(stats["turma_assignments_saved"], 1)

        with open_sqlite(self.repo.db_path) as conn:
            disc_rows = conn.execute(
                "SELECT code, version, level FROM disciplines WHERE level = 'pos_graduacao' ORDER BY code, version"
            ).fetchall()
            hist_cnt = conn.execute(
                "SELECT COUNT(*) FROM historical_records WHERE source_name = 'janus'"
            ).fetchone()[0]
            turma_rows = conn.execute(
                "SELECT faculty_name, record_type, date FROM historical_records WHERE source_name = 'janus:turmas'"
            ).fetchall()

        self.assertEqual(
            [(r["code"], r["version"], r["level"]) for r in disc_rows],
            [
                ("EAE5801", "1", "pos_graduacao"),
                ("EAE5801", "2", "pos_graduacao"),
                ("ECO5001", "1", "pos_graduacao"),
            ],
        )
        self.assertGreaterEqual(hist_cnt, 5)
        self.assertEqual(len(turma_rows), 1)
        self.assertEqual(turma_rows[0]["faculty_name"], "Ana Costa")
        self.assertEqual(turma_rows[0]["record_type"], "Docente Ministrante Pós-Graduação")
        self.assertEqual(turma_rows[0]["date"], "2024-03-04")

    def test_openalex_collector_handles_invalid_json_gracefully_and_imports_works(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", orcid_url="https://orcid.org/0000-0001-1111-2222"))

        author_payload = {
            "results": [
                {
                    "id": "https://openalex.org/A1",
                    "display_name": "Ana Costa",
                    "works_count": 5,
                    "cited_by_count": 14,
                    "awards_count": 3,
                    "display_name_alternatives": ["A. Costa", "Ana M. Costa"],
                    "topics": [
                        {
                            "id": "https://openalex.org/T1",
                            "display_name": "Monetary Policy",
                            "count": 12,
                            "subfield": {"display_name": "Economics"},
                            "field": {"display_name": "Economics, Econometrics and Finance"},
                            "domain": {"display_name": "Social Sciences"},
                        }
                    ],
                    "last_known_institutions": [{"ror": "https://ror.org/036rp1748", "display_name": "USP"}],
                    "counts_by_year": [
                        {"year": 2023, "works_count": 2, "oa_works_count": 1, "cited_by_count": 4},
                        {"year": 2024, "works_count": 3, "oa_works_count": 2, "cited_by_count": 10},
                    ],
                }
            ]
        }
        works_payload = {
            "meta": {"count": 1},
            "results": [
                {
                    "id": "https://openalex.org/W999",
                    "display_name": "Monetary Policy in Brazil",
                    "publication_year": 2024,
                    "publication_date": "2024-05-01",
                    "type": "article",
                    "language": "en",
                    "doi": "https://doi.org/10.1000/test",
                    "primary_location": {"source": {"display_name": "Journal of Economics"}},
                    "authorships": [{"author": {"display_name": "Ana Costa"}}],
                }
            ],
        }

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if url.endswith("/authors") and params and "filter" in params:
                return _resp(url, "not-valid-json")  # exercises bug fix on ORCID JSON decode
            if url.endswith("/authors"):
                return _resp(url, json.dumps(author_payload))
            return _resp(url, json.dumps(works_payload))

        client = MagicMock()
        client.get.side_effect = fake_get

        collector = OpenAlexFacultyCollector(self.cfg, client, self.repo)
        profile_stats = collector.collect_author_profiles()
        pub_stats = collector.collect_publications()
        self.assertEqual(profile_stats["authors_matched"], 1)
        self.assertEqual(profile_stats["yearly_counts_saved"], 2)
        self.assertEqual(pub_stats["publications_collected"], 1)

        faculty = self.repo.list_faculty()
        self.assertEqual(faculty[0]["awards_count"], 3)
        self.assertEqual(faculty[0]["display_name_alternatives"], "A. Costa; Ana M. Costa")
        self.assertEqual(faculty[0]["primary_topic"], "Monetary Policy")
        self.assertEqual(faculty[0]["primary_field"], "Economics, Econometrics and Finance")
        self.assertEqual(faculty[0]["topics_summary"], "Monetary Policy (12)")

        with open_sqlite(self.repo.db_path) as conn:
            hist_rows = conn.execute(
                """
                SELECT date, works_count, oa_works_count, cited_by_count
                FROM historical_records
                WHERE source_name = 'openalex'
                ORDER BY date
                """
            ).fetchall()
        self.assertEqual(
            [(r["date"], r["works_count"], r["oa_works_count"], r["cited_by_count"]) for r in hist_rows],
            [("2023", 2, 1, 4), ("2024", 3, 2, 10)],
        )

    def test_openalex_collector_matches_shortened_name_with_usp_and_economics_score_and_pins(self) -> None:
        overrides = FacultyOverrides(aliases={}, pins={"david daniel turchick rubin": {"openalex_id": "A50999"}})
        repo = FacultyRepository(self.cfg.paths.database, overrides=overrides)
        repo.upsert_faculty(FacultyUpsert(full_name="Danilo Camargo Igliori"))
        repo.upsert_faculty(FacultyUpsert(full_name="David Daniel Turchick Rubin"))

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if url.endswith("/authors/A50999"):
                return _resp(
                    url,
                    json.dumps(
                        {
                            "id": "https://openalex.org/A50999",
                            "display_name": "David Turchick",
                            "works_count": 4,
                            "cited_by_count": 20,
                            "counts_by_year": [],
                        }
                    ),
                )
            if url.endswith("/authors") and params and params.get("search") == "Danilo Igliori":
                return _resp(
                    url,
                    json.dumps(
                        {
                            "results": [
                                {
                                    "id": "https://openalex.org/A200",
                                    "display_name": "Danilo Igliori",
                                    "display_name_alternatives": ["Danilo C. Igliori"],
                                    "works_count": 15,
                                    "cited_by_count": 100,
                                    "last_known_institutions": [{"ror": "https://ror.org/036rp1748", "display_name": "USP"}],
                                    "topics": [{"display_name": "Urban Economics", "field": {"display_name": "Economics, Econometrics and Finance"}}],
                                    "counts_by_year": [],
                                }
                            ]
                        }
                    ),
                )
            if url.endswith("/authors"):
                return _resp(url, json.dumps({"results": []}))
            return _resp(url, json.dumps({"meta": {"count": 0}, "results": []}))

        client = MagicMock()
        client.get.side_effect = fake_get
        stats = OpenAlexFacultyCollector(self.cfg, client, repo).collect_author_profiles()
        self.assertEqual(stats["authors_matched"], 2)
        by_name = {r["normalized_name"]: r for r in repo.list_faculty()}
        self.assertEqual(by_name["danilo camargo igliori"]["openalex_id"], "A200")
        self.assertGreaterEqual(by_name["danilo camargo igliori"]["consistency_score"], 0.7)
        self.assertEqual(by_name["david daniel turchick rubin"]["openalex_id"], "A50999")
        self.assertGreaterEqual(by_name["david daniel turchick rubin"]["consistency_score"], 0.8)

    def test_openalex_collector_rejects_non_economics_homonym_without_pin(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Carlos Eduardo"))
        robotics_payload = {
            "results": [
                {
                    "id": "https://openalex.org/A777",
                    "display_name": "Carlos Eduardo",
                    "last_known_institutions": [{"ror": "https://ror.org/036rp1748", "display_name": "USP"}],
                    "topics": [{"display_name": "Soft Robotics", "field": {"display_name": "Engineering"}}],
                    "counts_by_year": [],
                }
            ]
        }
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, json.dumps(robotics_payload))
        stats = OpenAlexFacultyCollector(self.cfg, client, self.repo).collect_author_profiles()
        self.assertEqual(stats["authors_matched"], 0)
        self.assertEqual(stats["authors_unmatched"], 1)
        fac = self.repo.list_faculty()[0]
        self.assertIsNone(fac["openalex_id"])
        self.assertEqual(fac["consistency_score"], 0.0)

    def test_openalex_separates_author_profiles_and_publications(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", seen_year=2024))
        author_payload = {
            "results": [
                {
                    "id": "https://openalex.org/A100",
                    "display_name": "Ana Costa",
                    "works_count": 5,
                    "cited_by_count": 12,
                    "last_known_institutions": [{"ror": "https://ror.org/036rp1748", "display_name": "USP"}],
                    "topics": [{"display_name": "Econometrics", "field": {"display_name": "Economics, Econometrics and Finance"}}],
                    "counts_by_year": [{"year": 2024, "works_count": 2, "oa_works_count": 1, "cited_by_count": 5}],
                }
            ]
        }
        works_payload = {
            "meta": {"count": 1},
            "results": [
                {
                    "id": "https://openalex.org/W200",
                    "display_name": "Macroeconomic Shocks in Brazil",
                    "publication_year": 2024,
                    "type": "article",
                    "doi": "https://doi.org/10.1000/macro",
                    "primary_location": {"source": {"display_name": "Econometrica"}},
                    "authorships": [{"author": {"display_name": "Ana Costa"}}],
                }
            ],
        }

        def fake_get(url: str, **_: object) -> CachedResponse:
            if "/works" in url:
                return _resp(url, json.dumps(works_payload))
            return _resp(url, json.dumps(author_payload))

        client = MagicMock()
        client.get.side_effect = fake_get
        collector = OpenAlexFacultyCollector(self.cfg, client, self.repo)

        profile_stats = collector.collect_author_profiles()
        self.assertEqual(profile_stats["authors_matched"], 1)
        self.assertEqual(profile_stats["yearly_counts_saved"], 1)
        self.assertEqual(self.repo.summary_counts()["publications"], 0)
        self.assertEqual(self.repo.list_faculty()[0]["openalex_id"], "A100")

        pub_stats = collector.collect_publications()
        self.assertEqual(pub_stats["authors_with_openalex"], 1)
        self.assertEqual(pub_stats["publications_collected"], 1)
        self.assertEqual(self.repo.summary_counts()["publications"], 1)

    def test_collectors_have_no_cross_source_imports(self) -> None:
        collectors_dir = Path(__file__).resolve().parent.parent / "packages" / "faculty-collector" / "src" / "faculty_collector" / "collectors"
        source_modules = ("fea_portal", "jupiterweb", "janus", "orcid", "openalex", "usp_bdpi", "mentorships")
        for mod_name in source_modules:
            tree = ast.parse((collectors_dir / f"{mod_name}.py").read_text(encoding="utf-8"))
            forbidden = {other for other in source_modules if other != mod_name}
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    leaf = node.module.split(".")[-1]
                    self.assertNotIn(leaf, forbidden, f"{mod_name}.py must not import {node.module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        leaf = alias.name.split(".")[-1]
                        self.assertNotIn(leaf, forbidden, f"{mod_name}.py must not import {alias.name}")

    def test_orcid_collector_matches_usp_variants_rejects_other_units_and_extracts_links(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="David Daniel Turchick Rubin"))
        self.repo.upsert_faculty(FacultyUpsert(full_name="Sérgio Pinheiro Almeida"))

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if "expanded-search" in url:
                query = (params or {}).get("q", "")
                if "family-name:Turchick" in query:
                    return _resp(
                        url,
                        json.dumps(
                            {
                                "expanded-result": [
                                    {
                                        "orcid-id": "0000-0003-3879-5630",
                                        "given-names": "David",
                                        "family-names": "Turchick",
                                        "institution-name": ["Universidade de São Paulo Departamento de Economia"],
                                    }
                                ]
                            }
                        ),
                    )
                if "family-name:Almeida" in query:
                    return _resp(
                        url,
                        json.dumps(
                            {
                                "expanded-result": [
                                    {
                                        "orcid-id": "0000-0001-6366-1816",
                                        "given-names": "Sérgio",
                                        "family-names": "Almeida",
                                        "institution-name": ["Universidade de São Paulo Escola Politécnica"],
                                    }
                                ]
                            }
                        ),
                    )
                return _resp(url, json.dumps({"expanded-result": []}))
            if "0000-0003-3879-5630/person" in url:
                return _resp(
                    url,
                    json.dumps(
                        {
                            "researcher-urls": {
                                "researcher-url": [
                                    {"url-name": "Google Scholar", "url": {"value": "https://scholar.google.com/citations?user=dturchick"}},
                                    {"url-name": "RePEc", "url": {"value": "https://ideas.repec.org/f/ptu123.html"}},
                                ]
                            }
                        }
                    ),
                )
            return _resp(url, "{}")

        client = MagicMock()
        client.get.side_effect = fake_get

        stats = OrcidCollector(self.cfg, client, self.repo).collect_identities()
        self.assertEqual(stats["orcid_matched"], 1)
        self.assertEqual(stats["person_links_saved"], 2)

        by_name = {row["normalized_name"]: row for row in self.repo.list_faculty()}
        david = by_name["david daniel turchick rubin"]
        self.assertEqual(david["orcid_url"], "https://orcid.org/0000-0003-3879-5630")
        self.assertEqual(david["google_scholar_url"], "https://scholar.google.com/citations?user=dturchick")
        self.assertEqual(david["repec_url"], "https://ideas.repec.org/f/ptu123.html")

        sergio = by_name["sergio pinheiro almeida"]
        self.assertIsNone(sergio["orcid_url"])

    def test_openalex_collector_sends_api_key_when_configured(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", seen_year=2024))
        self.cfg.sources["openalex"]["api_key"] = "test-oa-key"
        seen_params: list[dict[str, str]] = []

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if params:
                seen_params.append(dict(params))
            return _resp(url, json.dumps({"results": []}))

        client = MagicMock()
        client.get.side_effect = fake_get
        OpenAlexFacultyCollector(self.cfg, client, self.repo).collect_author_profiles()
        self.assertTrue(seen_params)
        self.assertTrue(all(p.get("api_key") == "test-oa-key" for p in seen_params))

    def test_openalex_rate_limit_stops_cleanly_without_writing_unmatched(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", consistency_score=0.9))
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, '{"error": "rate limit"}', status=429)

        stats = OpenAlexFacultyCollector(self.cfg, client, self.repo).collect_author_profiles()
        self.assertTrue(stats["rate_limited"])
        self.assertEqual(stats["authors_matched"], 0)
        self.assertEqual(stats["authors_unmatched"], 0)
        fac = self.repo.list_faculty()[0]
        self.assertAlmostEqual(fac["consistency_score"], 0.9)

    def test_openalex_uncapped_pagination_collects_all_works(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", openalex_id="A100", consistency_score=0.95))
        self.cfg.sources["openalex"]["max_works_per_author"] = 0
        self.cfg.sources["openalex"]["per_page"] = 1

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            page = int((params or {}).get("page", "1"))
            return _resp(
                url,
                json.dumps(
                    {
                        "meta": {"count": 2},
                        "results": [
                            {
                                "id": f"https://openalex.org/W{page}",
                                "display_name": f"Paper {page}",
                                "publication_year": 2020 - page,
                                "type": "article",
                                "authorships": [{"author": {"display_name": "Ana Costa"}}],
                            }
                        ],
                    }
                ),
            )

        client = MagicMock()
        client.get.side_effect = fake_get
        stats = OpenAlexFacultyCollector(self.cfg, client, self.repo).collect_publications()
        self.assertEqual(stats["publications_collected"], 2)
        self.assertEqual(self.repo.summary_counts()["publications"], 2)

    def test_mentorship_collector_and_student_papers_flow(self) -> None:
        mentor_id = self.repo.upsert_faculty(
            FacultyUpsert(full_name="Ana Costa", departamento="Economia", consistency_score=0.95)
        )
        mentor_adm_id = self.repo.upsert_faculty(
            FacultyUpsert(full_name="Bruno Lima", departamento="Administração", consistency_score=0.95)
        )

        teses_html = """
        <html><body>
            <div class="dadosLinha">
                <a href="https://www.teses.usp.br/teses/disponiveis/12/12138/tde-1/">Ensaios em Macroeconomia Brasileira</a>
                Autor: João Pedro Silva | Unidade: FEA | Programa: Economia | Doutorado | 2019
            </div>
        </body></html>
        """
        bdta_html = """
        <html><body>
            <div class="result">
                <a href="/item/123">Análise Financeira Corporativa</a>
                Autor: Maria Oliveira. Curso: Administração. 2021.
            </div>
        </body></html>
        """
        capes_csv = (
            "NM_ENTIDADE_ENSINO;NM_PROGRAMA;NM_AREA_CONCENTRACAO;NM_ORIENTADOR;NM_DISCENTE;NM_PRODUCAO;NM_GRAU_ACADEMICO;AN_BASE;DS_RESUMO;DS_PALAVRA_CHAVE;DS_URL_TEXTO_COMPLETO\n"
            "UNIVERSIDADE DE SÃO PAULO;CONTABILIDADE E ATUÁRIA;;Ana Costa;Carlos Mendes;Contabilidade Pública no Brasil;Mestrado;1998;Resumo detalhado sobre contabilidade pública brasileira em 1998.;contabilidade;https://capes.example/1\n"
        )

        def fake_mentorship_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if "teses.usp.br" in url and (params or {}).get("orientador") == "Ana Costa":
                return _resp(url, teses_html)
            if "bdta.abcd.usp.br" in url and "Bruno Lima" in ((params or {}).get("search[]") or ""):
                return _resp(url, bdta_html)
            return _resp(url, "<html></html>")

        client = MagicMock()
        client.get.side_effect = fake_mentorship_get
        self.cfg.sources["mentorships"] = {
            "enable_teses_usp": True,
            "enable_capes": False,
            "enable_bdta_usp": True,
            "degree_levels": [],
        }
        collector = MentorshipCollector(self.cfg, client, self.repo)
        stats = collector.collect()
        self.assertEqual(stats["teses_usp_saved"], 1)
        self.assertEqual(stats["bdta_usp_saved"], 1)

        capes_saved = collector.process_capes_csv_text(capes_csv, self.repo.list_faculty())
        self.assertEqual(capes_saved, 1)

        with open_sqlite(self.repo.db_path) as conn:
            theses = conn.execute(
                """
                SELECT p.title, ml.relation_type, ml.mentor_faculty_id, ml.student_name,
                       ml.student_department, ml.degree_level, ml.defense_year, ml.consistency_score
                FROM mentorship_links ml
                JOIN publications p ON p.id = ml.publication_id
                WHERE ml.relation_type = 'student_thesis'
                ORDER BY ml.defense_year
                """
            ).fetchall()

        self.assertEqual(len(theses), 3)
        self.assertEqual(theses[0]["student_department"], "Contabilidade e Atuária")
        self.assertEqual(theses[0]["degree_level"], "mestrado")
        self.assertEqual(theses[1]["student_department"], "Economia")
        self.assertEqual(theses[1]["degree_level"], "doutorado")
        self.assertEqual(theses[1]["mentor_faculty_id"], mentor_id)
        self.assertEqual(theses[2]["student_department"], "Administração")
        self.assertEqual(theses[2]["degree_level"], "graduacao_tcc")
        self.assertEqual(theses[2]["mentor_faculty_id"], mentor_adm_id)
        self.assertTrue(all(t["consistency_score"] >= 0.8 for t in theses))

        # Test degree_levels filter on MentorshipCollector (masters only)
        self.cfg.sources["mentorships"] = {"degree_levels": ["mestrado"], "enable_teses_usp": True, "enable_capes": False, "enable_bdta_usp": True}
        filtered_stats = MentorshipCollector(self.cfg, client, self.repo).collect()
        self.assertEqual(filtered_stats["total_theses_saved"], 0)

        # Now collect subsequent papers for Economia PhD student João Pedro Silva
        def fake_student_oa_get(url: str, **_: object) -> CachedResponse:
            if "/works" in url:
                return _resp(
                    url,
                    json.dumps(
                        {
                            "meta": {"count": 2},
                            "results": [
                                {
                                    "id": "https://openalex.org/W801",
                                    "display_name": "Independent Fiscal Policy Paper",
                                    "publication_year": 2022,
                                    "type": "article",
                                    "doi": "https://doi.org/10.1000/indep",
                                    "authorships": [{"author": {"display_name": "João Pedro Silva"}}],
                                },
                                {
                                    "id": "https://openalex.org/W802",
                                    "display_name": "Joint Policy Paper with Mentor",
                                    "publication_year": 2023,
                                    "type": "article",
                                    "doi": "https://doi.org/10.1000/joint",
                                    "authorships": [
                                        {"author": {"display_name": "João Pedro Silva"}},
                                        {"author": {"display_name": "Ana Costa"}},
                                    ],
                                },
                            ],
                        }
                    ),
                )
            return _resp(
                url,
                json.dumps(
                    {
                        "results": [
                            {
                                "id": "https://openalex.org/A555",
                                "display_name": "João Pedro Silva",
                                "last_known_institutions": [{"ror": "https://ror.org/036rp1748", "display_name": "USP"}],
                                "topics": [{"display_name": "Macroeconomics", "field": {"display_name": "Economics"}}],
                                "counts_by_year": [{"year": 2022, "works_count": 1, "cited_by_count": 2}],
                            }
                        ]
                    }
                ),
            )

        oa_client = MagicMock()
        oa_client.get.side_effect = fake_student_oa_get
        st_stats = OpenAlexFacultyCollector(self.cfg, oa_client, self.repo).collect_student_papers(
            degree_levels=["doutorado"]
        )
        self.assertEqual(st_stats["students_checked"], 1)
        self.assertEqual(st_stats["students_matched"], 1)
        self.assertEqual(st_stats["student_papers_collected"], 2)

        with open_sqlite(self.repo.db_path) as conn:
            st_papers = conn.execute(
                """
                SELECT p.title, ml.relation_type, ml.student_department, ml.mentor_name, ml.is_mentor_coauthored
                FROM mentorship_links ml
                JOIN publications p ON p.id = ml.publication_id
                WHERE ml.relation_type = 'student_paper'
                ORDER BY p.title
                """
            ).fetchall()
        self.assertEqual(len(st_papers), 2)
        self.assertEqual(st_papers[0]["title"], "Independent Fiscal Policy Paper")
        self.assertEqual(st_papers[0]["is_mentor_coauthored"], 0)
        self.assertEqual(st_papers[0]["student_department"], "Economia")
        self.assertEqual(st_papers[1]["title"], "Joint Policy Paper with Mentor")
        self.assertEqual(st_papers[1]["is_mentor_coauthored"], 1)

    def test_usp_bdpi_faculty_collector_saves_works(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", consistency_score=0.95))
        bdpi_html = """
        <html><body>
            <div class="result">
                <a href="/item/999">Inflação e Política Monetária no Brasil</a>
                Autor: Ana Costa. 1995.
            </div>
        </body></html>
        """
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, bdpi_html)
        stats = UspBdpiFacultyCollector(self.cfg, client, self.repo).collect()
        self.assertEqual(stats["publications_collected"], 1)
        with open_sqlite(self.repo.db_path) as conn:
            row = conn.execute("SELECT discovery_source, is_faculty_work, consistency_score FROM publications").fetchone()
        self.assertEqual(row["discovery_source"], "usp_bdpi")
        self.assertEqual(row["is_faculty_work"], 1)
        self.assertGreaterEqual(row["consistency_score"], 0.9)


if __name__ == "__main__":
    unittest.main()
