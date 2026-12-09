# Modelo Relacional Simplificado (13 Tabelas `STRICT` + 3 Views)

Este documento especifica o modelo relacional simplificado em SQLite `STRICT` implementado em [`sql_schema.py`](../packages/academic-core/src/academic_core/sql_schema.py), projetado para **cruzamento direto de dados** (sem superclasse polimórfica `entities` nem 14 tabelas de *lookup*), mantendo **rastreabilidade integral da fonte original** em 3 camadas.

---

## 1. Visão Geral das 13 Tabelas `STRICT`

Todas as tabelas usam SQLite `STRICT`, `PRAGMA foreign_keys = ON`, modo `WAL`, nomes em `snake_case`, `CHECK` para domínios fechados e `REAL` nativo para métricas e escores (`consistency_score`, `match_confidence`, `fwci`, `sjr_score`, `two_year_mean_citedness`).

| Grupo | Tabela | Chave e Papel |
| :--- | :--- | :--- |
| **Pessoas (4)** | `persons` | `person_id` — docentes FEA-USP (`is_fea_faculty = 1`) e orientandos/autores vinculados, com nome, departamento (`department_code`), IDs diretos (`orcid`, `openalex_id`, `lattes_id`), URLs tipadas (`profile_url`, `lattes_url`, `photo_url`, `website_url`, `google_scholar_url`, `repec_url`, `linkedin_url`), taxonomia (`primary_topic`, `primary_field`, `primary_domain`, `topics_summary`), histórico consolidado (`educations_summary`, `fundings_summary`), métricas e `consistency_score` |
| | `person_aliases` | `alias_id` — variantes nominais (`UNIQUE (person_id, normalized_name)`) seguras contra homônimos |
| | `person_affiliations` | `affiliation_id` — histórico datado de vínculos, cargos departamentais, chefias, conselhos e empregos externos |
| | `person_yearly_metrics` | `(person_id, source_system, year)` — série histórica anual (`works_count`, `oa_works_count`, `cited_by_count`) |
| **Produção & Periódicos (4)** | `venues` | `venue_id` — periódicos, anais e editoras com `issn`, `eissn`, `openalex_id`, `qualis_stratum`, `sjr_quartile` e `sjr_score` diretamente na entidade |
| | `works` | `work_id` — obras acadêmicas e teses (`work_type = 'thesis'`), com `title`, `publication_year`, `doi`, `openalex_id`, `isbn`, `pmcid`, `arxiv_id`, `retrieval_status`, `abstract`, `abstract_source`, atributos de tese (`degree_level`, `program_name`, `defense_date`), campos de texto consolidados (`keywords`, `jel_codes`, `primary_topic`, `topics`, `sdgs`, `grants`, `referenced_works`) e `fwci` |
| | `work_contributions` | `contribution_id` — relaciona `works` ↔ `persons` com `role IN ('author', 'advisor', 'co_advisor')`, ordem, grafia original (`raw_person_name`) e método de match |
| | `work_files` | `work_file_id` — arquivos locais (PDF/XML/HTML/TXT), SHA-256, tamanho, método/fonte de download e contagens extraídas |
| **Ensino (3)** | `courses` | `(course_code, version_number)` — ementas de graduação (`jupiterweb`) e pós (`janus`) |
| | `course_offerings` | `(course_code, offering_code)` — turmas oferecidas, ano/período e horário consolidado em `schedule_text` |
| | `course_instructors` | `instructor_id` — docentes responsáveis por ementa e ministrantes de turmas (`version_responsible`, `offering_instructor`, `offering_responsible`) |
| **Proveniência & Coleta (2)** | `source_records` | `source_record_id` — trilha universal de evidência por fonte original (`subject_type`, `subject_id`, `source_system`, `source_key`, `source_url`, `raw_label`, `id_provider`, `external_id`, `detail`) |
| | `collection_tasks` | `task_id` — registro operacional por `run_id` e `pipeline_stage`, controlando `collected`, `no_data` e `not_collected` |

---

## 2. Três Views Analíticas para Cruzamento Direto

Definidas em [`sql_schema.py`](../packages/academic-core/src/academic_core/sql_schema.py) para consultar o banco sem precisar reconstruir pivôs nem causar *fan-out* cartesiano:

1. **`v_faculty_works`**: cruza `persons` × `work_contributions` × `works` × `LEFT JOIN venues`, expondo docente, departamento, ORCID, papel (`author`/`advisor`/`co_advisor`), título, ano, DOI, periódico, Qualis/SJR, citações, FWCI, OA e `retrieval_status`.
2. **`v_mentorships`**: cruza teses (`works WHERE work_type = 'thesis'`) entre orientador (`advisor`/`co_advisor`) e discente (`author`), incluindo `subsequent_work_count` e `advisor_coauthored_work_count`.
3. **`v_faculty_summary`**: agregação sem *fan-out* via CTEs independentes sobre `persons WHERE is_fea_faculty = 1 AND is_student_representative = 0` (`work_count`, `open_access_work_count`, `qualis_a_work_count`, `masters_advised_count`, `doctorates_advised_count`, `course_count`).

*(Também disponível em Python via [`query_department_faculty_summary`](../packages/academic-core/src/academic_core/queries.py) para recorte temporal parametrizado.)*

---

## 3. Rastreabilidade em 3 Camadas

1. **Registro e IDs secundários por fonte original (`source_records`):** toda fonte (`fea_portal`, `orcid`, `openalex`, `crossref`, `scielo`, `usp_bdpi`, `jupiterweb`, `janus`, `teses_usp`, `capes`, `bdta_usp`, `local_fulltext`, `qualis`, `sjr`, etc.) registra `source_key`, `source_url`, `raw_label`, `id_provider`, `external_id`, `detail`, `first_seen_at` e `last_seen_at` via [`record_source_evidence`](../packages/academic-core/src/academic_core/provenance.py).
2. **Origem de descoberta e resumo (`discovery_source` + `works.abstract_source`):** `persons`, `venues` e `works` mantêm `discovery_source`, enquanto `works.abstract_source` registra a fonte vencedora do resumo sem armazenar mapas JSON.
3. **Fatos imutáveis na ponta (`raw_*` + `source_system`):** `work_contributions.raw_person_name`, `person_affiliations.role_label`, `course_instructors.raw_instructor_name` e `work_files.source_url` preservam exatamente o que foi observado na origem.

---

## 4. Resolução de Pessoas Segura para Homônimos e Migração Automática

- [`PersonResolver`](../packages/academic-core/src/academic_core/person_resolution.py) resolve menções em 3 etapas com cache *write-through* por sessão (`PersonResolutionCache`):
  1. ID externo exato (`orcid`, `openalex_id`, `lattes_id` ou secundários indexados em `source_records (subject_type, id_provider, external_id)`);
  2. `person_aliases.normalized_name` + contexto departamental (`department_code`) e janela temporal (`year_window`), retornando `None` se dois homônimos empatarem sem contexto e `allow_create=False`;
  3. Correspondência difusa conservadora (`names_match_compatible` + `SequenceMatcher`) com margem mínima em relação ao segundo colocado.
- Bancos no esquema anterior de 53 tabelas ou com colunas `*_json` são migrados automaticamente sem perda de dados por [`migrate_v53_database_if_needed`](../packages/academic-core/src/academic_core/schema_migration/__init__.py) e [`migrate_json_v13_database_if_needed`](../packages/academic-core/src/academic_core/schema_migration/__init__.py), criando backup prévio (`*.v53_backup.sqlite` / `*.pre_nojson_backup.sqlite`). Regras de conversão e garantias em [schema_migration.md](schema_migration.md).
