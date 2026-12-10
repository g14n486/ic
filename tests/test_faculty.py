"""Tests for faculty_collector repository, config filters, and HTML/API collectors."""

from __future__ import annotations

import ast
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from academic_core.collection_tracking import CollectionRunTracker
from academic_core.config import FacultyOverrides
from academic_core.db import open_sqlite
from academic_core.http import CachedResponse, HostCircuitBreaker, QuotaExhaustedError
from academic_core.person_resolution import PersonResolver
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
            self.assertEqual(counts["courses"], 1)
            self.assertEqual(counts["works"], 1)
            self.assertGreaterEqual(counts["person_affiliations"], 1)
            self.assertNotIn("faculty_disciplines", counts)
            self.assertNotIn("portal_transparencia_servidores", counts)
            self.assertNotIn("portal_transparencia_catalog", counts)

            with open_sqlite(repo.db_path) as conn:
                head_aff = conn.execute(
                    """
                    SELECT p.full_name AS display_name, a.role_code, a.start_date, a.end_date
                    FROM person_affiliations a
                    JOIN persons p ON p.person_id = a.person_id
                    WHERE a.role_code = 'department_head'
                    """
                ).fetchall()
                work_row = conn.execute(
                    """
                    SELECT w.work_type, GROUP_CONCAT(wc.raw_person_name, '; ') AS authors_joined
                    FROM works w
                    LEFT JOIN work_contributions wc ON wc.work_id = w.work_id AND wc.person_id IS NOT NULL AND wc.role = 'author'
                    WHERE w.work_id = ?
                    GROUP BY w.work_id
                    """,
                    (pid1,),
                ).fetchone()
            self.assertEqual(len(head_aff), 5)
            self.assertEqual([r["start_date"][:4] for r in head_aff], ["1998", "1999", "2000", "2001", "2002"])
            self.assertEqual(work_row["work_type"], "journal_article")
            self.assertEqual(work_row["authors_joined"], "Carlos Azzoni")
            self.assertGreater(faculty[0]["completeness_score"], 0.4)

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
                attributed = [
                    r["normalized_name"]
                    for r in conn.execute(
                        """
                        SELECT p.normalized_name
                        FROM work_contributions wc
                        JOIN persons p ON p.person_id = wc.person_id
                        WHERE wc.person_id IS NOT NULL AND wc.role = 'author'
                        ORDER BY wc.position
                        """
                    ).fetchall()
                ]
            self.assertEqual(attributed, ["eleuterio fernando da silva prado", "juan hersztajn moldau"])

            # Explicit merge of two normalized person entities
            with open_sqlite(repo.db_path) as conn:
                dup_id = PersonResolver().resolve_person(conn, raw_name="Dup Name", source_system="fea_portal").person_id
                assert dup_id is not None
                conn.execute(
                    "INSERT INTO person_affiliations (person_id, organization_name, role_code, source_system) VALUES (?, 'USP', 'employment', 'fea_portal')",
                    (dup_id,),
                )
            repo.merge_faculty_records(dup_id, fid_main)
            with open_sqlite(repo.db_path) as conn:
                self.assertIsNone(conn.execute("SELECT person_id FROM persons WHERE person_id = ?", (dup_id,)).fetchone())
                self.assertGreaterEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM person_affiliations WHERE person_id = ? AND role_code = 'employment'",
                        (fid_main,),
                    ).fetchone()[0],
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
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM person_affiliations WHERE role_code IN ('department_head', 'department_vice_head')"
                ).fetchone()[0],
                0,
            )

        head_stats = collector.collect_leadership_history()
        self.assertEqual(head_stats, {"chefes_historicos": 2})
        names = {row["full_name"] for row in self.repo.list_faculty()}
        self.assertEqual(names, {"Ana Costa", "João Pereira", "Maria Souza"})

        with open_sqlite(self.repo.db_path) as conn:
            rows = conn.execute(
                """
                SELECT p.full_name AS faculty_name, a.role_code, a.start_date, a.end_date
                FROM person_affiliations a
                JOIN persons p ON p.person_id = a.person_id
                WHERE a.role_code IN ('department_head', 'department_vice_head')
                ORDER BY p.full_name
                """
            ).fetchall()
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual({r["faculty_name"] for r in rows}, {"João Pereira", "Maria Souza"})
        self.assertTrue(any(r["start_date"] == "2018-01-01" for r in rows))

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

    def test_fea_portal_flags_conselho_student_representatives(self) -> None:
        conselho_html = """
        <div class="fea-person-card">
          <div class="fea-person-name"><a href="/economia/pessoas/conselho/ana">Ana Costa</a></div>
          <p>Categoria: Professor Titular</p>
        </div>
        <div class="fea-person-card">
          <div class="fea-person-name">Bruna Paz De Marchi</div>
          <p>Representação Discente de Pós-Graduação</p>
        </div>
        """
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, conselho_html)

        self.cfg.sources["fea_portal"] = {
            "base_url": "https://fea.usp.br",
            "endpoints_departamento": [
                {"key": "conselho", "path": "/{departamento_slug}/pessoas/conselho", "categoria": "Conselho do Departamento"},
            ],
            "endpoints_unidade": [],
        }

        stats = FeaPortalCollector(self.cfg, client, self.repo).collect_faculty_directory()
        self.assertEqual(stats, {"conselho": 2})
        by_name = {row["normalized_name"]: row for row in self.repo.list_faculty()}
        self.assertEqual(by_name["ana costa"]["is_student_representative"], 0)
        self.assertEqual(by_name["ana costa"]["categoria_principal"], "Conselho do Departamento")
        self.assertEqual(by_name["bruna paz de marchi"]["is_student_representative"], 1)
        self.assertEqual(by_name["bruna paz de marchi"]["categoria_principal"], "Representante Discente (Conselho)")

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
        self.assertEqual(self.repo.summary_counts()["courses"], 4)

        with open_sqlite(self.repo.db_path) as conn:
            disc_rows = conn.execute(
                """
                SELECT course_code, version_number, course_level
                FROM courses
                ORDER BY course_code, version_number
                """
            ).fetchall()
            turma_rows = conn.execute(
                """
                SELECT p.full_name AS faculty_name, co.start_date, co.offering_code
                FROM course_instructors ci
                JOIN course_offerings co ON co.course_code = ci.course_code AND co.offering_code = ci.offering_code
                JOIN persons p ON p.person_id = ci.person_id
                WHERE ci.offering_code IS NOT NULL
                """
            ).fetchall()

        self.assertEqual(
            [(r["course_code"], r["version_number"], r["course_level"]) for r in disc_rows],
            [
                ("EAE0101", 1, "undergraduate"),
                ("EAE0101", 2, "undergraduate"),
                ("EAE0101", 3, "undergraduate"),
                ("EAE0999", 1, "undergraduate"),
            ],
        )
        self.assertEqual(len(turma_rows), 1)
        self.assertEqual(turma_rows[0]["faculty_name"], "Maria Souza")
        self.assertEqual(turma_rows[0]["start_date"], "2024-02-26")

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
                """
                SELECT course_code, version_number, course_level
                FROM courses
                WHERE course_level = 'graduate'
                ORDER BY course_code, version_number
                """
            ).fetchall()
            cvi_cnt = conn.execute(
                "SELECT COUNT(*) FROM course_instructors WHERE role = 'version_responsible'"
            ).fetchone()[0]
            turma_rows = conn.execute(
                """
                SELECT p.full_name AS faculty_name, co.start_date
                FROM course_instructors ci
                JOIN course_offerings co ON co.course_code = ci.course_code AND co.offering_code = ci.offering_code
                JOIN persons p ON p.person_id = ci.person_id
                WHERE ci.offering_code IS NOT NULL
                """
            ).fetchall()

        self.assertEqual(
            [(r["course_code"], r["version_number"], r["course_level"]) for r in disc_rows],
            [
                ("EAE5801", 1, "graduate"),
                ("EAE5801", 2, "graduate"),
                ("ECO5001", 1, "graduate"),
            ],
        )
        self.assertGreaterEqual(cvi_cnt, 3)
        self.assertEqual(len(turma_rows), 1)
        self.assertEqual(turma_rows[0]["faculty_name"], "Ana Costa")
        self.assertEqual(turma_rows[0]["start_date"], "2024-03-04")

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
                    "summary_stats": {
                        "h_index": 11,
                        "i10_index": 13,
                        "2yr_mean_citedness": 2.35,
                    },
                    "affiliations": [
                        {"institution": {"display_name": "Universidade de São Paulo", "country_code": "BR"}, "years": [2020, 2024]},
                    ],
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
                    "fwci": 1.8,
                    "referenced_works_count": 25,
                    "referenced_works": ["https://openalex.org/W1", "https://openalex.org/W2"],
                    "keywords": [{"display_name": "Monetary Policy"}, {"display_name": "Brazil"}],
                    "primary_topic": {"display_name": "Central Banking"},
                    "topics": [{"display_name": "Central Banking"}],
                    "sustainable_development_goals": [{"display_name": "Decent work and economic growth"}],
                    "grants": [{"funder_display_name": "CNPq", "award_id": "123/2024"}],
                    "primary_location": {
                        "license": "cc-by",
                        "version": "publishedVersion",
                        "source": {
                            "display_name": "Journal of Economics",
                            "issn_l": "0022-0507",
                            "host_organization_name": "Elsevier",
                        },
                    },
                    "authorships": [
                        {
                            "author": {"display_name": "Ana Costa"},
                            "institutions": [{"display_name": "USP", "country_code": "BR"}],
                        }
                    ],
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
        self.assertEqual(faculty[0]["h_index"], 11)
        self.assertEqual(faculty[0]["i10_index"], 13)
        self.assertAlmostEqual(faculty[0]["two_yr_mean_citedness"], 2.35)
        self.assertEqual(faculty[0]["affiliations_summary"], "Universidade de São Paulo (BR); USP")

        with open_sqlite(self.repo.db_path) as conn:
            work_row = conn.execute(
                """
                SELECT w.work_id, w.license_url, w.oa_version, w.publisher_name,
                       w.keywords, w.primary_topic, w.topics, w.sdgs, w.referenced_works, w.grants,
                       w.reference_count, w.fwci, v.name AS venue_name, v.issn AS venue_issn
                FROM works w
                LEFT JOIN venues v ON v.venue_id = w.venue_id
                WHERE w.openalex_id = 'W999'
                """
            ).fetchone()
            ym_rows = conn.execute(
                "SELECT year, works_count, oa_works_count, cited_by_count FROM person_yearly_metrics ORDER BY year"
            ).fetchall()
        assert work_row is not None
        self.assertEqual({t.strip() for t in work_row["keywords"].split(";")}, {"Monetary Policy", "Brazil"})
        self.assertEqual(work_row["primary_topic"], "Central Banking")
        self.assertEqual(work_row["topics"], "Central Banking")
        self.assertEqual(work_row["sdgs"], "Decent work and economic growth")
        self.assertAlmostEqual(work_row["fwci"], 1.8)
        self.assertEqual(work_row["reference_count"], 25)
        self.assertEqual(sorted(t.strip() for t in work_row["referenced_works"].split(";")), ["W1", "W2"])
        self.assertEqual(work_row["grants"], "CNPq (123/2024)")
        self.assertEqual(work_row["venue_issn"], "0022-0507")
        self.assertEqual(work_row["publisher_name"], "Elsevier")
        self.assertEqual(work_row["license_url"], "cc-by")
        self.assertEqual(work_row["oa_version"], "publishedVersion")
        self.assertEqual(
            [(r["year"], r["works_count"], r["oa_works_count"], r["cited_by_count"]) for r in ym_rows],
            [(2023, 2, 1, 4), (2024, 3, 2, 10)],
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
        self.assertEqual(self.repo.summary_counts()["works"], 0)
        self.assertEqual(self.repo.list_faculty()[0]["openalex_id"], "A100")

        pub_stats = collector.collect_publications()
        self.assertEqual(pub_stats["authors_with_openalex"], 1)
        self.assertEqual(pub_stats["publications_collected"], 1)
        self.assertEqual(self.repo.summary_counts()["works"], 1)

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
            if "0000-0003-3879-5630/educations" in url:
                return _resp(
                    url,
                    json.dumps(
                        {
                            "affiliation-group": [
                                {
                                    "summaries": [
                                        {
                                            "education-summary": {
                                                "role-title": "PhD in Economics",
                                                "organization": {"name": "Harvard University"},
                                                "start-date": {"year": {"value": "2008"}},
                                                "end-date": {"year": {"value": "2012"}},
                                            }
                                        }
                                    ]
                                }
                            ]
                        }
                    ),
                )
            if "0000-0003-3879-5630/employments" in url:
                return _resp(
                    url,
                    json.dumps(
                        {
                            "affiliation-group": [
                                {
                                    "summaries": [
                                        {
                                            "employment-summary": {
                                                "role-title": "Professor",
                                                "organization": {"name": "Universidade de São Paulo"},
                                                "start-date": {"year": {"value": "2013"}},
                                            }
                                        }
                                    ]
                                }
                            ]
                        }
                    ),
                )
            if "0000-0003-3879-5630/fundings" in url:
                return _resp(
                    url,
                    json.dumps(
                        {
                            "group": [
                                {
                                    "funding-summary": [
                                        {
                                            "title": {"title": {"value": "Monetary Shocks Project"}},
                                            "organization": {"name": "FAPESP"},
                                            "start-date": {"year": {"value": "2022"}},
                                            "end-date": {"year": {"value": "2023"}},
                                        }
                                    ]
                                }
                            ]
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
        self.assertEqual(david["educations_summary"], "PhD in Economics — Harvard University (2008-2012)")
        self.assertEqual(david["employments_summary"], "Professor — Universidade de São Paulo (2013-)")
        self.assertEqual(david["fundings_summary"], "Monetary Shocks Project — FAPESP (2022-2023)")

        with open_sqlite(self.repo.db_path) as conn:
            p_row = conn.execute("SELECT educations_summary, fundings_summary FROM persons WHERE person_id = ?", (david["id"],)).fetchone()
            emp_cnt = conn.execute("SELECT COUNT(*) FROM person_affiliations WHERE person_id = ? AND role_code = 'employment'", (david["id"],)).fetchone()[0]
        self.assertEqual(
            (
                len([x for x in (p_row["educations_summary"] or "").split(";") if x.strip()]),
                emp_cnt,
                len([x for x in (p_row["fundings_summary"] or "").split(";") if x.strip()]),
            ),
            (1, 1, 1),
        )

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
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", orcid_url="https://orcid.org/0000-0001-2345-6789"))
        client = MagicMock()
        client.get.side_effect = lambda url, **_: _resp(url, '{"error": "rate limit"}', status=429)

        stats = OpenAlexFacultyCollector(self.cfg, client, self.repo).collect_author_profiles()
        self.assertTrue(stats["rate_limited"])
        self.assertEqual(stats["authors_matched"], 0)
        self.assertEqual(stats["authors_unmatched"], 0)
        fac = self.repo.list_faculty()[0]
        self.assertIsNone(fac["openalex_id"])
        self.assertEqual(fac["consistency_score"], 0.55)  # one unverified identifier: see docs/consistency_score.md §2.4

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
        self.assertEqual(self.repo.summary_counts()["works"], 2)

    def _openalex_two_page_client(self, *, second_page_status: int) -> MagicMock:
        """A client whose first works page succeeds (and promises more) and whose second page returns `second_page_status`."""

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            is_first_page = (params or {}).get("cursor", "*") == "*" and (params or {}).get("page", "1") == "1"
            if not is_first_page:
                return _resp(url, "{}", status=second_page_status)
            return _resp(
                url,
                json.dumps(
                    {
                        "meta": {"count": 2, "next_cursor": "next"},
                        "results": [
                            {
                                "id": "https://openalex.org/W1",
                                "display_name": "Recent Paper",
                                "publication_year": 2024,
                                "type": "article",
                                "authorships": [{"author": {"id": "https://openalex.org/A101", "display_name": "Ana Costa"}}],
                            }
                        ],
                    }
                ),
            )

        client = MagicMock()
        client.get.side_effect = fake_get
        return client

    def _task_outcomes(self, task_type: str) -> list[tuple[str, str | None]]:
        with open_sqlite(self.repo.db_path) as conn:
            rows = conn.execute(
                "SELECT status, reason_code FROM collection_tasks WHERE source_system = 'openalex' AND task_type = ?",
                (task_type,),
            ).fetchall()
        return [(r["status"], r["reason_code"]) for r in rows]

    def test_openalex_batched_works_failed_second_page_is_not_reported_as_collected(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", openalex_id="A101"))
        self.repo.upsert_faculty(FacultyUpsert(full_name="Bruno Lima", openalex_id="A102"))
        self.cfg.sources["openalex"]["per_page"] = 1
        tracker = CollectionRunTracker(self.repo.db_path, "faculty")
        tracker.start()

        client = self._openalex_two_page_client(second_page_status=401)
        OpenAlexFacultyCollector(self.cfg, client, self.repo, tracker=tracker).collect_publications()
        tracker.finish()

        self.assertEqual(self.repo.summary_counts()["works"], 1)  # page 1 is kept
        self.assertEqual(
            sorted(self._task_outcomes("openalex_works")),
            [("not_collected", "http_error"), ("not_collected", "http_error")],
        )

    def test_openalex_single_author_works_failed_second_page_is_not_reported_as_collected(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", openalex_id="A101"))
        self.cfg.sources["openalex"]["per_page"] = 1
        tracker = CollectionRunTracker(self.repo.db_path, "faculty")
        tracker.start()

        client = self._openalex_two_page_client(second_page_status=500)
        OpenAlexFacultyCollector(self.cfg, client, self.repo, tracker=tracker).collect_publications()
        tracker.finish()

        self.assertEqual(self._task_outcomes("openalex_works"), [("not_collected", "http_error")])

    def test_openalex_batched_works_complete_pagination_is_reported_as_collected(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", openalex_id="A101"))
        self.repo.upsert_faculty(FacultyUpsert(full_name="Bruno Lima", openalex_id="A102"))
        tracker = CollectionRunTracker(self.repo.db_path, "faculty")
        tracker.start()

        client = self._openalex_two_page_client(second_page_status=200)  # per_page=200: one short page, no 2nd request
        OpenAlexFacultyCollector(self.cfg, client, self.repo, tracker=tracker).collect_publications()
        tracker.finish()

        self.assertEqual(sorted(self._task_outcomes("openalex_works")), [("collected", None), ("collected", None)])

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
                SELECT w.title,
                       wc.person_id AS mentor_faculty_id,
                       COALESCE(w.program_name, '') AS student_department,
                       w.degree_level,
                       w.publication_date,
                       wc.match_confidence AS consistency_score
                FROM works w
                JOIN work_contributions wc ON wc.work_id = w.work_id AND wc.role = 'advisor'
                WHERE w.work_type = 'thesis'
                ORDER BY w.publication_date ASC
                """
            ).fetchall()

        self.assertEqual(len(theses), 3)
        self.assertEqual(theses[0]["student_department"].upper(), "CONTABILIDADE E ATUÁRIA")
        self.assertEqual(theses[0]["degree_level"], "masters")
        self.assertEqual(theses[1]["student_department"], "Economia")
        self.assertEqual(theses[1]["degree_level"], "doctorate")
        self.assertEqual(theses[1]["mentor_faculty_id"], mentor_id)
        self.assertEqual(theses[2]["student_department"], "Administração")
        self.assertEqual(theses[2]["degree_level"], "undergraduate_capstone")
        self.assertEqual(theses[2]["mentor_faculty_id"], mentor_adm_id)
        self.assertTrue(all(t["consistency_score"] >= 0.70 for t in theses))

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
                SELECT later.title,
                       COALESCE(vm.program_name, '') AS student_department,
                       EXISTS (
                           SELECT 1 FROM work_contributions co
                           WHERE co.work_id = later.work_id AND co.person_id = vm.advisor_person_id
                       ) AS is_mentor_coauthored
                FROM v_mentorships vm
                JOIN work_contributions swc ON swc.person_id = vm.student_person_id AND swc.work_id <> vm.thesis_work_id
                JOIN works later ON later.work_id = swc.work_id
                ORDER BY later.title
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
            row = conn.execute(
                "SELECT discovery_source, is_faculty_work, consistency_score FROM works"
            ).fetchone()
        self.assertEqual(row["discovery_source"], "usp_bdpi")
        self.assertEqual(row["is_faculty_work"], 1)
        self.assertGreaterEqual(row["consistency_score"], 0.80)

    def test_jupiterweb_obter_turma_parses_prof_a_and_multi_sessions(self) -> None:
        list_html = '<a href="obterDisciplina?sgldis=EAE0201&verdis=1">EAE0201</a>'
        detail_html = """
        <html><body>
        Disciplina: EAE0201 - Microeconomia
        Créditos Aula: 4
        <a href="obterTurma?sgldis=EAE0201">Oferecimento</a>
        </body></html>
        """
        turma_html = """
        <html><body>
        Código da Turma: 2024201 - Diurno (Presencial)
        Início: 01/08/2024 Fim: 30/11/2024
        Horário |Prof(a).|
        |seg |10:00 |11:40 |Prof(a). Maria Souza (R) |
        |qua |10:00 |11:40 |Prof(a). Maria Souza (R) |
        </body></html>
        """

        def fake_get(url: str, **_: object) -> CachedResponse:
            if "obterTurma" in url:
                return _resp(url, turma_html)
            if "obterDisciplina" in url:
                return _resp(url, detail_html)
            return _resp(url, list_html)

        client = MagicMock()
        client.get.side_effect = fake_get
        stats = JupiterWebCollector(self.cfg, client, self.repo).collect()
        self.assertEqual(stats["turma_assignments_saved"], 1)
        with open_sqlite(self.repo.db_path) as conn:
            inst = conn.execute(
                """
                SELECT p.full_name AS display_name, ci.role, co.offering_type, co.schedule_text
                FROM course_instructors ci
                JOIN course_offerings co ON co.course_code = ci.course_code AND co.offering_code = ci.offering_code
                JOIN persons p ON p.person_id = ci.person_id
                WHERE ci.offering_code IS NOT NULL
                """
            ).fetchall()
        self.assertEqual(len(inst), 1)
        self.assertEqual((inst[0]["display_name"], inst[0]["role"]), ("Maria Souza", "offering_responsible"))
        self.assertEqual(inst[0]["schedule_text"], "Seg 10:00-11:40; Qua 10:00-11:40")

    def test_openalex_batch_pipe_and_skips_student_representatives(self) -> None:
        self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", openalex_id="A101"))
        self.repo.upsert_faculty(FacultyUpsert(full_name="Bruno Lima", openalex_id="A102"))
        self.repo.upsert_faculty(
            FacultyUpsert(full_name="Aluno Conselheiro", openalex_id="A999", is_student_representative=True)
        )
        seen_filters: list[str] = []

        def fake_get(url: str, params: dict | None = None, **_: object) -> CachedResponse:
            if "/works" in url and params and "filter" in params:
                seen_filters.append(str(params["filter"]))
            return _resp(
                url,
                json.dumps(
                    {
                        "meta": {"count": 1},
                        "results": [
                            {
                                "id": "https://openalex.org/W555",
                                "display_name": "Shared FEA Study",
                                "publication_year": 2024,
                                "type": "article",
                                "authorships": [{"author": {"id": "https://openalex.org/A101", "display_name": "Ana Costa"}}],
                            }
                        ],
                    }
                ),
            )

        client = MagicMock()
        client.get.side_effect = fake_get
        stats = OpenAlexFacultyCollector(self.cfg, client, self.repo).collect_publications()
        self.assertEqual(stats["authors_with_openalex"], 2)
        self.assertEqual(len(seen_filters), 1)
        self.assertIn("A101|A102", seen_filters[0])
        self.assertNotIn("A999", seen_filters[0])

    def test_usp_bdpi_circuit_breaker_marks_remaining_not_collected(self) -> None:
        f1 = self.repo.upsert_faculty(FacultyUpsert(full_name="Ana Costa", consistency_score=0.95))
        f2 = self.repo.upsert_faculty(FacultyUpsert(full_name="Bruno Lima", consistency_score=0.95))
        f3 = self.repo.upsert_faculty(FacultyUpsert(full_name="Carlos Silva", consistency_score=0.95))

        breaker = HostCircuitBreaker(max_failures=2)
        tracker = CollectionRunTracker(self.repo.db_path, "faculty")
        tracker.start()

        def failing_get(url: str, **_: object) -> None:
            breaker.record_failure(url, "read_timeout")
            return None

        client = MagicMock()
        client.breaker = breaker
        client.get.side_effect = failing_get

        UspBdpiFacultyCollector(self.cfg, client, self.repo, tracker=tracker).collect()
        tracker.finish()
        warnings = tracker.build_end_of_run_warnings()
        self.assertEqual(warnings["total_not_collected"], 3)
        with open_sqlite(self.repo.db_path) as conn:
            rows = conn.execute(
                "SELECT subject_id, status, reason_code FROM collection_tasks WHERE source_system = 'usp_bdpi' ORDER BY subject_id"
            ).fetchall()
        self.assertEqual({r["subject_id"] for r in rows}, {f1, f2, f3})
        self.assertTrue(all(r["status"] == "not_collected" for r in rows))

    def test_list_faculty_targets_lean_projection_cache_and_invalidation(self) -> None:
        fid_fac = self.repo.upsert_faculty(
            FacultyUpsert(
                full_name="Ana Costa",
                departamento="Economia",
                orcid_url="https://orcid.org/0000-0001-0002-0003",
                openalex_id="A101",
                profile_url="https://fea.usp.br/economia/pessoas/ana-costa",
                seen_year=2020,
            )
        )
        self.repo.upsert_faculty(
            FacultyUpsert(
                full_name="Aluno Conselheiro",
                departamento="Economia",
                is_student_representative=True,
            )
        )

        targets_no_rep = self.repo.list_faculty_targets(include_student_representatives=False)
        self.assertEqual(len(targets_no_rep), 1)
        row = targets_no_rep[0]
        self.assertEqual(row["id"], fid_fac)
        self.assertEqual(row["full_name"], "Ana Costa")
        self.assertEqual(row["openalex_id"], "A101")
        self.assertEqual(row["orcid_url"], "https://orcid.org/0000-0001-0002-0003")

        # Repeated call returns cached snapshot cleanly
        self.assertEqual(self.repo.list_faculty_targets(include_student_representatives=False), targets_no_rep)
        self.assertEqual(len(self.repo.list_faculty_targets(include_student_representatives=True)), 2)

        # Mutating repository invalidates cache
        self.repo.add_link(fid_fac, "lattes", "http://lattes.cnpq.br/1234567890123456")
        updated = self.repo.list_faculty_targets(include_student_representatives=False)
        self.assertEqual(updated[0]["lattes_url"], "http://lattes.cnpq.br/1234567890123456")

    def test_stage1_collectors_concurrent_fetch_batch_write_and_cancel_on_trip(self) -> None:
        faculty_ids: list[int] = []
        for idx in range(5):
            fid = self.repo.upsert_faculty(
                FacultyUpsert(
                    full_name=f"Docente Concorrente {idx}",
                    departamento="Economia",
                    orcid_url=f"https://orcid.org/0000-0000-0000-000{idx}",
                    seen_year=2024,
                )
            )
            faculty_ids.append(fid)

        active = 0
        max_active = 0
        state_lock = threading.Lock()
        call_count = 0

        class _ConcurrentClient:
            def get(self, url: str, **kwargs):
                nonlocal active, max_active, call_count
                service = kwargs.get("service", "")
                with state_lock:
                    active += 1
                    max_active = max(max_active, active)
                    call_count += 1
                    cur = call_count
                try:
                    time.sleep(0.03)
                    if service == "orcid":
                        body = json.dumps(
                            {
                                "group": [
                                    {
                                        "work-summary": [
                                            {
                                                "title": {"title": {"value": f"ORCID Concurrent Paper {cur}"}},
                                                "publication-date": {"year": {"value": "2024"}},
                                                "type": "journal-article",
                                            }
                                        ]
                                    }
                                ]
                            }
                        )
                        return CachedResponse(
                            url=url,
                            final_url=url,
                            status_code=200,
                            text=body,
                            content_type="application/json",
                            from_cache=False,
                        )
                    if service == "usp_bdpi":
                        if "Docente Concorrente 4" in str(kwargs.get("params", {}).get("search[]", "")):
                            raise HostCircuitOpenError("usp_bdpi", url)
                        html = f"""
                        <html><body>
                        <div class="result">
                          <a href="https://repositorio.usp.br/item/123">Artigo BDPI {cur} (2024)</a>
                          <div class="authors">Docente Concorrente {cur}</div>
                        </div>
                        </body></html>
                        """
                        return _resp(url, html)
                    if service == "bdta_usp":
                        html = f"""
                        <html><body>
                        <div class="result">
                          <a href="https://bdta.abcd.usp.br/item/999">TCC Concorrente {cur}</a>
                          <p>Autor: Aluno Teste {cur}</p>
                          <p>Ano: 2024</p>
                        </div>
                        </body></html>
                        """
                        return _resp(url, html)
                    raise QuotaExhaustedError(service or "http", url)
                finally:
                    with state_lock:
                        active -= 1

        from academic_core.http import HostCircuitOpenError

        tracker = CollectionRunTracker(self.repo.db_path, "faculty")
        tracker.start()
        cfg = self.cfg
        client = _ConcurrentClient()

        orcid_col = OrcidCollector(cfg, client, self.repo, tracker=tracker)  # type: ignore[arg-type]
        orcid_summary = orcid_col.collect_works(recollect_all=True)
        self.assertGreaterEqual(max_active, 2)
        self.assertEqual(orcid_summary["publications_collected"], 5)

        max_active = 0
        bdpi_col = UspBdpiFacultyCollector(cfg, client, self.repo, tracker=tracker)  # type: ignore[arg-type]
        bdpi_summary = bdpi_col.collect(recollect_all=True)
        self.assertTrue(bdpi_summary["circuit_open"])
        self.assertGreaterEqual(max_active, 2)

        ment_col = MentorshipCollector(cfg, client, self.repo, tracker=tracker)  # type: ignore[arg-type]
        bdta_saved = ment_col._collect_bdta_usp(self.repo.list_faculty_targets(include_student_representatives=False))
        self.assertGreaterEqual(bdta_saved, 1)

        with open_sqlite(self.repo.db_path) as conn:
            tripped = conn.execute(
                "SELECT status FROM collection_tasks WHERE source_system = 'usp_bdpi' AND subject_id = ?",
                (faculty_ids[4],),
            ).fetchone()
            self.assertIsNotNone(tripped)
            self.assertEqual(tripped["status"], "not_collected")

    def test_decomposed_stores_and_facade_cohesion(self) -> None:
        from academic_core.config import FacultyOverrides
        from academic_core.person_resolution import PersonResolver
        from faculty_collector.course_store import CourseStore
        from faculty_collector.faculty_queries import FacultyQueries
        from faculty_collector.faculty_store import FacultyStore
        from faculty_collector.models import MentorshipLink
        from faculty_collector.work_store import WorkStore

        invalidations = 0

        def _bump() -> None:
            nonlocal invalidations
            invalidations += 1

        overrides = FacultyOverrides()
        resolver = PersonResolver()
        queries = FacultyQueries(self.repo.db_path, overrides)
        fstore = FacultyStore(self.repo.db_path, overrides, resolver, on_mutate=_bump)
        cstore = CourseStore(self.repo.db_path, resolver, on_mutate=_bump)
        wstore = WorkStore(self.repo.db_path, overrides, resolver, queries)

        fid = fstore.upsert_faculty(FacultyUpsert(full_name="Marina Silveira", departamento="Economia", seen_year=2023))
        self.assertGreaterEqual(fid, 1)
        self.assertGreaterEqual(invalidations, 1)

        cid = cstore.upsert_discipline(
            DisciplineRecord(
                code="EAE0501",
                version="1",
                source_url="https://uspdigital.usp.br/jupiterweb/obterDisciplina?sgldis=EAE0501",
                raw_name="Econometria I",
                credits_lecture=4,
            )
        )
        self.assertIsNotNone(cid)

        wid = wstore.upsert_publication(PublicationStub(faculty_id=fid, title="Monetary Policy Rules", publication_year=2024, doi="10.1000/mpr"))
        self.assertIsNotNone(wid)
        assert wid is not None
        mid = wstore.upsert_mentorship_link(
            MentorshipLink(
                publication_id=int(wid),
                mentor_faculty_id=fid,
                mentor_name="Marina Silveira",
                student_name="Lucas Andrade",
                degree_level="mestrado",
                defense_year=2024,
                discovery_source="teses_usp",
            )
        )
        self.assertIsNotNone(mid)

        targets = queries.list_faculty_targets(include_student_representatives=False)
        self.assertEqual([t["full_name"] for t in targets], ["Marina Silveira"])
        counts = queries.summary_counts()
        self.assertEqual(counts["persons"], 1)
        self.assertEqual(counts["works"], 1)
        self.assertEqual(counts["courses"], 1)


if __name__ == "__main__":
    unittest.main()
