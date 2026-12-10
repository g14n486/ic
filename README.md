# FEA-USP Economics Academic Research Pipeline

Modular Python `uv` workspace monorepo for collecting, archiving, processing, and analyzing historical faculty, courses, and scientific publications from the Department of Economics at FEA-USP.

## Workspace Layout

```text
.
├── pyproject.toml                  # uv workspace root + pytest/ruff/mypy config
├── config.toml                     # Single shared pipeline configuration
├── faculty_overrides.toml          # Curated cross-source aliases and deterministic API ID pins
├── docs/
│   ├── master_plan_and_context.md  # Master context & optimization audit notes
│   ├── data_model.md               # Simplified 13-table STRICT relational model, 3 views & provenance
│   ├── engineering_audit_log.md    # Root-cause diagnostics, fail-fast quota tracking & migration audit log
│   ├── qualidade/                  # Data coverage, error taxonomy, bias catalogue, validation protocol & plan (START HERE before citing any number)
│   ├── schema_migration.md         # Legacy schema detection, atomic migration guarantees & conversion rules
│   ├── methodology.md              # Academic methodology, neutral sampling, sources & limitations
│   ├── reliability_audit.md        # Credibility order, false-positive guards, audit & SQL filters
│   ├── consistency_score.md        # Consistency [-1, 1] & completeness [0, 1] formulas & control metrics
│   └── architecture.md             # Data flow, SQLite WAL STRICT schema, package boundaries & extension guide
├── packages/
│   ├── academic-core/              # 13-table STRICT schema, PersonResolver, provenance, QuotaGuard, Tracker, CAPES
│   ├── faculty-collector/          # Stage 1: FEA portal, ORCID, OpenAlex (batched), BDPI, JúpiterWeb, Janus, mentorships
│   ├── publication-collector/      # Stage 2: 15-source full-text resolver, batch OpenAlex prefetch, per-work skipped_sources
│   ├── text-processing/            # Stage 3: Parallel PDF/HTML/XML/TXT extraction + Qualis/SJR enrichment on venues
│   └── research-audit/             # Read-only audits: coverage, bias indicators, attribution screening, gold-set validation, quality gates
├── tests/                          # Fast, offline unit, pipeline, migration & AST boundary tests (fixtures/ = legacy v53 DDL)
├── cache/                          # Runtime HTTP cache & raw downloaded files (gitignored)
├── data/                           # Unified SQLite DB (gitignored)
└── logs/                           # Timestamped DEBUG logs (gitignored)
```

Future empirical analysis stages plug into `packages/*`, sharing `academic-core` and `data/fea_usp_docentes.sqlite` under strict unidirectional layer boundaries.

## Quick Start (`uv`)

```bash
# Install core workspace packages
uv sync

# Optional: include Playwright browser fallback for JS/SPA publishers
uv sync --extra browser
uv run playwright install chromium

# Stage 1 — Collect faculty, ORCID career, OpenAlex bibliometrics/works, disciplines, and mentorships
uv run collect-faculty
uv run collect-faculty --departamento-slug administracao --departamento-nome Administração --prefixo-jupiter EAD
uv run collect-faculty --nome-filtro "Azzoni" --skip-janus
uv run collect-faculty --recollect-all

# Stage 2 — Resolve DOIs, enrich metadata/books, and download full-text publications (PDF/XML/HTML)
uv run collect-publications --list-sources
uv run collect-publications --min-year 2024 --limit 50
uv run collect-publications --retry-not-collected --no-playwright
uv run collect-publications --retry-metadata-only --no-playwright
uv run collect-publications --docente "Azzoni" --only-sources openalex,unpaywall,scielo,capes

# Stage 3 — Extract abstracts/keywords/JEL from archived files and apply Qualis/SJR rankings
uv run process-texts --workers 4
uv run process-texts --workers 4 --qualis-csv path/to/qualis.csv --sjr-csv path/to/sjr.csv

# Audit data quality (read-only; see docs/qualidade/): coverage, bias indicators, homonym screening, gold set
uv run audit-research coverage --output reports/qualidade/cobertura.md --min-openalex-recall 0.8
uv run audit-research attribution --output reports/qualidade/atribuicao.md
uv run audit-research identity --output reports/qualidade/identidade.md --review-sheet data/gold/revisao_identidade.csv
uv run audit-research rescore --output reports/qualidade/rescore.md   # dry run; add --apply to back up and write scores
uv run audit-research gold-sample --size 200 --seed 20261209 --output data/gold/amostra.csv

# Run tests and linters
uv run pytest
uv run ruff check --ignore E501 packages tests
```

See [docs/data_model.md](docs/data_model.md) for the 13-table `STRICT` schema, analytical views (`v_faculty_works`, `v_mentorships`, `v_faculty_summary`), and 3-layer source provenance model, [docs/engineering_audit_log.md](docs/engineering_audit_log.md) for performance diagnostics, [docs/methodology.md](docs/methodology.md) for extraction mechanics, [docs/consistency_score.md](docs/consistency_score.md) for consistency and completeness scoring formulas, [docs/reliability_audit.md](docs/reliability_audit.md) for source credibility ranking and SQL filtering recipes, [docs/qualidade/README.md](docs/qualidade/README.md) for coverage, silent errors, bias and the validation plan (read before citing any number), [docs/schema_migration.md](docs/schema_migration.md) for legacy database migration, and [docs/architecture.md](docs/architecture.md) for package boundaries and extension guide.
