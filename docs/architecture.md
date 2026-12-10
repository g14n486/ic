# Architecture & Extension Guide

Concise reference map for humans and AI assistants navigating the monorepo. For the 13-table relational model, 3 analytical views, and 3-layer provenance specification, see [data_model.md](data_model.md). For root-cause performance diagnostics and offline migration metrics, see [engineering_audit_log.md](engineering_audit_log.md). For academic justification, neutral sampling criteria, extraction mechanics, and validity limitations, see [methodology.md](methodology.md). For source credibility hierarchy, false-positive probabilities, and audit SQL recipes, see [reliability_audit.md](reliability_audit.md). For all consistency and completeness scoring formulas and control metrics, see [consistency_score.md](consistency_score.md).

## Pipeline Overview

```mermaid
flowchart LR
    C["config.toml + academic-core"] --> S1["Stage 1: faculty-collector"]
    S1 --> DB[("data/fea_usp_docentes.sqlite (WAL)")]
    DB --> S2["Stage 2: publication-collector"]
    S2 --> DB
    S2 --> RAW[("cache/publications/raw/<year>/<category>/<doi>.<ext>")]
    DB --> S3["Stage 3: text-processing"]
    RAW --> S3
    S3 --> DB
    DB -.-> S4["Stage 4 (planned): empirical-analysis"]
```

## Clean Code Package Boundaries

Every package has a single cohesive responsibility and strict unidirectional dependency rules (enforced automatically by `TestPackageBoundaries` in [test_text_processing.py](../tests/test_text_processing.py)):

| Package | Allowed Workspace Imports | Responsibility | Public Entry Points |
|---|---|---|---|
| `academic-core` | *(none)* | TOML config, logging, normalization + `normalize_external_id`, pure canonical mappings ([`domain_mappings.py`](../packages/academic-core/src/academic_core/domain_mappings.py)), native `float` scoring, 13-table SQLite `STRICT` schema + 3 analytical views ([`sql_schema.py`](../packages/academic-core/src/academic_core/sql_schema.py)), automatic v53→v13 migration ([`schema_migration/`](../packages/academic-core/src/academic_core/schema_migration/__init__.py)), 3-layer provenance helpers ([`provenance.py`](../packages/academic-core/src/academic_core/provenance.py)), session-cached [`PersonResolver`](../packages/academic-core/src/academic_core/person_resolution.py), `sqlite_unit_of_work` + `checkpoint_wal`, fan-out-free `queries.py`, atomic per-service `ServiceQuotaGuard`, `HostCircuitBreaker`, batch `CollectionRunTracker`, `capes_catalog`, `audit`, persistent `zlib`-compressed `HttpCache` | `academic_core.domain_mappings`, `academic_core.db`, `academic_core.sql_schema`, `academic_core.schema_migration`, `academic_core.provenance`, `academic_core.person_resolution`, `academic_core.queries`, `academic_core.collection_tracking`, `academic_core.capes_catalog`, `academic_core.http`, `academic_core.scoring`, `academic_core.audit`, `academic_core.text`, `academic_core.config` |
| `faculty-collector` | `academic-core` | Stage 1 fast-first collectors with concurrent fetch-parse / single-writer batch commit, precompiled XPath/regex parsers, lean cached `list_faculty_targets`, fail-fast `not_collected` tracking & `--recollect-all`; repository decomposed into [`FacultyStore`](../packages/faculty-collector/src/faculty_collector/faculty_store.py), [`CourseStore`](../packages/faculty-collector/src/faculty_collector/course_store.py), [`WorkStore`](../packages/faculty-collector/src/faculty_collector/work_store.py), and [`FacultyQueries`](../packages/faculty-collector/src/faculty_collector/faculty_queries.py) behind the `FacultyRepository` facade | CLI `collect-faculty`, `faculty_collector.FacultyPipeline`, `faculty_collector.FacultyRepository`, `faculty_collector.faculty_store`, `faculty_collector.course_store`, `faculty_collector.work_store`, `faculty_collector.faculty_queries` |
| `publication-collector` | `academic-core` | Stage 2 two-pass collector: direct `select_targets` over `works`/`venues`/`work_contributions`, OpenAlex `\|` batch prefetch, pooled HTTP adapters with per-host throttling, streaming `%PDF-` staging + incremental SHA-256 (`storage.py`), CAPES USP JSONL fast-path (`capes_usp_<ano>.jsonl`) + `O(1)` streaming CSV fallback; (1) 14 parallel APIs & repositories with shared `ServiceQuotaGuard`/`HostCircuitBreaker` → (2) sequential `web_scraper`/`curl_cffi`/Playwright fallback; per-target `skipped_sources` isolation (`downloaded` / `metadata_only` / `not_collected`) & batch persistence (`save_outcomes_batch`) | CLI `collect-publications`, `publication_collector.PublicationsPipeline`, `publication_collector.PublicationRepository`, `publication_collector.downloader` |
| `text-processing` | `academic-core` | Stage 3 offline enrichment: SQL `ROW_NUMBER()` per-work deduplication + lean 4-tuples, `ProcessPoolExecutor` extraction (with `ThreadPoolExecutor` sandbox fallback) of `abstract`/`resumo`, `abstract_source`, `keywords`, `jel_codes`, `work_files` page/word counts + single-transaction `venues` Qualis/SJR updates (`qualis_stratum`, `sjr_quartile`, `sjr_score`) | CLI `process-texts`, `text_processing.TextProcessingPipeline`, `text_processing.JournalRankingLookup`, `text_processing.extract_document_metadata` |
| `research-audit` | `academic-core` | Research-quality audits (`mode=ro`, except `rescore --apply`, which backs up the database and rewrites only the consistency scores): coverage and bias indicators, failure semantics (transient / permanent / defect), homonym screening with a transparent lexicon, reproducible blind gold-set sampling with Wilson intervals, and CI-usable quality gates (exit code 3). See [qualidade/](qualidade/README.md). | `research_audit.coverage`, `research_audit.attribution`, `research_audit.gold`, `research_audit.gates`, `research_audit.cli` (`audit-research`) |

