# Plano Mestre e Contexto de Engenharia — Reforma do Código para Máxima Otimização

> **Objetivo deste documento:** Consolidar em um único artefato autossuficiente todo o contexto científico, arquitetural, relacional, operacional e empírico do monorepo FEA-USP Economics Academic Research Pipeline, servindo como especificação técnica direta para a próxima etapa de **reforma do código com máxima otimização** (latência de I/O, transações SQLite, concorrência controlada, uso de memória e consolidação `/clean-code`) sem abrir mão de nenhuma invariante de integridade de dados.

Documentos complementares detalhados:
- [data_model.md](data_model.md) — Modelo conceitual EER (Elmasri & Navathe), mapeamento relacional 1NF–BCNF, DDL `STRICT` e cascata de resolução de entidades.
- [engineering_audit_log.md](engineering_audit_log.md) — Diagnóstico de gargalos empíricos, arquitetura `not_collected`, migração do banco e salvamento offline.
- [architecture.md](architecture.md) — Fluxo de dados, fronteiras entre pacotes e guia de extensão.
- [methodology.md](methodology.md) — Metodologia acadêmica, censo neutro, fontes e limitações.
- [reliability_audit.md](reliability_audit.md) — Ordem de credibilidade, prevenção de falsos positivos e filtros SQL.
- [consistency_score.md](consistency_score.md) — Fórmulas determinísticas em escala exata (`_bps` e `_milli`).

---

## 1. Visão Geral, Escopo Científico e Invariantes Inegociáveis

O projeto coleta, normaliza, reconcilia e analisa o histórico acadêmico completo dos docentes vinculados ao Departamento de Economia da FEA-USP (`usp.fea.eae`, extensível via CLI e hierarquia organizacional para `usp.fea.ead` e `usp.fea.eac`), cobrindo:
- Docentes ativos, professores seniores, professores eméritos, chefes históricos, membros de conselho, coordenadores e docentes falecidos/inativos em snapshots históricos.
- Disciplinas de graduação (`JúpiterWeb`) e pós-graduação (`Janus`), suas versões curriculares e turmas/sessões com alocação docente.
- Orientações concluídas e vínculos de coautoria subsequente com orientandos (mestrado, doutorado, TCC/graduação, iniciação científica, pós-doutorado).
- Produção bibliográfica e livros (`OpenAlex`, `ORCID`, `USP BDPI`, `SciELO`, `Crossref`, `CAPES`, `RePEc`, `Semantic Scholar`, `OpenAIRE`, `CORE`, `DOAB`, `Google Books`, `Open Library`), arquivos completos (PDF/XML/HTML/TXT) e extração de resumos, palavras-chave, códigos JEL e rankings (`Qualis`/`SJR`).

### 1.1 Cinco Invariantes Inegociáveis para Qualquer Otimização

Nenhuma otimização na reforma do código pode violar estas cinco regras:

1. **Zero perda de dados e censo neutro (sem viés de sobrevivência ou visibilidade):**
   - Nunca filtrar docentes históricos, falecidos ou sem presença em APIs externas; a ausência em uma fonte é dado empírico registrado explicitamente.
   - Toda migração ou refatoração preserva dados históricos já salvos e backups auditáveis.
2. **Guarda proativa de cota e execução *fail-fast* não bloqueante (`not_collected`):**
   - O pipeline **nunca** deve bater repetidamente no limite de taxa de uma API/host e dormir (`time.sleep` de cooldown longo) bloqueando a fila inteira.
   - `ServiceQuotaGuard` (em `academic_core/http.py`) monitora cabeçalhos `X-RateLimit-Remaining`, `RateLimit-Remaining`, `Retry-After` e orçamento configurado (`safety_reserve_remaining = 5`, `max_requests_per_source = 0` em `config.toml`), parando proativamente antes do esgotamento com `QuotaExhaustedError`.
   - `HostCircuitBreaker` abre imediatamente em instabilidades severas/quedas de host (`HostCircuitOpenError`), registrando os alvos pendentes em `collection_tasks` com `status = 'not_collected'`, prosseguindo para a próxima fonte/alvo, emitindo `[WARNING]` consolidado ao final da execução e permitindo retomada direcionada (`--retry-not-collected`, `--recollect-all`).
