# Log de Auditoria de Engenharia, Diagnóstico de Desempenho e Migração

Registro cronológico e auditável das causas-raiz identificadas no pipeline de coleta (`logs/faculty_collector_20261205_095641.log`), das correções arquiteturais implementadas sob o padrão `/clean-code` e dos resultados empíricos da migração e recuperação offline de dados em `2026-12-05`.

---

## 1. Diagnóstico Empírico de Causas-Raiz (Execução `faculty_collector_20261205_095641.log`)

A inspeção dos logs de execução e dos artefatos de cache/banco revelou cinco gargalos estruturais e falhas silenciosas que degradavam a coleta de minutos para mais de 3 horas sem persistir registros recuperáveis:

| Componente | Evidência Observada | Causa-Raiz Identificada | Impacto |
|---|---|---|---|
| **USP BDPI (`usp_bdpi`)** | 2h03m23s em 107 docentes | `UspBdpiFacultyCollector` executava 3 tentativas com *timeout* de 20s sequencialmente por docente, sem usar `HostCircuitBreaker`. | Travamento recorrente e ausência de registro do que ficou pendente. |
| **CAPES CKAN & CSVs (`student_mentorships`)** | 175 arquivos CSV na fila; cache HTTP de `442.281.984` bytes; 0 linhas salvas | 1. A busca CKAN aceitava datasets não-BTD (totalizando 175 CSVs).<br>2. Regex ingênua extraía dígitos de UUID da URL (`ee422ef2052d/.../dados_1991.csv` virou `capes_2052.csv`; `e201021d8d92/.../dados_1995.csv` sobrescreveu `capes_2010.csv`).<br>3. CSVs de 80–99 MB eram carregados integralmente em RAM, duplicados em `cache/http_cache.sqlite` (`402.009.178` bytes nos 12 maiores blobs) e submetidos a `charset_normalizer`.<br>4. O leitor só reconhecia cabeçalhos 2013+ (`NM_ENTIDADE_ENSINO`/`NM_ORIENTADOR`), ignorando os cabeçalhos 1987–2012 (`NomeIes`/`Orientador_1`). | Consumo excessivo de disco/RAM, arquivos com ano trocado e 0 teses CAPES importadas. |
| **Teses USP & Janus** | HTTP 404 / `sessaoExpirada.jsf` | Endpoints antigos (`com_jumi` em `teses.usp.br` e URL legada no Janus) falhavam repetidamente ou expiravam sessão JSF sem *warmup*. | Falha silenciosa sem marcação `not_collected`. |
| **JúpiterWeb (`obterTurma`)** | 0 atribuições salvas apesar de 166 páginas HTTP 200 cacheadas | `parse_usp_turma_page` não reconhecia o prefixo `Prof(a).` em tabelas delimitadas por `\|`, o sufixo `(R)` de docente responsável e a grade horária multi-linha. | 166 HTMLs válidos no cache com `0` oferecimentos extraídos. |
| **Estágio 2 (`downloader.py:494`)** | Queda prematura de `metadata_only` e esperas em 429 | `SemanticScholarSource`/`CoreApiSource` dormiam em *cooldowns* internos de 60–90s; além disso, `rate_limited = ... or bool(self.dl.registry.rate_limited_sources)` contaminava **todas** as obras subsequentes globalmente mesmo quando a fonte limitada era inaplicável à obra. | Falsa classificação ou espera desnecessária em limites de API. |

---

## 2. Soluções Implementadas

1. **Guarda Proativa de Cota (`ServiceQuotaGuard`), *Circuit Breaker* e `not_collected`:**
   - Implementado em [`http.py`](../packages/academic-core/src/academic_core/http.py) e [`collection_tracking.py`](../packages/academic-core/src/academic_core/collection_tracking.py) (`CollectionRunTracker`).
   - Monitora cabeçalhos de cota restante (`x-ratelimit-remaining`, `retry-after`) com margem preventiva configurável (`safety_reserve_remaining = 5`), dispara `QuotaExhaustedError` ou `HostCircuitOpenError` em milissegundos **sem dormir na fila**, registra todos os alvos remanescentes em `collection_tasks` com `collection_status = 'not_collected'` e `not_collected_reason_code` auditável, avança para o próximo estágio/fonte e emite resumo consolidado `[WARNING]` ao final da execução.
   - Adicionadas flags de reprocessamento seletivo `--recollect-all` (`collect-faculty`) e `--retry-not-collected` (`collect-publications`).
