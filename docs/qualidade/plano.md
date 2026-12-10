# Plano de qualidade dos dados

Plano em fases para tratar os problemas de cobertura, erros silenciosos e viés. A ordem é deliberada: **medir e proteger → corrigir a atribuição → corrigir a coleta → completar e ponderar**. Coletar mais antes de a atribuição estar certa só multiplicaria os homônimos.

Estado em 2026-12-09. Legenda: ✅ feito · 🟡 parcial · ⏳ depende de decisão ou ação externa · ⬜ não iniciado.

## Fase 0 — Instrumentos de medida ✅

| Entrega | Estado | Onde |
|---|---|---|
| Relatório de cobertura gerado do banco, com data e SHA-256 | ✅ | `audit-research coverage` |
| Indicadores de viés (década, camada de ID, tipo, idioma, painel) | ✅ | relatório de cobertura |
| Portões de qualidade com código de saída distinto (3) | ✅ | `--min-openalex-recall`, `--max-retryable-share`, `--max-defective-works` |
| Amostrador de gold set reproduzível, cego e estratificado | ✅ | `audit-research gold-sample` |
| Avaliação de precisão com intervalo de Wilson | ✅ | `audit-research gold-evaluate` |
| Linha de base datada | ✅ | [baseline_2026-12-09.md](baseline_2026-12-09.md) |
| Gold set **anotado** | ⏳ D1, D10 | exige anotação humana |

**Critério de pronto:** o relatório reproduz de um comando os números da análise. ✅ (testes em `tests/test_research_audit.py`; auditoria não altera o banco, verificado por teste).

## Fase 1 — Atribuição correta 🟡

| Entrega | Estado |
|---|---|
| Triagem de atribuição por obra e por docente | ✅ `audit-research attribution`, com os termos que casaram |
| Auditoria de identidade com sinais a favor/contra e planilha de revisão | ✅ [identidade.md](identidade.md) |
| Instrumento validado | ⏳ precisão da triagem não medida (E13, depende do gold set) |
| Revisão manual dos 11 sinalizados | ⏳ D3 |
| Overrides com motivo e fonte | ⏳ D3 (o arquivo atual não guarda justificativa) |
| Reprocessar e remover obras de identificador incorreto | ⏳ após D3 |
| Score que reflita correção | 🟡 `audit-research rescore` aplicado; pesos sem calibração (D1), colunas separadas em aberto (D5-b) |
| Sinal de afiliação por autoria | ⏳ D7 (E7) |

**Critério de pronto:** nenhum docente sinalizado sem decisão registrada; precisão medida ≥ meta (D1).

## Fase 2 — Falhas que parecem indisponibilidade 🟡

| Entrega | Estado |
|---|---|
| Classificação de falhas (transitória / permanente / defeito) e de resultado por obra | ✅ `failure_reasons.py` |
| **Correção E1**: paginação truncada deixa de ser relatada como coletada | ✅ com testes que reproduzem o defeito |
| Portões para falha transitória e defeitos de parser | ✅ |
| Status `retry_pending` e retry com backoff | ⏳ D4 |
| Auditar outros coletores pelo padrão E1 | ⬜ E12 |

**Critério de pronto:** nenhuma obra com falha só transitória é apresentada como indisponível; execução com fonte fora do ar termina com erro visível.

## Fase 3 — Recall e etapas vazias 🟡

| Entrega | Estado |
|---|---|
| Diagnóstico do recall de 26,8% | ✅ causa dominante: E1 (log + código) |
| Resolver o 401 (chave de API) e recoletar | ⏳ D2 (ação do pesquisador; nenhuma requisição ao OpenAlex foi feita) |
| Persistir afiliação na recoleta | ⏳ D7 |
| Enriquecer tópicos por DOI | ⏳ D8 |
| Estágio 3 (texto), Qualis/SJR, orientações | ⬜ dependem de fontes e arquivos externos |
| Deduplicação e tipo de obra | ⏳ D9 |

**Critério de pronto:** nova linha de base com recall ≥ 80% e `retryable` ≤ 20% (metas da [baseline](baseline_2026-12-09.md)).

## Fase 4 — Viés estrutural 🟡

| Entrega | Estado |
|---|---|
| Catálogo de vieses com regra de relato | ✅ [vieses.md](vieses.md) |
| Limitações de cobertura em `methodology.md` | ✅ |
| Ex-docentes (`left_at`) | ⏳ D6 |
| Busca ativa de IDs para os 31 sem identificador forte | ⬜ |
| Ponderação por estrato nas análises | ⬜ depende das fases anteriores |

**Critério de pronto:** toda análise sai com a tabela de cobertura e as regras de relato aplicáveis.

## Ordem de execução recomendada

1. **D2** (chave de API) + **D7** + **D8**: uma única recoleta cobre E1, E7 e E8.
2. **D3**: revisão manual, antes do gold set, para a amostra não incluir lixo conhecido.
3. **D1 + D10**: definir a meta e anotar o gold set (amostra de teste reservada; protocolo §4).
4. **D4**: retry e status.
5. Nova linha de base datada; comparar com [baseline_2026-12-09.md](baseline_2026-12-09.md).

## Riscos

- **A causa do 401 é hipótese.** Se uma chave não resolver, a recoleta continua truncada; o relato correto (E1) deixa isso visível, mas o recall não sobe.
- **Anotação é o gargalo.** Sem gold set, a precisão segue sem medida; todo o resto é suporte.
- **Recoletar altera o banco.** Manter backup e SHA-256; não sobrescrever linhas de base.
- **Triagem como instrumento viesado** (V7, V11): nunca usar como filtro automático.