3. **Rigor relacional Elmasri & Navathe em SQLite `STRICT` (1NF–BCNF):**
   - Todas as **53 tabelas** são `STRICT` com chaves estrangeiras ativas (`PRAGMA foreign_keys = ON`).
   - **Zero colunas `FLOAT`/`REAL`:** todo escore, fator de impacto e fração usa aritmética `Decimal` determinística (`academic_core/scoring.py`), armazenada em inteiros exatos com sufixo `_bps` ($\times 10\,000$, intervalo `[-10000, 10000]` ou `[0, 10000]`) e `_milli` ($\times 1\,000$).
   - Convenção uniforme em `snake_case`, nomes explícitos de restrições (`pk_`, `fk_`, `uq_`, `chk_`, `idx_`), prefixos booleanos inteiros `0/1` (`is_`, `has_`), sufixos temporais (`_date`, `_at`), `ON DELETE` explícito (`RESTRICT`, `CASCADE`, `SET NULL`), índice em toda FK e agregações 1:N / M:N sem multiplicação cartesiana (*fan-out*) usando CTEs pré-agregadas.
4. **Resolução de Entidades Segura contra Homônimos (4 Etapas):**
   - Nomes **nunca** são chaves primárias nem restrições `UNIQUE` globais.
   - Entidades usam superclasse sintética (`entities.entity_id`) e variantes homonym-safe em `name_variants` com `UNIQUE (entity_id, normalized_name)`.
   - `external_ids` possui `PRIMARY KEY (provider_code, external_id)` para desduplicação determinística entre provedores.
   - A classe `WaterfallResolver` (`academic_core/entity_resolution.py`) opera em 4 passos:
     1. Correspondência exata em `external_ids` (e `entity_merges`).
     2. `normalized_name` exato + contexto institucional/temporal/coautoria/tópico.
     3. Similaridade difusa (`Jaro-Winkler` + `token-Jaccard`) + contexto forte (limiar configurável em `[entity_resolution]` no `config.toml`: `fuzzy_threshold = 0.85`, `runner_up_margin = 0.10`, `year_window = 10`).
     4. Fila manual (`match_reviews` + `match_review_candidates`) operada via CLI `review-matches`, que retroalimenta `external_ids`, `name_variants` e `entity_merges`.
5. **Fronteiras Unidirecionais de Pacotes e Padrão `/clean-code`:**
   - `faculty-collector`, `publication-collector` e `text-processing` dependem **exclusivamente** de `academic-core` — sem importações horizontais entre estágios nem importações cruzadas entre coletores de fontes distintas (verificado por testes AST em `tests/test_core.py`: `TestPackageBoundaries` e `test_collectors_have_no_cross_source_imports`).

---

## 2. Estado Atual do Monorepo e Linha de Base Auditada

### 2.1 Topologia de Código (62 Arquivos Python Tipados)

```text
.
├── config.toml                       # Configuração centralizada (HTTP, quotas, busca, 15 fontes Stage 2)
├── faculty_overrides.toml            # Apelidos nominais e pinagem determinística de IDs (ORCID/OpenAlex/Lattes)
├── packages/
│   ├── academic-core/ (15 arquivos)
│   │   ├── config.py                 # Loaders de TOML/env (HttpSettings, EntityResolutionSettings, etc.)
│   │   ├── db.py                     # Conexão SQLite, WAL, schema bootstrap & contadores
│   │   ├── sql_schema.py             # DDL completo: 53 tabelas STRICT + 4 views + seeds de lookup
│   │   ├── legacy_migration.py       # Migração automática do esquema legado (5 tabelas) para o normalizado
│   │   ├── scoring.py                # float_to_bps, bps_to_float, float_to_milli, consistência & completude
│   │   ├── text.py                   # Normalização Unicode/ASCII, datas de precisão (to_precision_date), timestamps UTC
│   │   ├── entity_resolution.py      # WaterfallResolver (4 etapas), merge_entities, review helpers
│   │   ├── review_cli.py             # Entrypoint CLI `review-matches`
│   │   ├── queries.py                # query_department_faculty_summary (CTEs pré-agregadas sem fan-out)
│   │   ├── http.py                   # ServiceQuotaGuard, HostCircuitBreaker, HttpCache, CachedHttpClient
│   │   ├── collection_tracking.py    # CollectionRunTracker (collection_runs / collection_tasks / not_collected)
│   │   ├── capes_catalog.py          # Descoberta CKAN, streaming CSV, dual-schema 1987-2012/2013+, capes_usp_<ano>.jsonl
│   │   ├── audit.py                  # run_database_audit (integridade referencial, cobertura, domínios 3 níveis)
│   │   ├── logging.py                # Logging timestampado em logs/
│   │   └── __init__.py
│   ├── faculty-collector/ (16 arquivos — CLI `collect-faculty`)
│   │   ├── config.py, models.py, pipeline.py, cli.py, __init__.py
│   │   ├── repository.py             # FacultyRepository (~1615 linhas: alvo prioritário de decomposição e batching)
│   │   └── collectors/
│   │       ├── fea_portal.py         # Diretórios ativos/históricos FEA + detecção de representante discente
│   │       ├── usp_academic.py       # Parsers compartilhados JúpiterWeb/Janus (Prof(a)., (R), células '|', sessões)
│   │       ├── jupiterweb.py         # Disciplinas, versões e turmas de graduação
│   │       ├── janus.py              # Disciplinas e turmas de pós-graduação (catálogo + JSF)
│   │       ├── orcid.py              # Descoberta de ORCIDs, carreira, financiamentos e obras
│   │       ├── openalex.py           # Autores + obras (batched `|` até 25 autores) + teses USP + papers discentes
│   │       ├── usp_bdpi.py           # Busca de publicações por docente na BDPI/USP
│   │       └── mentorships.py        # Orientações via Teses USP, CAPES e BDTA/USP + matching discente
│   ├── publication-collector/ (20 arquivos — CLI `collect-publications`)
│   │   ├── config.py, models.py, pipeline.py, cli.py, __init__.py
│   │   ├── repository.py             # PublicationRepository (alvo de refatoração das subqueries em select_targets)
│   │   ├── downloader.py             # ArticleDownloader + _DownloadSession (skipped_sources isolado por obra)
│   │   ├── browser.py, storage.py, validation.py
│   │   └── sources/
│   │       ├── registry.py, base.py, apis.py, books.py, capes.py,
│   │       └── doi_resolver.py, economics.py, scielo.py, usp_bdpi.py, web_scraper.py
│   └── text-processing/ (6 arquivos — CLI `process-texts`)
│       ├── pipeline.py, repository.py, extractor.py, rankings.py, cli.py, __init__.py
└── tests/ (5 suítes: test_core.py, test_faculty.py, test_pipelines.py, test_publications.py, test_text_processing.py)
```

