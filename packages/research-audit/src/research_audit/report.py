"""Render audit results as Markdown for the research record."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from academic_core.scoring import consistency_band

from .attribution import AttributionFinding, AttributionVerdict
from .coverage import (
    DataQuality,
    DecadeCoverage,
    FacultyPanel,
    IdTierCoverage,
    OpenAlexRecall,
    SourceFailure,
    WorkTypeShare,
)
from .failure_reasons import FulltextOutcome, classify_failure
from .gold import PrecisionReport, Proportion
from .identity import STATUS_LABELS_PT, IdentityAssessment, IdentityStatus
from .rescore import RescorePlan, ScoreChange

_OUTCOME_MEANING = {
    FulltextOutcome.DOWNLOADED: "texto obtido",
    FulltextOutcome.RETRYABLE: "falhou só por motivo transitório; **não** concluir indisponibilidade",
    FulltextOutcome.DEFECTIVE: "falha do nosso parser; investigar",
    FulltextOutcome.EXHAUSTED: "todas as fontes tentadas responderam em definitivo",
    FulltextOutcome.UNTRIED: "nenhuma tentativa registrada",
}


def pct(part: int, whole: int) -> str:
    return f"{part / whole:.1%}" if whole else "n/d"


def table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows)
    return "\n".join(lines)


def _proportion_cell(proportion: Proportion) -> str:
    if proportion.estimate is None or proportion.wilson_95 is None:
        return "n/d"
    low, high = proportion.wilson_95
    return f"{proportion.estimate:.1%} (IC95% {low:.1%}–{high:.1%}; n={proportion.total})"


def render_coverage_report(
    *,
    generated_at: str,
    db_label: str,
    db_sha256: str,
    panel: FacultyPanel,
    tiers: list[IdTierCoverage],
    recall: OpenAlexRecall,
    decades: list[DecadeCoverage],
    work_types: list[WorkTypeShare],
    outcomes: dict[FulltextOutcome, int],
    failures: list[SourceFailure],
    quality: DataQuality,
    violations: list[str] | None,
) -> str:
    total_works = sum(outcomes.values())
    parts = [
        "# Relatório de cobertura\n",
        f"- Gerado em: `{generated_at}` (UTC)\n- Banco: `{db_label}`\n- SHA-256 do banco: `{db_sha256}`\n",
        "> Gerado por `audit-research coverage`. Os números descrevem **o que o banco contém**, não a produção "
        "real dos docentes. Leia junto com `docs/qualidade/vieses.md`.\n",
        "## 1. Painel de docentes\n",
        table(
            ["Indicador", "Valor"],
            [
                ["Docentes no painel", panel.total],
                ["ORCID + OpenAlex", panel.with_orcid_and_openalex],
                ["Só OpenAlex", panel.with_openalex_only],
                ["Só ORCID", panel.with_orcid_only],
                ["Sem ID forte", panel.without_strong_id],
                ["Sem afiliação vigente (docente que saiu)", panel.without_open_affiliation],
                ["Sem nenhuma obra coletada", panel.with_no_collected_work],
            ],
        ),
        "\n> Se **Sem afiliação vigente = 0**, o painel contém apenas docentes atuais: viés de sobrevivência (V1).\n",
        "## 2. Cobertura por camada de identificador (viés V3)\n",
        table(
            ["Camada", "Docentes", "Obras", "Obras/docente"],
            [[t.tier, t.faculty, t.works, f"{t.works_per_faculty:.1f}"] for t in tiers],
        ),
        "\n## 3. Recall frente ao OpenAlex\n",
        f"Obras declaradas pelo OpenAlex: **{recall.declared_total}**; recuperadas no banco (limitado ao declarado por docente): "
        f"**{recall.recovered_total}** → recall **{recall.recall:.1%}**.\n" if recall.recall is not None else "Recall não calculável.\n",
        "> O valor declarado inclui obras de homônimos e obras fora do escopo; o recall é uma **estimativa**, não uma medida exata.\n",
        table(
            ["Docente", "Declaradas", "No banco", "Recall"],
            [[r.full_name, r.declared, r.stored, pct(min(r.stored, r.declared), r.declared)] for r in recall.worst],
        ),
        "\n## 4. Cobertura por década (viés V2)\n",
        table(
            ["Década", "Obras", "Com DOI", "Com resumo", "Texto baixado"],
            [
                [d.decade, d.works, pct(d.with_doi, d.works), pct(d.with_abstract, d.works), pct(d.downloaded, d.works)]
                for d in decades
            ],
        ),
        "\n## 5. Tipos de obra (viés V6)\n",
        table(["Tipo", "Obras", "Parcela"], [[w.work_type, w.works, pct(w.works, quality.works_total)] for w in work_types]),
        "\n## 6. Texto completo: o que as tentativas permitem concluir\n",
        table(
            ["Resultado", "Obras", "Parcela", "Significado"],
            [[o.value, outcomes[o], pct(outcomes[o], total_works), _OUTCOME_MEANING[o]] for o in FulltextOutcome],
        ),
        "\n### Falhas por fonte (última tentativa de cada alvo)\n",
        table(
            ["Fonte", "Motivo", "Natureza", "Alvos"],
            [[f.source_system, f.reason_code, classify_failure(f.reason_code).value, f.count] for f in failures],
        ),
        "\n## 7. Qualidade dos dados\n",
        table(
            ["Indicador", "Valor"],
            [
                ["Obras sem ano", quality.works_without_year],
                ["Obras com ano futuro", quality.works_with_future_year],
                ["Grupos de título duplicado", f"{quality.duplicate_title_groups} ({quality.duplicate_title_works} obras)"],
                ["Autorias resolvidas para um docente", f"{quality.authorships_resolved} de {quality.authorships_total}"],
                ["Autorias com afiliação registrada", f"{quality.authorships_with_affiliation} de {quality.authorships_total}"],
                ["Valores distintos de confiança em casamentos por nome", quality.distinct_confidences_for_name_matches],
            ],
        ),
    ]
    if quality.authorships_total and quality.authorships_with_affiliation == 0:
        parts.append("\n> **Alerta E7:** nenhuma autoria guarda a afiliação declarada na obra; o sinal mais forte contra homônimos não está disponível.\n")
    if quality.distinct_confidences_for_name_matches <= 1:
        parts.append("> **Alerta E3:** a confiança dos casamentos por nome é constante; ela não discrimina acertos de erros.\n")
    if violations is not None:
        parts.append("\n## 8. Portões de qualidade\n")
        parts.append("Todos os portões passaram." if not violations else "\n".join(f"- ❌ {v}" for v in violations))
    return "\n".join(parts) + "\n"


def render_attribution_report(
    *,
    generated_at: str,
    db_label: str,
    db_sha256: str,
    findings: list[AttributionFinding],
    contamination_threshold: float,
    identity_threshold: float,
) -> str:
    flagged = sorted((f for f in findings if f.needs_review), key=lambda f: (f.verdict.value, -(f.off_topic_fraction or 0)))
    counts = {v: sum(1 for f in findings if f.verdict is v) for v in AttributionVerdict}
    parts = [
        "# Triagem de atribuição de obras\n",
        f"- Gerado em: `{generated_at}` (UTC)\n- Banco: `{db_label}`\n- SHA-256 do banco: `{db_sha256}`\n",
        "> **Isto é triagem, não veredito.** Uma obra é sinalizada quando o texto de tópico traz vocabulário claramente clínico, de laboratório "
        "ou de engenharia (`lexicon.py`); a heurística erra nos dois sentidos e sua precisão ainda não foi medida. "
        "Nenhum docente deve ser corrigido ou removido sem conferência manual; registre a decisão em `faculty_overrides.toml` "
        "com motivo e fonte.\n",
        f"Limiares: contaminação parcial ≥ {contamination_threshold:.0%} das obras fora da área; identidade provavelmente errada "
        f"quando, além disso, ≥ {identity_threshold:.0%} e o tópico do próprio autor também está fora.\n",
        table(["Veredito", "Docentes"], [[v.value, n] for v, n in counts.items()]),
        "\n## Casos para revisão\n",
    ]
    if not flagged:
        parts.append("Nenhum caso sinalizado.\n")
    for finding in flagged:
        fraction = finding.off_topic_fraction
        parts.append(
            f"### {finding.full_name} (id {finding.person_id}) — `{finding.verdict.value}`\n\n"
            f"- Obras no banco: {finding.stored_works}; julgáveis (com tópico): {finding.judged_works}; "
            f"fora da área: {finding.off_topic_works}"
            + (f" ({fraction:.0%})" if fraction is not None else "")
            + f"\n- Tópico do autor fora da área: {'sim' if finding.person_topic_off else 'não'}\n"
        )
        if finding.sample:
            parts.append(table(
                    ["Obra", "Ano", "Tópico", "Termos que casaram", "Título"],
                    [[w.work_id, w.publication_year or "", w.primary_topic or "", ", ".join(w.matched_terms), w.title[:80]] for w in finding.sample],
                ) + "\n")
    return "\n".join(parts) + "\n"


def render_precision_report(report: PrecisionReport) -> str:
    parts = [
        "# Precisão medida no gold set\n",
        f"- Anotadas: {report.labeled}; sem rótulo: {report.unlabeled}; incertas: {report.uncertain}\n",
        table(
            ["Medida", "Resultado"],
            [
                ["Precisão (exclui incertas)", _proportion_cell(report.overall)],
                ["Limite inferior (incertas contadas como erro)", _proportion_cell(report.lower_bound_if_uncertain_wrong)],
            ],
        ),
        "\n### Por estrato\n",
        table(["Estrato", "Precisão"], [[name, _proportion_cell(p)] for name, p in report.by_stratum.items()]),
    ]
    return "\n".join(parts) + "\n"


def render_identity_report(
    *,
    generated_at: str,
    db_label: str,
    db_sha256: str,
    assessments: Sequence[IdentityAssessment],
) -> str:
    counts = {status: sum(1 for a in assessments if a.status is status) for status in IdentityStatus}
    lines = [
        "# Auditoria de identidade (ORCID / OpenAlex)",
        "",
        f"Gerado em {generated_at} · banco `{db_label}` · SHA-256 `{db_sha256}`",
        "",
        "**Instrumento de triagem, não veredito.** Reúne sinais a favor e contra a identidade de cada docente. "
        "Cada caso sinalizado exige decisão humana registrada (planilha de revisão). A precisão deste instrumento "
        "ainda não foi medida. Os sinais `author_topic_off` e `works_off_topic` vêm do mesmo identificador OpenAlex "
        "e são correlacionados; só `career_non_economics` (texto do ORCID) é fonte independente.",
        "",
        "## Resumo",
        "",
        table(["Situação", "Docentes"], [[STATUS_LABELS_PT[s], counts[s]] for s in IdentityStatus]),
        "",
        "## Casos que exigem decisão",
        "",
    ]
    flagged = [a for a in assessments if a.needs_decision]
    if not flagged:
        lines.append("Nenhum caso sinalizado.")
        return "\n".join(lines) + "\n"
    rows = [
        [
            a.full_name,
            STATUS_LABELS_PT[a.status],
            ", ".join(a.against),
            ", ".join(a.career_terms_against) or "-",
            a.likely_wrong_source or "-",
        ]
        for a in flagged
    ]
    lines.append(table(["Docente", "Situação", "Sinais contra", "Termos da formação", "Id provavelmente errado"], rows))
    return "\n".join(lines) + "\n"


_BAND_ORDER = ("high", "moderate", "low", "inconsistent")
_MAX_LISTED_CHANGES = 40


def _band_table(label: str, changes: Sequence[ScoreChange]) -> str:
    before = Counter(consistency_band(c.before) for c in changes)
    after = Counter(consistency_band(c.after) for c in changes)
    return table([label, "Antes", "Depois"], [[band, before[band], after[band]] for band in _BAND_ORDER])


def _band_crossings(changes: Sequence[ScoreChange]) -> list[ScoreChange]:
    crossed = [c for c in changes if consistency_band(c.before) != consistency_band(c.after)]
    return sorted(crossed, key=lambda c: c.after - c.before)


def render_rescore_report(
    *, generated_at: str, db_label: str, db_sha256: str, plan: RescorePlan, backup_name: str | None
) -> str:
    mode = f"**Aplicado.** Backup anterior: `{backup_name}`." if backup_name else "**Simulação (dry run):** o banco não foi alterado."
    lines = [
        "# Recálculo dos consistency scores",
        "",
        f"Gerado em {generated_at} · banco `{db_label}` · SHA-256 (antes da execução) `{db_sha256}`",
        "",
        mode,
        "",
        "O score de cada docente vem dos sinais independentes a favor e contra o identificador guardado "
        "(`audit-research identity`); o de cada obra, de DOI, do número de fontes que a relataram, do vocabulário do "
        "tópico e do docente mais bem sustentado entre os creditados. Fórmulas e pesos: `docs/consistency_score.md` §2.2 e §2.4. "
        "**Os pesos são julgamentos documentados, ainda não calibrados com o gold set (D1).** Um score alto não prova "
        "atribuição correta; um score negativo indica sinais contra e pede revisão, não exclusão automática.",
        "",
        f"Linhas alteradas: {sum(c.changed for c in plan.persons)} docentes e {sum(c.changed for c in plan.works)} obras.",
        "",
        "## Docentes por faixa",
        "",
        _band_table("Faixa", plan.persons),
        "",
        "## Obras por faixa",
        "",
        _band_table("Faixa", plan.works),
        "",
        "## Docentes que mudaram de faixa",
        "",
    ]
    crossings = _band_crossings(plan.persons)
    if not crossings:
        lines.append("Nenhum.")
    else:
        rows = [[c.label, f"{c.before:.3f}", f"{c.after:.3f}", f"{consistency_band(c.before)} → {consistency_band(c.after)}"] for c in crossings[:_MAX_LISTED_CHANGES]]
        lines.append(table(["Docente", "Antes", "Depois", "Faixa"], rows))
    return "\n".join(lines) + "\n"
