# Relatório de cobertura

- Gerado em: `2026-12-10T00:43:32Z` (UTC)
- Banco: `data/fea_usp_docentes.sqlite`
- SHA-256 do banco: `14aa2bbcf585e10d58aee18e631350725d062ea47180593d0741ab894b8e835c`

> Gerado por `audit-research coverage`. Os números descrevem **o que o banco contém**, não a produção real dos docentes. Leia junto com `docs/qualidade/vieses.md`.

## 1. Painel de docentes

| Indicador | Valor |
|---|---|
| Docentes no painel | 133 |
| ORCID + OpenAlex | 72 |
| Só OpenAlex | 30 |
| Só ORCID | 0 |
| Sem ID forte | 31 |
| Sem afiliação vigente (docente que saiu) | 0 |
| Sem nenhuma obra coletada | 58 |

> Se **Sem afiliação vigente = 0**, o painel contém apenas docentes atuais: viés de sobrevivência (V1).

## 2. Cobertura por camada de identificador (viés V3)

| Camada | Docentes | Obras | Obras/docente |
|---|---|---|---|
| no_strong_id | 31 | 0 | 0.0 |
| openalex_only | 30 | 74 | 2.5 |
| orcid+openalex | 72 | 1602 | 22.2 |

## 3. Recall frente ao OpenAlex

Obras declaradas pelo OpenAlex: **5804**; recuperadas no banco (limitado ao declarado por docente): **1556** → recall **26.8%**.

> O valor declarado inclui obras de homônimos e obras fora do escopo; o recall é uma **estimativa**, não uma medida exata.

| Docente | Declaradas | No banco | Recall |
|---|---|---|---|
| Andre Franco Montoro Filho | 20 | 0 | 0.0% |
| Antonio Carlos Coelho Campino | 60 | 0 | 0.0% |
| Carlos Antonio Luque | 31 | 0 | 0.0% |
| Celso Luiz Martone | 37 | 0 | 0.0% |
| Denisard Cneio de Oliveira Alves | 60 | 0 | 0.0% |
| Heron Carlos Esvael do Carmo | 40 | 0 | 0.0% |
| Juarez Alexandre Baldini Rizzieri | 41 | 0 | 0.0% |
| Marco Antonio Sandoval de Vasconcellos | 27 | 0 | 0.0% |
| Nelson Hideiki Nozoe | 38 | 0 | 0.0% |
| Antonio Delfim Netto | 28 | 0 | 0.0% |

## 4. Cobertura por década (viés V2)

| Década | Obras | Com DOI | Com resumo | Texto baixado |
|---|---|---|---|---|
| 1980 | 16 | 0.0% | 0.0% | 6.2% |
| 1990 | 36 | 30.6% | 5.6% | 13.9% |
| 2000 | 179 | 61.5% | 13.4% | 41.9% |
| 2010 | 473 | 75.9% | 9.9% | 32.1% |
| 2020 | 967 | 77.1% | 73.3% | 57.1% |
| unknown | 10 | 70.0% | 0.0% | 90.0% |

## 5. Tipos de obra (viés V6)

| Tipo | Obras | Parcela |
|---|---|---|
| other | 665 | 39.6% |
| journal_article | 409 | 24.3% |
| working_paper | 386 | 23.0% |
| book_chapter | 85 | 5.1% |
| conference_paper | 62 | 3.7% |
| book | 32 | 1.9% |
| report | 31 | 1.8% |
| thesis | 11 | 0.7% |

## 6. Texto completo: o que as tentativas permitem concluir

| Resultado | Obras | Parcela | Significado |
|---|---|---|---|
| downloaded | 794 | 47.2% | texto obtido |
| retryable | 887 | 52.8% | falhou só por motivo transitório; **não** concluir indisponibilidade |
| defective | 0 | 0.0% | falha do nosso parser; investigar |
| exhausted | 0 | 0.0% | todas as fontes tentadas responderam em definitivo |
| untried | 0 | 0.0% | nenhuma tentativa registrada |

### Falhas por fonte (última tentativa de cada alvo)

| Fonte | Motivo | Natureza | Alvos |
|---|---|---|---|
| usp_bdpi | host_circuit_open | transient | 984 |
| semantic_scholar | http_429 | transient | 887 |
| openalex | http_429 | transient | 788 |
| core | http_429 | transient | 593 |
| crossref | http_429 | transient | 514 |
| capes | host_circuit_open | transient | 383 |
| openaire | host_circuit_open | transient | 344 |
| crossref_title | http_429 | transient | 278 |
| teses_usp | endpoint_unavailable | permanent | 129 |
| bdta_usp | host_circuit_open | transient | 98 |
| web_scraper | read_timeout | transient | 92 |
| google_books | http_429 | transient | 63 |
| bdta_usp | http_error | permanent | 30 |
| capes | endpoint_unavailable | permanent | 8 |
| capes | read_timeout | transient | 6 |
| usp_bdpi | connect_timeout | transient | 6 |
| unpaywall | read_timeout | transient | 5 |
| janus | endpoint_unavailable | permanent | 3 |
| openalex | read_timeout | transient | 2 |
| bdta_usp | connect_timeout | transient | 1 |
| open_library | connect_timeout | transient | 1 |
| openaire | read_timeout | transient | 1 |
| openalex | rate_limit_preventive | transient | 1 |

## 7. Qualidade dos dados

| Indicador | Valor |
|---|---|
| Obras sem ano | 10 |
| Obras com ano futuro | 1 |
| Grupos de título duplicado | 30 (60 obras) |
| Autorias resolvidas para um docente | 1737 de 3928 |
| Autorias com afiliação registrada | 0 de 3928 |
| Valores distintos de confiança em casamentos por nome | 1 |

> **Alerta E7:** nenhuma autoria guarda a afiliação declarada na obra; o sinal mais forte contra homônimos não está disponível.

> **Alerta E3:** a confiança dos casamentos por nome é constante; ela não discrimina acertos de erros.