### 2.2 Métricas Verificadas no Banco e Ambiente Atuais

Verificação direta em `/home/gian/Projects/ic/data/fea_usp_docentes.sqlite` (13 MB) e `/home/gian/Projects/ic/cache/http_cache.sqlite` (38 MB + 39 MB `-wal`):
- **Saúde estrutural do SQLite principal:** `PRAGMA integrity_check = "ok"`, `PRAGMA foreign_key_check = []`.
- **Contagens principais observadas nas 53 tabelas:**
  - `entities = 2.318`, `persons = 133` (129 docentes + discentes orientandos ligados), `organizations = 134`, `venues = 488`, `works = 1.563`.
  - `theses = 179` (`masters = 121`, `doctorate = 58`, salvadas offline do cache CAPES 1991–2005), `thesis_advisors = 179`.
  - `courses = 166`, `course_versions = 500`, `course_offerings = 77`, `course_offering_sessions = 143`, `course_offering_instructors = 77` (salvados offline de 166 páginas `obterTurma` em cache).
  - `affiliations = 3.311`, `external_ids = 1.451`, `name_variants = 2.666`, `work_authorships = 1.972`, `work_source_records = 1.564`, `work_keywords = 1.823`, `work_references = 2.543`, `work_research_topics = 232`, `work_sdgs = 212`, `person_degrees = 298`, `person_yearly_metrics = 2.227`.
- **Estado de cache e backup:**
  - Backup legado preservado: `data/fea_usp_docentes.legacy_backup.sqlite` (6,5 MB).
  - Cache HTTP (`cache/http_cache.sqlite`): reduzido de 442 MB para 38 MB após expurgo de 12 blobs gigantes da CAPES, porém ainda possui `cache/http_cache.sqlite-wal` com **39 MB** pendentes de `PRAGMA wal_checkpoint(TRUNCATE)`.
- **Linha de base de qualidade:** `pytest` = **73 testes passando**, `mypy packages tests` = **0 erros em 62 arquivos**, `ruff check --ignore E501 packages tests` = **0 erros**.

### 2.3 Problemas Históricos Já Diagnosticados e Sanados (Base para Não Regredir)

