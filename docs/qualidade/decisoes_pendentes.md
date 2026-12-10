# Decisões pendentes

Itens que **dependem do pesquisador**: metas científicas, ações com efeito externo ou sobre os dados, e escolhas de projeto. Cada um traz opções, uma recomendação e o que depende dele. Quando uma decisão for tomada, mover o item para o fim, com data e responsável.

| Id | Decisão | Bloqueia | Prioridade |
|---|---|---|---|
| D1 | Meta de precisão e tamanho do gold set | Qualquer afirmação sobre taxa de erro | Alta |
| D2 | Resolver o HTTP 401 do OpenAlex e recoletar | Recall, vieses V2/V3 | Crítica |
| D3 | Revisão manual dos docentes sinalizados e overrides | Correção de E2 | Alta |
| D4 | Status `retry_pending` e retry com backoff | Correção de E4 | Alta |
| D5 | Significado do `consistency_score` persistido | E6; filtros por score | **Decidida em parte** (2026-12-09) |
| D6 | Incluir ex-docentes no painel | Viés V1 | Alta (para análise histórica) |
| D7 | Persistir a afiliação declarada na obra | E7; detecção de homônimos | Alta |
| D8 | Enriquecer tópicos por DOI | E8; cobertura da triagem | Média |
| D9 | Política de deduplicação e de tipo de obra | E10; V6 | Média |
| D10 | Quem anota e quanto tempo | D1 | Alta |

---

## D1 — Meta de precisão e tamanho do gold set

- **Opções.** (a) ≥ 95% no limite inferior por estrato; (b) ≥ 90%; (c) sem meta, só relatar.
- **Recomendação.** (a), com 200 linhas (≈ 67 por estrato). Um erro de 5% numa base de ~1.700 atribuições são ~85 autorias erradas, o suficiente para distorcer redes de coautoria. A escolha deve ser coerente com o uso: análise por docente exige meta mais exigente do que estatística agregada.
- **Consequência.** Sem meta definida, a precisão medida não tem como "passar" ou "falhar".

## D2 — Resolver o HTTP 401 do OpenAlex e recoletar

- **Fato.** Em cada lote, a segunda página de obras retornou 401 (log de 2026-12-07). A configuração tem `api_key = ""`.
- **Hipótese (não verificada).** O OpenAlex exige chave para continuar a paginação, ou para volumes maiores.
- **Ação do pesquisador.** Obter uma chave e configurá-la (`OPENALEX_API_KEY` ou `[faculty.sources.openalex].api_key`). Então rodar `uv run collect-faculty --recollect-all`. **Esta sessão não fez nenhuma requisição ao OpenAlex.**
- **Como saber se resolveu.** Depois da correção E1, os docentes afetados aparecem como `not_collected / http_error`. Com o 401 resolvido, o status passa a `collected` e o recall (`audit-research coverage`) sobe. Se o 401 persistir com chave, a hipótese estava errada e a causa deve ser investigada (a mensagem de erro do corpo da resposta ainda não é registrada: considerar logar o corpo da resposta 4xx).
- **Atenção.** A recoleta altera o banco: manter o backup do banco atual (SHA-256 da linha de base) e gerar nova linha de base datada.

## D3 — Revisão manual dos sinalizados e overrides

- **Escopo.** 4 `likely_wrong_identity` e 7 `person_topic_flag_only` ([relatório](../../reports/qualidade/baseline_2026-12-09_atribuicao.md)).
- **Procedimento.** Para cada docente, conferir a página do ORCID/OpenAlex salvo, a afiliação e a área; decidir `identificador correto / incorreto / sem identificador confiável`. Registrar em `faculty_overrides.toml` **com motivo e fonte** (o arquivo hoje não guarda justificativa).
- **Recomendação.** Para identificador incorreto, **remover o ID e as obras atribuídas por ele** (com backup), e só depois buscar o identificador correto. Não manter obras de homônimo "por precaução".
- **Consequência.** Enquanto não for feito, qualquer estatística por docente inclui E2 (4 docentes, cerca de 200 obras).

## D4 — Status `retry_pending` e retry com backoff

- **Opções.** (a) Novo valor em `works.retrieval_status` (exige alterar o `CHECK`, a view `v_work_retrieval_status`, a migração e os testes); (b) manter o schema e derivar a classe sempre do relatório (estado atual).
- **Recomendação.** (a), porque (b) depende de todo analista lembrar de consultar o relatório. Aplicar a migração com a mesma técnica de backup e troca atômica de `schema_migration/`.
- **Complemento.** Retry com backoff por fonte e um limite de tentativas, para não alimentar o próprio 429.

## D5 — Significado do `consistency_score` persistido

- **Hoje** mede, na prática, "tem identificador forte" (bimodal) e não é afetado por sinalizações de auditoria (E6).
- **Opções.** (a) Persistir também o ajuste da auditoria; (b) separar duas colunas: *completude* e *risco de atribuição* (a triagem); (c) deixar o score como está e documentar que **não** mede correção.
- **Recomendação.** (b), porque mistura de sinais num número único esconde exatamente o que interessa ao pesquisador. Depende de D1 para calibrar com a precisão medida.
- **Decisão de 2026-12-09 (pedido do pesquisador: "deixe os consistency_scores mais bem embasados").** Implementada a opção **(a)**, **não** a (b) recomendada: o score segue numa coluna e agora incorpora os sinais da auditoria (`audit-research rescore`). Motivo: (b) exige alterar o schema e a migração. **Aberto:** separar as colunas (b) e calibrar os pesos com o gold set; ver [consistency_score.md](../consistency_score.md) §2.4.

## D6 — Incluir ex-docentes

- **Opções.** (a) Painel dinâmico com `left_at` (fontes: chefias históricas, histórico de disciplinas); (b) manter só os atuais e restringir as conclusões (V1).
- **Recomendação.** (a) se alguma análise for histórica; custo: novas fontes e novos riscos de homônimo. Até lá, qualquer texto deve declarar que o painel só tem docentes atuais.

## D7 — Persistir a afiliação declarada na obra

- **Fato.** O coletor já extrai `author_affiliations` e o descarta (E7).
- **Ação.** Gravar a afiliação por autoria em `work_contributions.raw_affiliation` e usá-la como sinal na triagem. Exige recoleta.
- **Recomendação.** Fazer junto com D2, para recoletar uma vez só.

## D8 — Enriquecer tópicos por DOI

- 582 das 848 obras via ORCID têm DOI. Consultar o OpenAlex por DOI traria tópico, tipo e acesso aberto.
- **Recomendação.** Fazer após D2 (mesma chave de API), antes da anotação do gold set.

## D9 — Deduplicação e tipo de obra

- **Duplicatas:** chave por DOI e, na falta, título normalizado + ano; manter ambos os registros ligados (versão/preprint) em vez de apagar. **Tipo:** reclassificar `other` a partir do tipo do OpenAlex e validar uma amostra anotada.

## D10 — Quem anota e quanto tempo

- Mínimo: um pesquisador anotando 200 linhas, com 20% dupla anotação por segundo anotador. Estimativa de esforço: cerca de 3–5 minutos por linha com consulta à fonte primária (≈ 10–17 horas no total). **É uma estimativa, não uma medida.**

> **Apoio à D3:** `audit-research identity --review-sheet` gera a planilha dos 11 casos com colunas de decisão em branco; veja [identidade.md](identidade.md).
