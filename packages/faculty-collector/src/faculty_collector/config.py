"""Configuration models and loader for `collect-faculty`."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from academic_core.config import HttpSettings, WorkspacePaths, load_base_config


@dataclass(slots=True)
class SearchFilter:
    unidade_sigla: str
    unidade_codigo_usp: int
    instituicao_ror: str
    departamento_slug: str
    departamento_nome: str
    departamento_prefixo_jupiter: str
    servidores_nome_filtro: str = ""
    incluir_seniores: bool = True
    incluir_emeritos: bool = True
    incluir_chefes_historicos: bool = True
    incluir_conselho: bool = True
    incluir_coordenadores: bool = True
    incluir_todos_fea_fallback: bool = False

    def matches_name(self, name: str) -> bool:
        needle = self.servidores_nome_filtro.strip().lower()
        return not needle or needle in name.lower()

    def matches_department(self, department: str | None) -> bool:
        target = self.departamento_nome.strip().lower()
        if not target or self.departamento_slug.lower() == "fea":
            return True
        if not department:
            return False
        return target in department.lower()


@dataclass(slots=True)
class FacultyConfig:
    paths: WorkspacePaths
    http: HttpSettings
    search: SearchFilter
    sources: dict[str, Any]


def load_faculty_config(
    config_path: str | Path | None = None,
    *,
    ensure_dirs: bool = True,
) -> FacultyConfig:
    paths, http, raw = load_base_config(config_path, ensure_dirs=ensure_dirs)
    section = raw.get("faculty", {})
    s = section.get("search")
    if not isinstance(s, dict):
        raise ValueError("Missing [faculty.search] section in config.toml.")

    try:
        search = SearchFilter(
            unidade_sigla=str(s["unidade_sigla"]),
            unidade_codigo_usp=int(s["unidade_codigo_usp"]),
            instituicao_ror=str(s["instituicao_ror"]),
            departamento_slug=str(s["departamento_slug"]),
            departamento_nome=str(s["departamento_nome"]),
            departamento_prefixo_jupiter=str(s["departamento_prefixo_jupiter"]),
            servidores_nome_filtro=str(s.get("servidores_nome_filtro", "")),
            incluir_seniores=bool(s.get("incluir_seniores", True)),
            incluir_emeritos=bool(s.get("incluir_emeritos", True)),
            incluir_chefes_historicos=bool(s.get("incluir_chefes_historicos", True)),
            incluir_conselho=bool(s.get("incluir_conselho", True)),
            incluir_coordenadores=bool(s.get("incluir_coordenadores", True)),
            incluir_todos_fea_fallback=bool(s.get("incluir_todos_fea_fallback", False)),
        )
    except KeyError as exc:
        raise ValueError(f"Missing required key {exc} in [faculty.search].") from exc

    return FacultyConfig(
        paths=paths,
        http=http,
        search=search,
        sources=dict(section.get("sources", {})),
    )