Da análise forense do log real de 3h07m (`faculty_collector_20261205_095641.log`) e da auditoria de dados, já foram corrigidos na fundação atual:
1. **`usp_bdpi` em timeouts sequenciais (2h03m):** timeouts unificados de `15s` para `connect=5s, read=15s`, retries curtos e abertura imediata do `HostCircuitBreaker` para impedir travamentos longos.
2. **BUG crítico da API CKAN da CAPES:** `package_search` ignorava filtros de query e baixava até **175 CSVs** repetidos por ano/área; UUIDs geravam extração falsa de ano (`ee422ef2052d -> 2052` [real 1991], `e201021d8d92 -> 2010` [real 1995]), causavam `402 MB` duplicados em `http_cache.sqlite` e falha silenciosa entre cabeçalhos `1987–2012` vs `2013+`. Corrigido em `academic_core/capes_catalog.py` com descoberta restrita a catálogos BTD, validação pelo cabeçalho interno, `max_cache_body_bytes = 1_500_000` e geração de `capes_usp_<ano>.jsonl`.
3. **Endpoints obsoletos / JSF:** URLs mortas de `teses.usp.br` (`com_jumi` 404) substituídas pelo filtro `teses-da-usp` / páginas HTML atuais; tratamento de expiração de sessão JSF no Janus (`sessaoExpirada.jsf`).
4. **Parser do JúpiterWeb (`obterTurma`):** suporte a tabelas delimitadas por `|`, prefixo `Prof(a).` e marcador `(R)` tanto como prefixo quanto como sufixo, além de múltiplos horários por oferta em `course_offering_sessions`.
5. **Envenenamento global no Stage 2 (`downloader.py:494`):** `rate_limited_sources` compartilhado foi isolado para `DownloadResult.skipped_sources` por obra.
6. **Falsos splits de carreira e falsos positivos em auditoria:** removido `context_year` na reconciliação de diretório docente em `FacultyRepository.upsert_faculty` para não partir carreiras multi-década (1990–2020), e adicionado o 3º nível `topic -> field -> domain` em `academic_core/audit.py` para reconhecer `Social Sciences` como domínio econômico válido.

---

## 3. Síntese da Arquitetura Relacional (53 Tabelas `STRICT` e 4 Views)

| Grupo | Quantidade | Tabelas / Views Exatas |
| :--- | :---: | :--- |
| **Tabelas de Lookup / Domínio** | 14 | `affiliation_roles`, `collection_task_types`, `degree_levels`, `file_formats`, `id_providers`, `not_collected_reasons`, `organization_types`, `ranking_systems`, `retrieval_methods`, `source_systems`, `variant_types`, `venue_types`, `web_link_types`, `work_types` |
| **Superclasse, Pessoas, Organizações & Resolução** | 14 | `entities`, `persons`, `organizations`, `name_variants`, `external_ids`, `entity_merges`, `affiliations`, `person_degrees`, `person_web_links`, `person_metric_snapshots`, `person_yearly_metrics`, `person_fundings`, `match_reviews`, `match_review_candidates` |
| **Disciplinas & Ensino** | 5 | `courses`, `course_versions`, `course_version_instructors`, `course_offerings`, `course_offering_sessions`, `course_offering_instructors` *(6 tabelas)* |
| **Produção Científica, Venues & Orientações** | 17 | `venues`, `venue_rankings`, `works`, `work_authorships`, `work_files`, `work_grants`, `work_jel_codes`, `work_keywords`, `work_metric_snapshots`, `work_references`, `work_sdgs`, `work_source_records`, `research_topics`, `person_research_topics`, `work_research_topics`, `theses`, `thesis_advisors` |
| **Observabilidade & Execução** | 2 | `collection_runs`, `collection_tasks` |
| **Views Analíticas e Operacionais** | 4 | `v_entity_display_names`, `v_latest_collection_status`, `v_student_subsequent_works`, `v_work_retrieval_status` |

*(Total conferido no esquema ao vivo: $14 + 14 + 6 + 17 + 2 = 53$ tabelas `STRICT` e $4$ views.)*

**Padrão obrigatório para queries analíticas sem *fan-out*:** como implementado em `query_department_faculty_summary` (`academic_core/queries.py`), qualquer consolidação que cruze `persons` com múltiplos ramos 1:N / M:N (`affiliations`, `person_degrees`, `work_authorships`, `thesis_advisors`, `course_offering_instructors`) **deve** agregar cada ramo em CTEs independentes por `person_id` antes do `JOIN` final.

---

## 4. Blueprint de Reforma do Código para Máxima Otimização (7 Frentes Priorizadas)

A partir da leitura direta dos módulos atuais, estes são os **7 principais gargalos estruturais** que ainda limitam a vazão e a manutenibilidade do pipeline, com o desenho-alvo exato para cada frente.

### Frente 1 — Unit-of-Work Transacional e *Batching* em SQLite (Prioridade Crítica)

