"""Shared HTML parsing and persistence helpers for USP academic catalogs (JúpiterWeb and Janus)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from academic_core.text import clean_text, extract_years, to_iso_date
from lxml import etree, html

from ..config import SearchFilter
from ..models import DisciplineRecord, FacultyUpsert, HistoricalEntry
from ..repository import FacultyRepository

_ALL_SECTION_STOPS = (
    "ementa",
    "programa resumido",
    "objetivos",
    "conteúdo programático",
    "conteudo programatico",
    "programa",
    "instrumentos e critérios de avaliação",
    "instrumentos e criterios de avaliacao",
    "avaliação",
    "avaliacao",
    "método de avaliação",
    "metodo de avaliacao",
    "critério de avaliação",
    "criterio de avaliacao",
    "norma de recuperação",
    "norma de recuperacao",
    "bibliografia",
    "bibliografia básica",
    "bibliografia basica",
    "docente(s) responsável(eis)",
    "docente(s) responsavel(eis)",
    "atividades de extensão",
    "atividades de extensao",
    "objetivos de desenvolvimento sustentável (onu)",
    "créditos",
    "creditos",
)
_TAIL_STOPS = (
    "docente(s) responsável(eis)",
    "docente(s) responsavel(eis)",
    "atividades de extensão",
    "atividades de extensao",
    "objetivos de desenvolvimento sustentável (onu)",
    "créditos",
    "creditos",
)
_EVAL_STOPS = ("bibliografia", "bibliografia básica", "bibliografia basica", *_TAIL_STOPS)
_TEACHER_STOPWORDS = ("nenhum", "crédito", "carga", "aula", "trabalho", "docente", "horário", "horario", "turma")
_INVALID_PAGE_MARKERS = ("disciplina não encontrada", "disciplina nao encontrada", "não cadastrada", "nao cadastrada")


def is_valid_discipline_page(html_text: str) -> bool:
    """Return True when HTML represents an actual USP discipline detail page."""
    if not html_text or not html_text.strip():
        return False
    low = html_text.lower()
    if any(marker in low for marker in _INVALID_PAGE_MARKERS):
        return False
    return "disciplina:" in low


def _extract_section(lines: list[str], start_headers: tuple[str, ...], stop_headers: tuple[str, ...]) -> str | None:
    start_idx = next((idx + 1 for idx, line in enumerate(lines) if line.lower() in start_headers), None)
    if start_idx is None:
        return None
    collected: list[str] = []
    for line in lines[start_idx:]:
        low = line.lower()
        if low in stop_headers or low.startswith("clique"):
            break
        collected.append(line)
    return clean_text(" ".join(collected)) or None


def _match_int(pattern: str, text: str) -> int | None:
    match = re.search(pattern, text, flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def _extract_teacher_names(lines: list[str]) -> list[str]:
    teachers: list[str] = []
    for line in lines:
        cand = re.sub(r"^\d+\s*[-–]\s*", "", clean_text(line)).strip()
        if not (5 <= len(cand) <= 90) or " " not in cand:
            continue
        if any(bad in cand.lower() for bad in _TEACHER_STOPWORDS):
            continue
        if re.match(r"^[A-Za-zÀ-ÿ\s.\-']+$", cand):
            teachers.append(cand)
    return list(dict.fromkeys(teachers))


def parse_usp_discipline_page(
    html_text: str,
    code: str,
    version: str,
    url: str,
    *,
    level: str = "graduacao",
) -> tuple[DisciplineRecord, list[str]]:
    """Parse a JúpiterWeb or Janus discipline page into a `DisciplineRecord` and teacher names."""
    tree = html.fromstring(html_text)
    for node in tree.xpath("//script | //style"):
        if (parent := node.getparent()) is not None:
            parent.remove(node)

    lines = [cleaned for raw in tree.text_content().splitlines() if (cleaned := clean_text(raw))]
    full_text = "\n".join(lines)

    raw_name: str | None = None
    name_en: str | None = None
    for idx, line in enumerate(lines):
        if line.startswith("Disciplina:"):
            raw_name = clean_text(line.removeprefix("Disciplina:"))
            if idx + 1 < len(lines) and not lines[idx + 1].startswith("Créditos"):
                name_en = lines[idx + 1]
            break

    discipline_type: str | None = None
    if match := re.search(r"Tipo:\s*\n?([^\n]+)", full_text, flags=re.IGNORECASE):
        candidate = clean_text(match.group(1))
        if candidate and not candidate.lower().startswith("ativa"):
            discipline_type = candidate

    ativacao = m.group(1) if (m := re.search(r"Ativa[çc][ãa]o:\s*(\d{2}/\d{2}/\d{4})", full_text)) else None
    desativacao = m.group(1) if (m := re.search(r"Desativa[çc][ãa]o:\s*(\d{2}/\d{2}/\d{4})", full_text)) else None

    teachers: list[str] = []
    block_match = re.search(
        r"Docente\(s\)\s+Respons[áa]vel\(eis\)(.*?)(?:Objetivos|Programa Resumido|Programa|Avalia[çc][ãa]o|Bibliografia|Clique|$)",
        full_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if block_match:
        teachers = _extract_teacher_names(block_match.group(1).splitlines())

    credits_lec = _match_int(r"Cr[ée]ditos\s+Aula:\s*(\d+)", full_text)
    if credits_lec is None:
        credits_lec = _match_int(r"Cr[ée]ditos:\s*(\d+)", full_text)

    record = DisciplineRecord(
        code=code,
        version=version,
        level=level,
        source_url=url,
        raw_name=raw_name,
        name_en=name_en,
        credits_lecture=credits_lec,
        credits_work=_match_int(r"Cr[ée]ditos\s+Trabalho:\s*(\d+)", full_text),
        total_hours=_match_int(r"Carga\s+Hor[áa]ria\s+Total:\s*(\d+)", full_text),
        discipline_type=discipline_type,
        activated_date=ativacao,
        deactivated_date=desativacao,
        objectives=_extract_section(lines, ("objetivos",), _ALL_SECTION_STOPS),
        summary_program=_extract_section(lines, ("ementa", "programa resumido"), _ALL_SECTION_STOPS),
        program=_extract_section(lines, ("conteúdo programático", "conteudo programatico", "programa"), _ALL_SECTION_STOPS),
        evaluation=_extract_section(
            lines,
            ("instrumentos e critérios de avaliação", "instrumentos e criterios de avaliacao", "avaliação", "avaliacao"),
            _EVAL_STOPS,
        ),
        bibliography=_extract_section(lines, ("bibliografia", "bibliografia básica", "bibliografia basica"), _TAIL_STOPS),
    )
    return record, teachers


def parse_usp_turma_page(html_text: str) -> list[dict[str, Any]]:
    """Parse JúpiterWeb or Janus turma offering HTML into dicts with turma code, dates, and teachers."""
    if not html_text or not html_text.strip():
        return []
    try:
        tree = html.fromstring(html_text)
    except (etree.ParserError, ValueError):
        return []

    for node in tree.xpath("//script | //style"):
        if (parent := node.getparent()) is not None:
            parent.remove(node)

    lines = [cleaned for raw in tree.text_content().splitlines() if (cleaned := clean_text(raw))]
    full_text = "\n".join(lines)
    chunks = re.split(r"(?=C[óo]digo\s+da\s+Turma\s*:)", full_text, flags=re.IGNORECASE)

    offerings: list[dict[str, Any]] = []
    for chunk in chunks:
        code_m = re.search(r"C[óo]digo\s+da\s+Turma\s*:\s*([A-Za-z0-9\-]+)", chunk, flags=re.IGNORECASE)
        if not code_m:
            continue
        turma_code = code_m.group(1)
        start_m = re.search(r"In[íi]cio\s*:\s*(\d{2}/\d{2}/\d{4})", chunk, flags=re.IGNORECASE)
        end_m = re.search(r"Fim\s*:\s*(\d{2}/\d{2}/\d{4})", chunk, flags=re.IGNORECASE)
        teacher_block = re.search(
            r"Docente\(s\)(.*?)(?:Vagas|Observa[çc][õo]es|C[óo]digo\s+da\s+Turma|$)",
            chunk,
            flags=re.IGNORECASE | re.DOTALL,
        )
        teachers = _extract_teacher_names(teacher_block.group(1).splitlines()) if teacher_block else []
        if teachers:
            offerings.append(
                {
                    "turma_code": turma_code,
                    "start_date": to_iso_date(start_m.group(1)) if start_m else None,
                    "end_date": to_iso_date(end_m.group(1)) if end_m else None,
                    "teachers": teachers,
                }
            )
    return offerings


def persist_usp_discipline_teachers(
    repo: FacultyRepository,
    search: SearchFilter,
    *,
    record: DisciplineRecord,
    teachers: list[str],
    source_name: str,
    record_type: str,
    role_prefix: str,
) -> int:
    """Persist a USP discipline version and link responsible teachers into `faculty` and `historical_records`."""
    repo.upsert_discipline(record)
    start_yr = (extract_years(record.activated_date) or [None])[0]
    end_yr = (extract_years(record.deactivated_date) or [None])[0]
    if start_yr is not None and end_yr is None:
        end_yr = max(start_yr, date.today().year)

    version_suffix = f" (v{record.version})" if record.version else ""
    links_saved = 0
    for teacher_name in teachers:
        if not search.matches_name(teacher_name):
            continue
        fid = repo.upsert_faculty(
            FacultyUpsert(
                full_name=teacher_name,
                unidade=search.unidade_sigla,
                departamento=search.departamento_nome,
                seen_year=start_yr,
            )
        )
        repo.add_historical_record(
            HistoricalEntry(
                faculty_id=fid,
                source_name=source_name,
                source_url=record.source_url,
                record_type=record_type,
                role_or_title=f"{role_prefix} {record.code}{version_suffix}",
                period_label=f"{record.activated_date or '?'} - {record.deactivated_date or 'Atual'}",
                start_year=start_yr,
                end_year=end_yr,
            )
        )
        links_saved += 1
    return links_saved


def persist_usp_turma_offerings(
    repo: FacultyRepository,
    search: SearchFilter,
    *,
    code: str,
    offerings: list[dict[str, Any]],
    source_name: str,
    source_url: str,
    record_type: str,
) -> int:
    """Persist parsed USP turma offerings into `faculty` and `historical_records`."""
    saved = 0
    for off in offerings:
        start_yr = (extract_years(off["start_date"]) or [None])[0]
        for teacher_name in off["teachers"]:
            if not search.matches_name(teacher_name):
                continue
            fid = repo.upsert_faculty(
                FacultyUpsert(
                    full_name=teacher_name,
                    unidade=search.unidade_sigla,
                    departamento=search.departamento_nome,
                    seen_year=start_yr,
                )
            )
            repo.add_historical_record(
                HistoricalEntry(
                    faculty_id=fid,
                    source_name=source_name,
                    source_url=source_url,
                    record_type=record_type,
                    role_or_title=f"Ministrante {code} (Turma {off['turma_code']})",
                    date=off["start_date"],
                    start_date=off["start_date"],
                    end_date=off["end_date"],
                )
            )
            saved += 1
    return saved
