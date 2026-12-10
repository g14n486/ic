# Taxonomia de erros

Catálogo dos erros que afetam a validade dos dados, com evidência, método de detecção, efeito sobre a inferência e estado. Cada erro tem um identificador (`E1`…) citado pelos relatórios gerados (`reports/qualidade/`) e pelo `registro_de_correcoes.md`.

**Convenção de evidência.** Cada afirmação é marcada como **medido** (consulta reproduzível sobre o banco, cujo SHA-256 consta no relatório), **verificado no código/log** (arquivo e linha citados), **inferido** (decorre dos dados, mas não foi confirmado de forma independente) ou **hipótese** (plausível, não verificado). Nada marcado como hipótese deve ser tratado como fato num texto de pesquisa.

**Estados:** `corrigido` (código corrigido e testado; dados ainda não recoletados quando indicado) · `detectável` (há instrumento que mede o erro, sem correção) · `pendente` (sem instrumento ou sem decisão) · `a auditar` (suspeita de que o padrão se repita em outro ponto, não verificada).

Para a lógica dos vieses (erros sistemáticos de seleção e medição), veja [vieses.md](vieses.md). A fronteira é: aqui, falhas de **processo ou atribuição**; lá, distorções **estruturais** do conjunto de dados mesmo quando o processo funciona.

---

## Resumo