- **Gargalo atual:**
  - `FacultyRepository` (`packages/faculty-collector/src/faculty_collector/repository.py`) abre e fecha uma conexão + transação `with open_sqlite(self.db_path) as conn:` em cada chamada granular (`upsert_faculty`, `add_link`, `add_historical_record`, `upsert_discipline`, `save_course_version_teacher`, `save_course_offerings`, `upsert_publication`, `ensure_student_person`, `upsert_mentorship_link`).
  - `CollectionRunTracker.record_task` e `mark_remaining_not_collected` (`packages/academic-core/src/academic_core/collection_tracking.py`) também abrem conexões individuais por tarefa registrada.
  - Em escala de milhares de obras, links, sessões de disciplina e métricas anuais, o custo de `fsync` implícito por commit e reabertura de conexão domina o tempo de CPU/disco do estágio de persistência.
- **Reforma proposta:**
  1. Em `academic_core/db.py`, introduzir um gerenciador composável `sqlite_unit_of_work(db_path_or_conn)` que aceita uma conexão já aberta (no-op com `SAVEPOINT` opcional) ou abre uma única conexão configurada para escrita em lote.
  2. Configurar PRAGMAs de sessão seguras para escrita WAL em alta vazão em `open_sqlite`:
     - `PRAGMA journal_mode = WAL;`
     - `PRAGMA synchronous = NORMAL;` (seguro em WAL e ordens de magnitude mais rápido que `FULL` por evitar `fsync` a cada transação);
     - `PRAGMA temp_store = MEMORY;`
     - `PRAGMA cache_size = -65536;` (64 MiB em RAM para índices B-tree);
     - `PRAGMA mmap_size = 268435456;` (256 MiB de `mmap` para leituras de 13–200 MB).
  3. Refatorar os métodos `_upsert_*` dos repositórios (`FacultyRepository`, `PublicationRepository`, `TextProcessingRepository`) para receber `conn: sqlite3.Connection` como parâmetro primário e expor wrappers públicos em lote (`upsert_faculty_batch`, `save_outcomes_batch`, `CollectionRunTracker.record_tasks_batch` com `executemany`).
  4. Executar `PRAGMA wal_checkpoint(TRUNCATE)` ao encerrar conexões de escrita de longa duração ou pipelines principais (`pipeline.py`), mantendo arquivos `-wal` zerados após execução.

### Frente 2 — Eliminação de Subqueries Correlacionadas $O(N \cdot K)$ e Índice em Memória para Resolução

- **Gargalo atual:**
  - Em `packages/publication-collector/src/publication_collector/repository.py`, `PublicationRepository.select_targets` (linhas 185–222) dispara **4 subqueries escalares correlacionadas por linha** de `works` (`doi`, `openalex_work_id`, `pmcid` em `external_ids` e `GROUP_CONCAT(raw_author_name)` em `work_authorships`), além de filtros `EXISTS` e subqueries repetidas de `v_student_subsequent_works`.
  - Em `FacultyRepository.list_faculty()` (linha 1412), cada chamada remonta uma projeção pesada de 11+ tabelas apenas para abastecer laços de busca em coletores (`orcid.py`, `openalex.py`, `usp_bdpi.py`, `mentorships.py`), que precisam apenas de um subconjunto leve (`person_id`, `canonical_name`, variantes normalizadas, `orcid`, `openalex_author_id`, `departamento`).
  - `WaterfallResolver` (`academic_core/entity_resolution.py`) executa múltiplas consultas SQLite por registro (`SELECT ... FROM external_ids`, `SELECT ... FROM name_variants`, candidatos contextuais) mesmo quando resolve lotes consecutivos de coautores, periódicos e obras na mesma execução.
- **Reforma proposta:**
  1. Reescrever `PublicationRepository.select_targets` usando CTEs pré-agregadas antes do `JOIN` principal com `works`:
     - `work_ids_pivoted`: `SELECT entity_id, MAX(CASE WHEN provider_code='doi' THEN external_id END) AS doi, MAX(CASE WHEN provider_code='openalex_work' THEN external_id END) AS openalex_work_id, MAX(CASE WHEN provider_code='pmcid' THEN external_id END) AS pmcid FROM external_ids WHERE provider_code IN ('doi','openalex_work','pmcid') GROUP BY entity_id`
     - `work_authors_agg`: `SELECT work_id, GROUP_CONCAT(raw_author_name, '; ') AS authors FROM work_authorships GROUP BY work_id`
     - Substituir subqueries de ordenação por `JOIN` direto nessas CTEs.
  2. Separar `FacultyRepository.list_faculty()` (resumo completo/analítico) de `FacultyRepository.list_faculty_targets()` (projeção enxuta e cacheável em 2–3 joins simples).
  3. Criar `EntityResolutionSessionCache` opcional em `WaterfallResolver` (ativo dentro de um `sqlite_unit_of_work`) mantendo em memória dicionários `(provider_code, external_id) -> entity_id`, `normalized_name -> list[CandidateRecord]`, e `dept_code -> organization_id`, atualizados *write-through* a cada inserção para eliminar leituras SQLite repetidas em lotes de centenas de autores/obras.