2. **Normalização Completa em SQLite `STRICT` e Resolução de Entidades em Cascata:**
   - Esquema normalizado de **53 tabelas `STRICT`** e **4 visões** em [`sql_schema.py`](../packages/academic-core/src/academic_core/sql_schema.py) com zero colunas `FLOAT`/`REAL` (pontuações em `_bps` e `_milli` exatos via `Decimal`).
   - Pipeline de resolução de 4 passos (`external_ids` → `name_variants` + contexto → *fuzzy* com margem → fila `match_reviews`) e CLI [`review-matches`](../packages/academic-core/src/academic_core/review_cli.py) em [`entity_resolution.py`](../packages/academic-core/src/academic_core/entity_resolution.py).
   - Consultas analíticas agregadas sem *fan-out* via CTEs pré-agregadas em [`queries.py`](../packages/academic-core/src/academic_core/queries.py).
3. **Otimizações sem Perda de Dados ("Sem Ceder Dados"):**
   - **OpenAlex:** agregação em lote (`filter=openalex:A1|...|A25` e pre-fetch em lote de obras por `W...|W...` no Estágio 2), exclusão automática de `is_student_representative`, e vinculação de ex-orientandos em `persons` para funcionamento nativo da visão `v_student_subsequent_works`.
   - **CAPES compartilhado ([`capes_catalog.py`](../packages/academic-core/src/academic_core/capes_catalog.py)):** filtro CKAN restrito a pacotes BTD, extração de ano imune a dígitos UUID + saneamento `AnoBase` (`sanitize_local_capes_csv_files`), download via *streaming* com retomada HTTP `Range` fora do `http_cache.sqlite` (teto `max_cache_body_bytes = 1_500_000`), suporte completo aos dois esquemas (1987–2012 e 2013+), preservação de orientadores **e** coorientadores, e índice JSONL pré-filtrado para USP (`capes_usp_<ano>.jsonl`).
   - **JúpiterWeb & Janus:** suporte a `Prof(a).`, `(R)`, extração de horários semanais em `course_offering_sessions`, *warmup* de sessão no Janus e busca paralela (4 workers) de páginas estáticas.
   - **Isolamento no Estágio 2 ([`downloader.py`](../packages/publication-collector/src/publication_collector/downloader.py) & [`registry.py`](../packages/publication-collector/src/publication_collector/sources/registry.py)):** `skipped_sources` é rastreado estritamente por publicação e apenas quando `source.can_handle(ctx)` é verdadeiro.

---

## 3. Resultados Auditáveis da Migração e Recuperação Offline (`migrate_and_salvage.py`)

Executado em ambiente totalmente offline sobre os artefatos locais existentes após backup prévio em [`fea_usp_docentes.legacy_backup.sqlite`](../data/fea_usp_docentes.legacy_backup.sqlite):

### 3.1 Inventário Antes vs. Depois

| Métrica | Antes (Legado) | Depois (Normalizado + Recuperado) |
|---|---|---|
| **Tamanho do banco SQLite (`fea_usp_docentes.sqlite`)** | `6.811.648` bytes (5 tabelas) | `13.578.240` bytes (53 tabelas `STRICT` + 4 views; WAL truncado) |
| **Tamanho do cache HTTP (`cache/http_cache.sqlite`)** | `442.281.984` bytes (`1.408` entradas) | `39.845.888` bytes (12 blobs CAPES > 1,5 MB removidos + `VACUUM`; redução de **91,0%**) |
| **Renomeações de CSV CAPES (`AnoBase` real)** | `capes_2010.csv`, `capes_2052.csv` | `capes_2010.csv` → `capes_1995.csv`; `capes_2052.csv` → `capes_1991.csv` |
| **Docentes (`persons` / `faculty`)** | `133` | `133` (`89` consistência `>= 0.7`, `33` moderada, `11` revisão recomendada; `4` rep. discentes) |
| **Obras catalogadas (`works` / `publications`)** | `1.385` | `1.563` (`1.384` migradas + `179` teses CAPES únicas; `1.563` somadas a `1.972` autorias) |
| **Orientações FEA-USP recuperadas offline (`theses` / `thesis_advisors`)** | `0` | **`179`** (`121` mestrado + `58` doutorado, anos 1991–2005 dos 12 CSVs locais) |
| **Disciplinas & versões (`courses` / `course_versions`)** | `500` versões | `166` disciplinas, `500` versões migradas integralmente |
| **Turmas e horários JúpiterWeb recuperados do cache HTTP** | `0` | **`77`** `course_offerings`, **`77`** `course_offering_instructors`, **`143`** `course_offering_sessions` |
| **Integridade (`PRAGMA integrity_check` & `foreign_key_check`)** | N/A | **`integrity_check = "ok"`**, **`foreign_key_check = []`** |

### 3.2 Detalhamento das Orientações CAPES Recuperadas Offline (12 Anos Cacheados)