| Id | Erro | Tipo | Gravidade | Estado |
|---|---|---|---|---|
| [E1](#e1) | Paginação do OpenAlex truncada e relatada como coletada | Silencioso, coleta | Crítica | corrigido (relato); dados não recoletados |
| [E2](#e2) | Identificador aponta para outra pessoa (homônimo) | Atribuição | Crítica | detectável; revisão manual pendente |
| [E3](#e3) | Confiança de casamento por nome é constante | Silencioso, medida | Alta | detectável |
| [E4](#e4) | Falha transitória lida como "texto indisponível" | Silencioso, interpretação | Alta | detectável; status de schema pendente |
| [E5](#e5) | Fontes inteiras fora do ar sem alarme | Silencioso, coleta | Alta | detectável (portões) |
| [E6](#e6) | Sinalização de auditoria não chega ao score persistido | Silencioso, medida | Média | corrigido (`audit-research rescore`); pesos não calibrados |
| [E7](#e7) | Afiliação da autoria extraída e descartada | Perda de dados | Alta | pendente |
| [E8](#e8) | Obras via ORCID sem tópico: a triagem fica cega | Perda de dados | Alta | detectável; enriquecimento pendente |
| [E9](#e9) | Documentação de estado desatualizada | Documentação | Média | corrigido |
| [E10](#e10) | Higiene: anos ausentes/futuros, duplicatas, tipo `other` | Qualidade | Média | detectável |
| [E11](#e11) | Falha de parser indistinguível de ausência | Silencioso, coleta | Média | detectável; 0 casos observados |
| [E12](#e12) | Outros coletores podem repetir o padrão de E1 | Silencioso, coleta | Desconhecida | a auditar |
| [E13](#e13) | Limites do próprio instrumento de triagem | Metodológico | Alta | documentado |

---

<a id="e1"></a>
## E1 — Paginação do OpenAlex truncada e relatada como coletada

**O que acontece.** A coleta de obras por docente consulta o OpenAlex em lotes de 25 autores e pagina por cursor, ordenando por `publication_year:desc`. Uma resposta que não fosse HTTP 200 (e não 429) era convertida em `None`, lida como "sem mais resultados", e **todos** os docentes do lote eram registrados como `collected`.

**Evidência.**
- *Verificado no log* `logs/faculty_collector_20261207_180141.log`: 9 requisições de obras por lote. Em cada um dos 4 lotes de 25 autores, a primeira página retornou **200** e a página seguinte (cursor) retornou **401**; o último lote (2 autores) retornou 200 em uma página. A mesma execução registra `873 works collected across 102 matched authors`, que coincide com 4 × 200 + 73: cada lote guardou só a primeira página de 200 obras.
- *Verificado no código* (versão anterior de `openalex.py`): `_get_json` devolvia `None` para todo status diferente de 200/429; o laço fazia `break` com `results` vazio e, em seguida, registrava `status="collected"` para cada docente do lote.
- *Medido no banco:* `openalex_works` consta `collected` para 102 docentes; 21 dos 30 docentes só-OpenAlex têm **0 obras** guardadas, embora o OpenAlex declare 1.035 para eles; recall frente ao declarado: 26,8% (ver [baseline](baseline_2026-12-09.md)).

**Efeito sobre a inferência.**
- Subestima a produção, de forma **sistematicamente dependente do tempo**: como a ordem é decrescente por ano, as obras antigas são as que ficam de fora. Gera viés temporal (V2) e explica por que docentes veteranos aparecem com 0 obras.
- O status `collected` fazia o problema parecer inexistente em qualquer relatório baseado em `collection_tasks`.

**Causa do 401: hipótese, não verificada.** A configuração tem `api_key = ""`, e o OpenAlex pode exigir chave para continuar a paginação. Não foi feita nenhuma requisição nova para confirmar. A correção abaixo **não resolve o 401**: ela garante que a falha seja visível.

**Correção.** `OpenAlexPageError` interrompe a paginação; os docentes afetados são registrados `not_collected` com `reason_code = http_error` e o detalhe do status, e serão tentados de novo na próxima execução. As obras da primeira página permanecem gravadas. Testes que reproduzem o defeito: `test_openalex_batched_works_failed_second_page_is_not_reported_as_collected` e `test_openalex_single_author_works_failed_second_page_is_not_reported_as_collected` (ambos falhavam antes da correção).

**Estado.** Relato corrigido. **Os dados não foram recoletados**: depende de resolver o 401 (decisão D2 em [decisoes_pendentes.md](decisoes_pendentes.md)).

---

<a id="e2"></a>
## E2 — Identificador aponta para outra pessoa (homônimo)

**O que acontece.** O ORCID ou o OpenAlex ID guardado para um docente pertence a um homônimo. Todas as obras coletadas por esse identificador são atribuídas ao docente errado, com confiança alta.

**Evidência (medido, triagem de [`audit-research attribution`](../../reports/qualidade/baseline_2026-12-09_atribuicao.md)).** Quatro docentes com `likely_wrong_identity`:

| Docente | Obras no banco | Julgáveis (com tópico) | Fora da área (triagem) | Confirmação |
|---|---|---|---|---|
| Carlos Marques Pinho | 132 | 103 | 77 (75%) | não confirmado |
| Rodrigo de Losso da Silveira Bueno | 38 | 18 | 11 (61%) | **leitura manual dos 38 títulos: todos de odontologia** |
| Manuel Enriquez Garcia | 15 | 5 | 3 (60%) | não confirmado |
| Danilo Paula de Souza | 12 | 8 | 6 (75%) | não confirmado |

Mais 7 docentes têm só o tópico do autor fora da área (`person_topic_flag_only`), com poucas obras para julgar.

**Leitura correta.** "Identidade provavelmente errada" refere-se **ao identificador**, não à pessoa: o docente consta do portal da FEA; é o ORCID/OpenAlex salvo que parece ser de outra pessoa. Para docentes assim, as obras reais do docente provavelmente **não** estão no banco (erro de omissão associado, ver V3).

**A triagem subestima.** Para Losso, a triagem aponta 61% das obras julgáveis, mas a leitura manual dá 100% (38 de 38). Isso é um falso negativo do léxico (E13) observado diretamente: a fração sinalizada é um **piso**, não uma estimativa da contaminação.

**Limites do achado.** É triagem por vocabulário (E13). Só o caso Losso foi confirmado manualmente (por leitura dos títulos); os demais aguardam revisão. Pedro Américo de Almeida Ferreira tem 149 obras, 147 sem tópico e portanto **não julgáveis**; a triagem não consegue dizer nada sobre ele (E8).

**Efeito sobre a inferência.** Contamina contagens de produção, redes de coautoria e métricas de citação por docente; a contaminação é invisível em agregados.

**Estado.** Detectável; **nenhuma correção aplicada**. Nenhum override foi escrito em `faculty_overrides.toml` porque exige conferência humana (decisão D3).

---

<a id="e3"></a>
## E3 — Confiança de casamento por nome é constante

**Evidência (medido).** Todas as 1.730 autorias resolvidas por `exact_name_context` têm `match_confidence = 0,95` (1 valor distinto); as 7 por `fuzzy_name_context`, 0,88.

**Efeito.** Uma medida que nunca varia não separa acertos de erros; qualquer filtro por limiar de confiança é inócuo. Nos casos E2, as atribuições erradas têm a mesma confiança (0,95) das corretas.

**Detecção.** O relatório de cobertura emite o **Alerta E3** quando há ≤ 1 valor distinto.

**Estado.** Detectável. A confiança só terá significado depois que a precisão medida no gold set (ver [protocolo_validacao.md](protocolo_validacao.md)) for usada para calibrá-la.

---

<a id="e4"></a>
## E4 — Falha transitória lida como "texto indisponível"

**Evidência (medido).** 887 obras (52,8%) estão `not_collected`. Todas têm pelo menos uma falha transitória (HTTP 429, `host_circuit_open`, timeouts); nenhuma esgotou as fontes com respostas definitivas (`exhausted = 0`). Na última tentativa por alvo: 3.123 falhas HTTP 429 e 1.809 circuit-open no total de tentativas registradas.

**Efeito.** Tratar `not_collected` como "sem texto disponível" confunde **nosso limite de requisições** com **disponibilidade da literatura**. Qualquer análise de acesso aberto ou de textos sofreria viés de seleção determinado pela ordem em que as obras foram tentadas.

**Detecção.** `audit-research coverage` classifica cada obra em `downloaded / retryable / defective / exhausted / untried` (módulo `failure_reasons.py`). O portão `--max-retryable-share` falha a execução quando a parcela *retryable* passa do limite.

**Estado.** Detectável. O status de schema `retry_pending` e o retry com backoff estão **pendentes** (decisão D4): exigem alterar o `CHECK` de `works.retrieval_status`, a view e a migração.

---

<a id="e5"></a>
## E5 — Fontes inteiras fora do ar sem alarme

**Evidência (medido, última tentativa por alvo).** `usp_bdpi` (984 alvos com circuito aberto), `capes` (383), `openaire` (344), `bdta_usp` (98 + 30), `teses_usp` (129 com `endpoint_unavailable`, permanente). A tabela de orientações está vazia e só 11 obras são teses.

**Efeito.** Análises de orientação, teses e produção institucional brasileira ficam sem base (V9). A execução terminava sem falhar.

**Detecção.** Relatório de cobertura (seção "Falhas por fonte") e portões. **Estado:** detectável.

---

<a id="e6"></a>
## E6 — Sinalização de auditoria não chega ao score persistido

**Evidência (verificado no código e medido).** `academic_core.audit.run_database_audit` aplica `min(score, -0,40)` aos docentes com tópico fora da área e os lista em `review_recommended_faculty` (11 docentes). Esse ajuste existe **somente no relatório**: `persons.consistency_score` continua 0,95–1,00, e a distribuição persistida é bimodal (102 docentes ≥ 0,9; 31 < 0,5, exatamente os sem ID).

**Efeito.** Qualquer consulta que use o score persistido para filtrar ou ponderar ignora a sinalização.

**Estado.** Corrigido em 2026-12-09 pela opção (a) de D5: `audit-research rescore --apply` recalcula `persons.consistency_score` e `works.consistency_score` a partir dos sinais de identidade ([fórmulas](../consistency_score.md) §2.4; [relatório](../../reports/qualidade/rescore_2026-12-09.md)). Os 4 docentes `likely_wrong_identity` passaram a ter score negativo (de −0,10 a −0,70) e as 110 obras de score negativo são as deles. **Pendente:** calibrar os pesos com o gold set (D1) e decidir se o score deve virar duas colunas (D5-b).

**Defeito achado ao corrigir (C11).** O coletor elevava `persons.consistency_score` a 0,95 sempre que um docente tinha identificador, o que desfaria o recálculo a cada coleta. Esse reforço foi removido.

---

<a id="e7"></a>
## E7 — Afiliação da autoria extraída e descartada

**Evidência.** *Medido:* `work_contributions.raw_affiliation` é vazio nas 3.928 autorias. *Verificado no código:* `academic_core.text._extract_author_affiliations` produz `author_affiliations` e o modelo de publicação o carrega (`models.py`), mas nenhuma coluna de `works` nem o `raw_affiliation` o recebem.

**Efeito.** O sinal mais forte contra homônimos (a obra declara afiliação USP/FEA?) existe na resposta do OpenAlex e é jogado fora. Sem ele, E2 só pode ser detectado por tema.

**Estado.** Pendente; correção no coletor exige recoletar.

---

<a id="e8"></a>
## E8 — Obras via ORCID sem tópico: a triagem fica cega

**Evidência (medido).** 848 obras foram descobertas via ORCID e **100% estão sem tópico** (582 têm DOI). Das 1.676 obras atribuídas a docentes, 854 (51%) não têm tópico; por isso 85 docentes ficam `insufficient_evidence`.

**Efeito.** A detecção de E2 só enxerga a metade das obras; casos como Pedro Américo (147/149 obras sem tópico) são invisíveis.

**Mitigação possível.** Enriquecer por DOI com o OpenAlex (582 obras têm DOI). **Estado:** pendente.

---

<a id="e9"></a>
## E9 — Documentação de estado desatualizada

`reports/collected_data_report.md` descrevia 4.775 publicações; o banco tem 1.681. **Corrigido:** o estado passa a ser gerado do banco por `audit-research coverage`, com data e SHA-256. O relatório antigo recebeu um aviso de substituição.

---

<a id="e10"></a>
## E10 — Higiene dos dados

**Medido:** 10 obras sem ano; 1 com ano futuro (2027); 30 grupos de título normalizado duplicado (60 obras); 665 obras (39,6%) com tipo `other`. Duplicatas e tipos genéricos distorcem contagens por tipo e por ano. **Estado:** detectável (relatório). Política de deduplicação e reclassificação: pendente.

---

<a id="e11"></a>
## E11 — Falha de parser indistinguível de ausência

`parse_error` é o código para "payload inesperado". A classificação de falhas o trata como **defeito nosso** (`defective`), nunca como indisponibilidade. **Medido:** 0 ocorrências hoje; o portão `--max-defective-works` o vigia.

---

<a id="e12"></a>
## E12 — Outros coletores podem repetir o padrão de E1

**Suspeita (não verificada).** `OpenAlexFacultyCollector._get_json` continua devolvendo `None` para status ≠ 200/429 nas demais chamadas (busca e leitura de autor, ORCID, estudantes). Em cada uso é preciso conferir se o `None` vira "sem resultado" ou "sem correspondência" e fica registrado como sucesso. O mesmo vale para os coletores de ORCID, BDPI e JúpiterWeb.

**Estado:** a auditar. Até lá, não tratar `no_data` como evidência de ausência.

---

<a id="e13"></a>
## E13 — Limites do próprio instrumento de triagem

A triagem de atribuição (E2) usa um léxico de vocabulário claramente não econômico (`lexicon.py`). Limites conhecidos:

- **Falsos negativos:** obras fora da área sem nenhum desses radicais (por exemplo, psicologia do esporte) passam; obras sem tópico não são julgadas (E8).
- **Falsos positivos:** um trabalho interdisciplinar legítimo (economia da saúde, por exemplo) pode ser sinalizado; o contexto econômico no texto evita parte desses casos.
- **Precisão não medida.** Até a anotação do gold set, nada se afirma sobre a taxa de acerto da triagem.

**Falha registrada durante o desenvolvimento.** A primeira versão exigia termos "relevantes" de economia e classificou 718 de 822 obras com tópico como fora da área, quase todas de economia ("Monetary Policy and Economic Impact", "Labor market dynamics…"). Foi descartada e substituída pelo léxico de vocabulário estranho à área, com teste de regressão. Ver [registro_de_correcoes.md](registro_de_correcoes.md).