### Frente 3 — Concorrência Controlada (*Concurrent Fetch-Parse -> Single-Writer Batch Commit*) nos Estágios 1 e 2

- **Gargalo atual:**
  - Coletores do Estágio 1 ainda operam em laços puramente sequenciais por docente:
    - `OrcidCollector.collect_identities` e `OrcidCollector.collect_works` (`faculty_collector/collectors/orcid.py`) fazem requisições 1-a-1 por docente;
    - `UspBdpiFacultyCollector.collect` (`usp_bdpi.py`) consulta docente por docente sequencialmente;
    - `MentorshipCollector._collect_teses_usp` e `_collect_bdta_usp` (`mentorships.py`) iteram sequencialmente sobre os 129 docentes.
  - No Estágio 2, `PublicationsPipeline._prefetch_openalex_works` já faz prefetch em lotes de 50 IDs/DOIs, mas `_run_api_pass` e `ArticleDownloader` ainda podem saturar locks globais de `ServiceQuotaGuard` / `HttpCache` quando múltiplas threads compartilham sessão sem pool dimensionado.
- **Reforma proposta:**
  1. Adotar o padrão **Concurrent Fetch-Parse -> Single-Writer Batch Commit**:
     - Pool `ThreadPoolExecutor` com concorrência limitada por host (ex.: APIs rápidas OpenAlex/ORCID/Crossref `max_workers=6..8`; repositórios USP `max_workers=2..3`) usando `requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32)` em `CachedHttpClient`.
     - As threads de rede **apenas buscam e fazem parse** para DTOs imutáveis (`models.py`), jamais escrevendo diretamente no SQLite principal (`fea_usp_docentes.sqlite`).
     - A thread coordenadora consome os futuros concluídos (`as_completed`) e persiste em lotes usando o `sqlite_unit_of_work` (Frente 1), eliminando `database is locked` por completo.
  2. Tornar `ServiceQuotaGuard` (`academic_core/http.py`) **pré-reservável e thread-safe** (`acquire_slot(service)` antes da chamada HTTP) para que múltiplos workers paralelos nunca ultrapassem `safety_reserve_remaining` simultaneamente.
  3. Quando `HostCircuitBreaker` abrir em qualquer worker paralelo, cancelar imediatamente os `Future`s pendentes daquele serviço/host e registrar todos os alvos cancelados em lote como `not_collected` via `CollectionRunTracker.record_tasks_batch`.

### Frente 4 — Fast-Path Unificado do Catálogo CAPES no Estágio 2

- **Gargalo atual:**
  - O Estágio 1 (`academic_core/capes_catalog.py` + `mentorships.py`) já materializa caches compactos específicos da USP/FEA (`capes_usp_<year>.jsonl`) e saneia nomes de arquivos com `sanitize_local_capes_csv_files`.
  - Contudo, `CapesCatalogSource` / `CapesCatalogCache._build_year_index` em `packages/publication-collector/src/publication_collector/sources/capes.py` ainda lê o CSV nacional completo `capes_<year>.csv` em RAM para construir `_YearIndex` por tokens e sobrenomes.
- **Reforma proposta:**
  1. Para obras vinculadas à USP/FEA (`is_fea` ou presença em `theses`), consultar primeiramente `load_usp_capes_records(capes_dir, year)` a partir de `capes_usp_<year>.jsonl` (ou indexar esses registros em uma tabela/FTS5 auxiliar em `cache/capes_index.sqlite` gerada sob demanda).
  2. Usar leitura em streaming linha-a-linha (`iter_usp_capes_csv` / `csv.DictReader` em chunks) apenas quando um alvo externo não constar do recorte USP, evitando manter centenas de milhares de `_CapesEntry` nacionais em memória.
  3. Impacto esperado: redução >90% no pico de memória do Stage 2 quando `capes` estiver habilitado e ganho de ~10x–100x na resolução por título/autor.

### Frente 5 — Otimização do `http_cache.sqlite` e Throttling por Host