| Ano CSV | Registros USP no CSV | Pares FEA-USP Casados | Salvos na Base |
|---|---|---|---|
| 1988–1990 | 4.089 (1.035 + 1.515 + 1.539) | 0 | 0 *(orientadores sem sobreposição com docentes cadastrados no recorte)* |
| 1991 (`dados_1991`, ex-`capes_2052.csv`) | 1.822 | 9 | 9 |
| 1992 | 1.821 | 10 | 10 |
| 1993 | 2.130 | 5 | 5 |
| 1994 | 2.168 | 7 | 7 |
| 1995 (`dados_1995`, ex-`capes_2010.csv`) | 2.558 | 14 | 14 |
| 2000 | 4.304 | 24 | 24 |
| 2003 | 5.540 | 53 | 53 |
| 2004 | 4.852 | 29 | 29 |
| 2005 | 5.469 | 28 | 28 |
| **Total** | **34.753** | **179** | **179** |

---

## 4. Refatoração Clean-Code e Otimização de Desempenho (Master Plan — Fases A a E)

Em `2026-12-07`, todas as **7 Frentes / 5 Fases** do [`master_plan_and_context.md`](master_plan_and_context.md) foram executadas sob fluxo TDD (*test-first*), mantendo integridade integral de `data/fea_usp_docentes.sqlite` e preservando estritamente as fronteiras unidirecionais de pacotes (`TestPackageBoundaries`):

1. **Fase A — Fundação Transacional SQLite & Mapeamentos Canônicos:**
   - Criado [`domain_mappings.py`](../packages/academic-core/src/academic_core/domain_mappings.py) consolidando fontes conhecidas, normalizadores de categoria/grau/`not_collected_reasons` e resolução organizacional FEA-USP sem duplicação em `legacy_migration.py`, `faculty_collector` e `publication_collector`.
   - Adicionados `sqlite_unit_of_work`, `_savepoint_scope`, `checkpoint_wal` e telemetria `SqliteMetrics` em [`db.py`](../packages/academic-core/src/academic_core/db.py) (`WAL`, `synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-65536`, `mmap_size=256MB`), além de `TaskOutcome` + `record_tasks_batch` em [`collection_tracking.py`](../packages/academic-core/src/academic_core/collection_tracking.py).
2. **Fase B — Eliminação de Fan-Out SQL & Cache de Sessão em Resolução de Entidades:**
   - Reescrito `PublicationRepository.select_targets` com CTEs pré-agregadas (**0** subconsultas escalares correlacionadas no `EXPLAIN QUERY PLAN`).
   - Adicionado `EntityResolutionSessionCache` (`WaterfallResolver.session(conn)`) em [`entity_resolution.py`](../packages/academic-core/src/academic_core/entity_resolution.py) e projeção enxuta em cache `FacultyRepository.list_faculty_targets` para os coletores do Estágio 1, além de CTEs sem produto cartesiano em `list_faculty()`.
3. **Fase C — Concorrência HTTP Segura, Reserva Atômica de Cota & Compactação do Cache:**
   - Atualizado [`http.py`](../packages/academic-core/src/academic_core/http.py) com conexão SQLite persistente em `HttpCache` (`check_same_thread=False`, `RLock`), compressão `zlib` automática para corpos `> 1 KB`, `compact()`, `close()`, `HTTPAdapter(pool_connections=32, pool_maxsize=32)` e `ServiceQuotaGuard` com bloqueio por serviço e reserva atômica de cota sem *sleep* sob *lock*.
   - Compactação do [`http_cache.sqlite`](../cache/http_cache.sqlite) em produção comprimindo `1.129` entradas mantendo **`1.396/1.396`** registros intactos (`0` bytes de WAL).
   - Convertidos [`orcid.py`](../packages/faculty-collector/src/faculty_collector/collectors/orcid.py), [`usp_bdpi.py`](../packages/faculty-collector/src/faculty_collector/collectors/usp_bdpi.py) e [`mentorships.py`](../packages/faculty-collector/src/faculty_collector/collectors/mentorships.py) para *Concurrent Fetch-Parse → Single-Writer Batch Commit*, e envolvidos `fea_portal.py`, `jupiterweb.py` e `janus.py` em `repo.transaction()`, além de throttling por *host* em [`downloader.py`](../packages/publication-collector/src/publication_collector/downloader.py).