## Simplified SQLite `STRICT` Schema (`data/fea_usp_docentes.sqlite`)

Managed in [`sql_schema.py`](../packages/academic-core/src/academic_core/sql_schema.py) and [`db.py`](../packages/academic-core/src/academic_core/db.py) (**WAL** mode, `synchronous = NORMAL`, `foreign_keys = ON`, **13 `STRICT` tables** and **3 analytical views**, zero JSON columns, native `REAL` metrics/scores). Legacy 53-table or JSON-v13 databases are automatically backed up (`*.v53_backup.sqlite` / `*.pre_nojson_backup.sqlite`) and migrated losslessly by [`schema_migration/`](../packages/academic-core/src/academic_core/schema_migration/__init__.py).

- **Persons & Career:** `persons`, `person_aliases`, `person_affiliations`, `person_yearly_metrics`.
- **Works, Venues & Files:** `venues`, `works`, `work_contributions` (authors + thesis advisors/co-advisors), `work_files`.
- **Courses & Teaching:** `courses`, `course_offerings`, `course_instructors`.
- **Provenance & Telemetry:** `source_records` (original source keys, URLs, raw labels, typed secondary external IDs `id_provider`/`external_id`, `detail`), `collection_tasks` (`collected`, `no_data`, `not_collected` with `run_id` and `pipeline_stage`).
- **Analytical Views:** `v_faculty_works`, `v_mentorships`, `v_faculty_summary`. See [data_model.md](data_model.md) for the complete schema and provenance details.

## Fast-First Collection Order

1. **Stage 1 (`FacultyPipeline`):** `fea_portal` → `orcid_identities` → `openalex` (`author_bibliometrics` → batched `publication_catalog`) → `orcid_works` → `usp_bdpi_publications` (with `HostCircuitBreaker`) → `jupiterweb` → `janus` → `student_mentorships` → `usp_dissertations_openalex` → `student_publications`. Reads use cached `list_faculty_targets` projections; `orcid`, `usp_bdpi`, `mentorships`, and `fea_portal` fetch/parse concurrently in thread pools and commit in a single writer `repo.transaction()` + `record_tasks_batch` using `PersonResolutionCache`, ending with `checkpoint_wal`.
2. **Stage 2 (`PublicationsPipeline`):** selects pending works directly from `works`/`venues`, batch-prefetches OpenAlex works (`filter=openalex:...|...` / `doi:...`), runs Pass 1 (`ThreadPoolExecutor`, `HTTPAdapter(pool_maxsize=32)`, atomic per-service `ServiceQuotaGuard`, streaming `.staging/*.part` PDF SHA-256) and Pass 2 fallback (per-host `_host_next_ts` throttling), persists via `save_outcomes_batch`, and truncates WAL on exit.
3. **Stage 3 (`TextProcessingPipeline`):** selects deduplicated work targets (`ROW_NUMBER()` over `work_files` before `LIMIT`) as lean 4-tuples, extracts bodies via `ProcessPoolExecutor` (falling back cleanly to `ThreadPoolExecutor`), and commits `save_extracted_metadata_batch` + `apply_journal_rankings` inside a single `sqlite_unit_of_work` transaction followed by `checkpoint_wal`.

## Adding a New Publication Source

Create `packages/publication-collector/src/publication_collector/sources/<name>.py` implementing `BaseSource` with `@register_source`. It is auto-discovered immediately (`uv run collect-publications --list-sources`) and configurable under `[publications.sources.<name>]` in `config.toml`.