- **Gargalo atual:**
  - `HttpCache` (`academic_core/http.py`) atualmente mantém `cache/http_cache.sqlite` em WAL, mas sem compressão de payload (`body` textual armazenado puro até 1,5 MB) e ainda acumulou **39 MB de `-wal`** ao lado do arquivo principal de 38 MB porque faltou checkpoint explícito no ciclo de encerramento do processo.
  - O delay entre requisições (`request_delay_seconds = 0.25`) em `CachedHttpClient` não deve fazer hosts rápidos (OpenAlex/ORCID/Unpaywall) esperarem atrás de locks de hosts lentos (BDPI/JúpiterWeb).
- **Reforma proposta:**
  1. Manter conexão persistente thread-local ou protegida por `RLock` em `HttpCache`, reduzindo overhead de abertura/fechamento de handles em milhares de cache hits.
  2. Comprimir respostas cacheadas acima de um limiar pequeno (ex.: `len(body) > 1024`) com `zlib` (nível 6) no `http_cache.sqlite` (adicionando coluna `encoding` com migração transparente no cache local), reduzindo o tamanho do cache em ~70–85%.
  3. Isolar rate-limiting (`last_request_at`) **por host/serviço** (`dict[str, float]` com `threading.Lock` por chave de host) em `CachedHttpClient`, permitindo que OpenAlex, ORCID, Crossref e SciELO operem em paralelo respeitando o delay individual de cada API.
  4. Executar `PRAGMA wal_checkpoint(TRUNCATE)` no método `HttpCache.close()` (acionado em `try...finally` nos pipelines).

### Frente 6 — Aceleração de Parsing (HTML/XML/PDF) e Pipeline de Texto

- **Gargalo atual:**
  - Parsers institucionais (`fea_portal.py`, `usp_academic.py`, `mentorships.py`, `usp_bdpi.py`, `sources/scielo.py`, `sources/web_scraper.py`) processam documentos HTML inteiros repetidamente e compilam ou executam seletores sem filtragem prévia de árvore.
  - `storage.py` / `validation.py` no `publication-collector` carregam payloads em memória para hashing/validação de formato antes de salvar no disco.
  - `text_processing/pipeline.py` envia dicionários completos da query de seleção para workers e persiste em lotes pequenos sem unificar transações por lote.
- **Reforma proposta:**
  1. Usar `lxml.html` com `SoupStrainer` / XPath compilado (`lxml.etree.XPath`) em módulos críticos e pré-compilar todas as expressões `re.compile` no nível de módulo.
  2. No `publication-collector`, validar assinatura mágica (`%PDF-`, tags XML/HTML) e calcular `sha256` em um único passo durante o download em streaming para disco, retornando apenas caminho e metadados enxutos para persistência.
  3. Em `text_processing/pipeline.py` (`TextProcessingPipeline.run`), paralelizar apenas o parsing CPU-bound (`ProcessPoolExecutor` / `ThreadPoolExecutor` conforme disponibilidade), transmitir somente `(work_id, local_path, file_format_code, title)` aos workers e gravar todo o resultado via `save_extracted_metadata_batch` dentro de um único `sqlite_unit_of_work`.

### Frente 7 — Consolidação `/clean-code` e Eliminação de Duplicação Entre Pacotes

- **Gargalo atual:**
  - Mapeamentos e helpers idênticos estão duplicados entre `academic_core/legacy_migration.py`, `faculty_collector/repository.py` e `publication_collector/repository.py`:
    - `_CATEGORY_TO_WORK_TYPE` e mapeamento de tipos de publicação;
    - `_DEGREE_LEVEL_MAP` e normalização de graus acadêmicos;
    - `_norm_source` / `_safe_source_code` e resolução de códigos de departamento/organização;
    - lógica auxiliar de inserção em `external_ids` / `work_authorships` / `venues`.
  - `FacultyRepository` (`~1615` linhas) concentra responsabilidades de escrita de entidades, escrita de disciplinas, escrita de produções/orientações e leitura de relatórios na mesma classe.
- **Reforma proposta:**
  1. Criar `packages/academic-core/src/academic_core/domain_mappings.py` concentrando a fonte única da verdade para tabelas de conversão (`CATEGORY_TO_WORK_TYPE`, `DEGREE_LEVEL_MAP`, `SOURCE_ALIASES`, normalizadores de origem e nível) e reutilizá-lo nos 3 pacotes consumidores e na migração legada.
  2. Decompor `FacultyRepository` internamente em módulos/colaboradores coesos mantendo a fachada pública compatível:
     - persistência de pessoas/vínculos/métricas (`faculty_store.py`),
     - persistência de disciplinas e sessões (`course_store.py`),
     - persistência de publicações e orientações (`work_store.py`),
     - consultas e projeções analíticas (`faculty_queries.py`).
  3. Preservar rigorosamente as regras verificadas em `TestPackageBoundaries` (nenhum pacote irmão importa outro).

