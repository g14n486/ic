"""Shared HTML parsing and persistence helpers for USP academic catalogs (JúpiterWeb and Janus)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from academic_core.text import (
    clean_text,
    extract_years,
    normalize_ascii,
    strip_academic_titles,
    to_iso_date,
)
from lxml import etree, html

from ..config import SearchFilter
from ..models import CourseOfferingRecord, DisciplineRecord, FacultyUpsert, HistoricalEntry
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
_TEACHER_STOPWORDS = ("nenhum", "crédito", "carga", "aula", "trabalho", "docente", "horário", "horario", "turma", "vagas", "inscritos", "pendentes", "matriculados")
_INVALID_PAGE_MARKERS = ("disciplina não encontrada", "disciplina nao encontrada", "não cadastrada", "nao cadastrada")
_WEEKDAY_MAP = {"seg": 1, "ter": 2, "qua": 3, "qui": 4, "sex": 5, "sab": 6, "dom": 7}
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_RESP_PREFIX_RE = re.compile(r"^\(([RMC*])\)\s*", flags=re.IGNORECASE)
_RESP_SUFFIX_RE = re.compile(r"\s*\(([RMC*])\)$", flags=re.IGNORECASE)
_PROF_PREFIX_RE = re.compile(r"^Prof\(a\)\.?\s*", flags=re.IGNORECASE)
_LEADING_ID_RE = re.compile(r"^\d+\s*[-–]\s*")
_PERSON_NAME_CHARS_RE = re.compile(r"^[A-Za-zÀ-ÿ\s.\-']+$")
_XP_SCRIPT_STYLE = etree.XPath("//script | //style")
_DISC_TYPE_RE = re.compile(r"Tipo:\s*\n?([^\n]+)", flags=re.IGNORECASE)
_DISC_ACT_RE = re.compile(r"Ativa[çc][ãa]o:\s*(\d{2}/\d{2}/\d{4})")
_DISC_DEACT_RE = re.compile(r"Desativa[çc][ãa]o:\s*(\d{2}/\d{2}/\d{4})")
_DISC_TEACHER_BLOCK_RE = re.compile(
    r"Docente\(s\)\s+Respons[áa]vel\(eis\)(.*?)(?:Objetivos|Programa Resumido|Programa|Avalia[çc][ãa]o|Bibliografia|Clique|$)",
    flags=re.IGNORECASE | re.DOTALL,
)
_COD_TURMA_NL_RE = re.compile(r"C[óo]digo\s*\n\s*da\s+Turma\s*:", flags=re.IGNORECASE)
_TIPO_TURMA_NL_RE = re.compile(r"Tipo\s*\n\s*da\s+Turma\s*:", flags=re.IGNORECASE)
_COLON_NL_RE = re.compile(r":\s*\n\s*")
_TURMA_SPLIT_RE = re.compile(r"(?=C[óo]digo\s+da\s+Turma\s*:)", flags=re.IGNORECASE)
_TURMA_CODE_RE = re.compile(r"C[óo]digo\s+da\s+Turma\s*:\s*([A-Za-z0-9\-]+)", flags=re.IGNORECASE)
_TURMA_START_RE = re.compile(r"In[íi]cio\s*:\s*(\d{2}/\d{2}/\d{4})", flags=re.IGNORECASE)
_TURMA_END_RE = re.compile(r"Fim\s*:\s*(\d{2}/\d{2}/\d{4})", flags=re.IGNORECASE)
_TURMA_TYPE_RE = re.compile(r"Tipo\s+da\s+Turma\s*:\s*([^\n]+)", flags=re.IGNORECASE)
_TURMA_TEACHER_BLOCK_RE = re.compile(
    r"(?:Docente\(s\)|Prof\(a\)\.?)(.*?)(?:Vagas|Observa[çc][õo]es|C[óo]digo\s+da\s+Turma|Clique\s+para\s+consultar|$)",
    flags=re.IGNORECASE | re.DOTALL,
)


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


def _extract_teacher_entries(lines: list[str]) -> list[tuple[str, bool]]:
    """Extract deduplicated `(teacher_name, is_responsible)` pairs, handling `Prof(a).` and `(R)` markers."""
    by_name: dict[str, bool] = {}
    order: list[str] = []
    for raw_line in lines:
        for raw_cell in raw_line.split("|"):
            cleaned = clean_text(raw_cell)
            if not cleaned:
                continue
            is_resp = False
            if m := _RESP_PREFIX_RE.match(cleaned):
                is_resp = m.group(1).upper() == "R"
                cleaned = cleaned[m.end() :].strip()
            if ms := _RESP_SUFFIX_RE.search(cleaned):
                is_resp = is_resp or ms.group(1).upper() == "R"
                cleaned = cleaned[: ms.start()].strip()
            cleaned = strip_academic_titles(_PROF_PREFIX_RE.sub("", cleaned))
            cand = _LEADING_ID_RE.sub("", cleaned).strip()
            if not (5 <= len(cand) <= 90) or " " not in cand:
                continue
            if any(bad in cand.lower() for bad in _TEACHER_STOPWORDS):
                continue
            if _PERSON_NAME_CHARS_RE.match(cand):
                if cand not in by_name:
                    order.append(cand)
                    by_name[cand] = is_resp
                else:
                    by_name[cand] = by_name[cand] or is_resp
    return [(name, by_name[name]) for name in order]


def _extract_teacher_names(lines: list[str]) -> list[str]:
    return [name for name, _ in _extract_teacher_entries(lines)]


def _extract_sessions(lines: list[str]) -> list[tuple[int, str, str]]:
    """Parse weekly class schedule slots from JúpiterWeb `Horário` lines."""
    sessions: list[tuple[int, str, str]] = []
    seen: set[tuple[int, str, str]] = set()
    tokens: list[str] = []
    for line in lines:
        tokens.extend(clean_text(line.replace("|", " ")).split())

    idx = 0
    while idx + 2 < len(tokens):
        wd_key = normalize_ascii(tokens[idx])[:3]
        if wd_key in _WEEKDAY_MAP and _TIME_RE.match(tokens[idx + 1]) and _TIME_RE.match(tokens[idx + 2]):
            slot = (_WEEKDAY_MAP[wd_key], tokens[idx + 1], tokens[idx + 2])
            if slot[2] > slot[1] and slot not in seen:
                seen.add(slot)
                sessions.append(slot)
            idx += 3
            continue
        idx += 1
    return sessions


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
    for node in _XP_SCRIPT_STYLE(tree):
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
    if match := _DISC_TYPE_RE.search(full_text):
        candidate = clean_text(match.group(1))
        if candidate and not candidate.lower().startswith("ativa"):
            discipline_type = candidate

    ativacao = m.group(1) if (m := _DISC_ACT_RE.search(full_text)) else None
    desativacao = m.group(1) if (m := _DISC_DEACT_RE.search(full_text)) else None

    teachers: list[str] = []
    if block_match := _DISC_TEACHER_BLOCK_RE.search(full_text):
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
    """Parse JúpiterWeb or Janus turma offering HTML into dicts with turma code, dates, sessions, and teachers."""
    if not html_text or not html_text.strip():
        return []
    try:
        tree = html.fromstring(html_text)
    except (etree.ParserError, ValueError):
        return []

    for node in _XP_SCRIPT_STYLE(tree):
        if (parent := node.getparent()) is not None:
            parent.remove(node)

    lines = [cleaned for raw in tree.text_content().splitlines() if (cleaned := clean_text(raw))]
    normalized_text = "\n".join(lines)
    # Collapse multi-line JúpiterWeb labels (`Código\nda Turma:\n2027121` -> `Código da Turma: 2027121`)
    normalized_text = _COD_TURMA_NL_RE.sub("Código da Turma:", normalized_text)
    normalized_text = _TIPO_TURMA_NL_RE.sub("Tipo da Turma:", normalized_text)
    normalized_text = _COLON_NL_RE.sub(": ", normalized_text)

    chunks = _TURMA_SPLIT_RE.split(normalized_text)
    offerings: list[dict[str, Any]] = []
    for chunk in chunks:
        code_m = _TURMA_CODE_RE.search(chunk)
        if not code_m:
            continue
        turma_code = code_m.group(1)
        start_m = _TURMA_START_RE.search(chunk)
        end_m = _TURMA_END_RE.search(chunk)
        type_m = _TURMA_TYPE_RE.search(chunk)
        teacher_block = _TURMA_TEACHER_BLOCK_RE.search(chunk)
        if not teacher_block:
            continue
        block_lines = teacher_block.group(1).splitlines()
        teacher_entries = _extract_teacher_entries(block_lines)
        if not teacher_entries:
            continue
        offerings.append(
            {
                "turma_code": turma_code,
                "start_date": to_iso_date(start_m.group(1)) if start_m else None,
                "end_date": to_iso_date(end_m.group(1)) if end_m else None,
                "offering_type": clean_text(type_m.group(1)) if type_m else None,
                "teachers": [name for name, _ in teacher_entries],
                "teacher_entries": teacher_entries,
                "sessions": _extract_sessions(chunk.splitlines()),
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
    """Persist a USP discipline version and link responsible teachers into `courses` and `affiliations`."""
    course_id = repo.upsert_discipline(record)
    start_years = extract_years(record.activated_date)
    end_years = extract_years(record.deactivated_date)
    start_yr: int | None = start_years[0] if start_years else None
    end_yr: int | None = end_years[0] if end_years else None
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
        if course_id is not None:
            repo.save_course_version_teacher(
                course_id=course_id,
                version=record.version,
                person_id=fid,
                source_system_code=source_name,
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
    """Persist parsed USP turma offerings, instructors, and schedule sessions."""
    level = "graduate" if "janus" in source_name.lower() else "undergraduate"
    records = [
        CourseOfferingRecord(
            course_code=code,
            offering_code=str(off["turma_code"]),
            source_url=source_url,
            start_date=off.get("start_date"),
            end_date=off.get("end_date"),
            offering_type=off.get("offering_type"),
            instructors=list(off.get("teacher_entries") or [(t, False) for t in off.get("teachers") or ()]),
            sessions=list(off.get("sessions") or ()),
        )
        for off in offerings
    ]
    return repo.save_course_offerings(
        records,
        course_level=level,
        source_system_code=source_name.split(":", 1)[0],
        name_filter=search.servidores_nome_filtro,
    )