4. **Fase D — Hotpaths CAPES, Streaming de PDFs, Parsers Pré-Compilados & Estágio 3 Paralelo:**
   - Adicionado *fast-path* USP JSONL (`get_usp_year_index` / `capes_usp_<ano>.jsonl`) e varredura CSV em memória $O(1)$ (`_stream_search_csv`) em [`sources/capes.py`](../packages/publication-collector/src/publication_collector/sources/capes.py).
   - Implementado *streaming* direto em disco `.staging/*.part` após detecção de assinatura `%PDF-` com cálculo incremental de SHA-256 e `os.replace` atômico entre [`downloader.py`](../packages/publication-collector/src/publication_collector/downloader.py), [`storage.py`](../packages/publication-collector/src/publication_collector/storage.py) e [`models.py`](../packages/publication-collector/src/publication_collector/models.py).
   - Pré-compiladas expressões `etree.XPath` e `re.compile` em `fea_portal.py`, `usp_academic.py`, `mentorships.py`, `usp_bdpi.py`, `validation.py` e `extractor.py`.
   - Otimizado Estágio 3 ([`text_processing/repository.py`](../packages/text-processing/src/text_processing/repository.py) e [`pipeline.py`](../packages/text-processing/src/text_processing/pipeline.py)) com deduplicação SQL `ROW_NUMBER()` antes de `LIMIT`, tuplas enxutas de 4 campos, `ProcessPoolExecutor` (com fallback seguro a `ThreadPoolExecutor`) e persistência em transação única.
5. **Fase E — Decomposição Clean-Code & Reuso de Resolvedores:**
   - Decomposto o antigo monólito `faculty_collector/repository.py` (1.770 linhas) em módulos coesos: [`faculty_queries.py`](../packages/faculty-collector/src/faculty_collector/faculty_queries.py), [`faculty_store.py`](../packages/faculty-collector/src/faculty_collector/faculty_store.py), [`course_store.py`](../packages/faculty-collector/src/faculty_collector/course_store.py), [`work_store.py`](../packages/faculty-collector/src/faculty_collector/work_store.py) e fachada enxuta [`repository.py`](../packages/faculty-collector/src/faculty_collector/repository.py) (~190 linhas).
   - Unificados auxiliares de organizações/periódicos/tópicos sobre `ensure_organization_by_name`, `ensure_venue_by_name_or_issn` e `ensure_research_topic` em `legacy_migration.py`, `work_store.py` e `publication_collector/repository.py`.

### 4.1 Benchmarks Antes vs. Depois (Executados Isoladamente em Cópias / Diretórios Temporários)

| Métrica | Antes (Baseline) | Depois (Pós-Fases A–E) | Ganho |
|---|---|---|---|
| **`PublicationRepository.select_targets` (1.563 obras)** | `478,38 ms` (`11` *correlated scalar subqueries*) | **`15,37 ms`** (`0` *correlated subqueries*) | **31,1x mais rápido** |
| **`FacultyRepository.list_faculty()` (133 registros)** | `240,81 ms` | **`11,70 ms`** | **20,6x mais rápido** |
| **`FacultyRepository.list_faculty_targets()` (129 docentes)** | `240,81 ms` *(usava `list_faculty()`)* | **`7,61 ms`** frio / **`0,030 ms`** cache | **31,6x** (frio) / **~8.100x** (cache) |
| **Upsert em lote SQLite (50 docentes + 200 obras)** | `1.550,6 ms` (`250` transações) | **`199,81 ms`** (`2` conexões / `2` commits) | **7,76x mais rápido** |
| **Upsert em lote SQLite (129 docentes + 1.000 obras)** | N/A | **`1.824,37 ms`** (`2` conexões / `2` commits) | Escala sub-linear O(1) commits |
| **CAPES 2005 (`_build_year_index` vs `get_usp_year_index`)** | `11.369,9 ms` / `147,97 MiB` RAM (`39.682` reg.) | **`975,08 ms`** / **`23,24 MiB`** RAM (`5.466` reg. USP JSONL) | **11,7x mais rápido** / **-84,3% RAM** |
| **Tamanho `cache/http_cache.sqlite` + WAL** | `79.925.280` B (`39,85 MB` DB + `40,08 MB` WAL) | **`8.105.984` B** (`0 B` WAL; `1.396/1.396` entradas) | **-89,9% em disco** |
| **Estágio 3 (`TextProcessingPipeline`, `workers=4`, 40 textos)** | N/A (múltiplas transações + dict pesado) | **`311,20 ms`** (`3` conexões / `3` commits) | Transação única de escrita + `ROW_NUMBER()` |

### 4.2 Auditoria Final de Integridade em `data/fea_usp_docentes.sqlite`

- **Contagens neutras preservadas:** `person: 133`, `organization: 134`, `venue: 488`, `work: 1563`, `theses: 179`, `courses: 166`, `course_versions: 500`.
- **Integridade referencial:** `foreign_key_violations = 0`, `WAL` truncado (`0` bytes).
- **Qualidade & Tipagem estática:** `86 passed` (`uv run pytest`), `Success: no issues found in 67 source files` (`uv run mypy packages tests`), `All checks passed!` (`uv run ruff check --ignore E501 packages tests`).