---

## 5. Roteiro de Execução em 5 Fases e Protocolo de Benchmark

Cada fase abaixo deve ser concluída de ponta a ponta, validada por testes e commitada isoladamente para evitar regressões silenciosas:

| Fase | Escopo Principal | Ganho Esperado | Critério de Aceite |
| :--- | :--- | :--- | :--- |
| **Fase A — Base Transacional & Limpeza** | Frente 1 (`db.py`, `sqlite_unit_of_work`, PRAGMAs WAL, `collection_tracking.py` batch) + Frente 7 (`domain_mappings.py`) + checkpoint inicial do `http_cache.sqlite-wal` | Redução de >80% no tempo de commit SQLite; zero `-wal` residual após execução | `pytest`, `mypy`, `ruff`, `run_database_audit` verdes; invariantes `STRICT` intactas |
| **Fase B — Queries CTE & Cache de Resolução** | Frente 2 (`select_targets` via CTEs, `list_faculty_targets`, `EntityResolutionSessionCache` no `WaterfallResolver`) | Eliminação de scans/subqueries $O(N \cdot K)$ na seleção Stage 2 e resolução em lote | `EXPLAIN QUERY PLAN` sem subplanos correlacionados por linha em `select_targets`; contagem de queries em lote medida por benchmark |
| **Fase C — Concorrência Thread-Safe & Cache HTTP** | Frente 3 (`OrcidCollector`, `UspBdpiFacultyCollector`, `MentorshipCollector`, `ServiceQuotaGuard` atômico, `HostCircuitBreaker` cancel-on-trip) + Frente 5 (`HttpCache` persistente/comprimido + throttle por host) | Aceleração de 3x–8x no Stage 1 online sem aumentar erros 429 ou timeouts | Testes unitários simulando concorrência + esgotamento de cota comprovando respeito estrito a `safety_reserve_remaining` e gravação em `not_collected` |
| **Fase D — Fast-Path CAPES & Otimização Stage 2/3** | Frente 4 (`CapesCatalogSource` usando `capes_usp_<ano>.jsonl`) + Frente 6 (streaming SHA-256, XPath/regex compilados, batch commit no `text_processing`) | Redução drástica de RAM no Stage 2 CAPES e maior vazão no Stage 3 | Benchmark comparativo offline antes/depois documentado em `docs/engineering_audit_log.md` |
| **Fase E — Decomposição Final `/clean-code` & Auditoria** | Fatiamento interno de `FacultyRepository` + atualização final da documentação e auditoria completa no banco real | Código modular com funções curtas, sem duplicação e 100% tipado | `pytest` 100%, `mypy` 0 erros, `ruff` 0 erros, `PRAGMA integrity_check = ok`, `PRAGMA foreign_key_check = []` |

### 5.1 Protocolo Obrigatório de Validação e Profiling

Ao executar cada fase da reforma, rodar e registrar no log de auditoria:

```bash
# 1. Testes unitários, de pipeline e fronteiras AST entre pacotes
uv run pytest

# 2. Tipagem estrita e lint
uv run mypy packages tests
uv run ruff check --ignore E501 packages tests

# 3. Verificação de plano de execução SQL (CTEs vs subqueries) e integridade do banco ao vivo
uv run python -c "from pathlib import Path; from academic_core.audit import run_database_audit; print(run_database_audit(Path('data/fea_usp_docentes.sqlite')))"

# 4. Smoke run offline e retomada de não coletados sem travar em rate limits
uv run collect-publications --retry-not-collected --no-playwright --limit 10
uv run review-matches --list
```

Métricas mínimas a capturar **antes e depois** de cada fase:
1. Tempo de parede (*wall-clock*) dos benchmarks offline: migração/upserts em lote (1.000 obras + 129 docentes), `PublicationRepository.select_targets`, resolução CAPES offline por ano e `process-texts --workers 4`.
2. Número total de transações SQLite abertas por execução (via contador de conexões/commits no harness de benchmark).
3. Pico de memória RSS no Stage 2 com `capes` habilitado e tamanho final em disco de `cache/http_cache.sqlite` (+ `-wal`).
4. Taxa de integridade pós-execução: `integrity_check = "ok"`, `foreign_key_check = []`, zero registros órfãos e fila `match_reviews` íntegra.
