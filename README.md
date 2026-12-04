# FEA-USP Economics Academic Research Pipeline

Modular Python `uv` workspace monorepo for collecting, archiving, processing, and analyzing historical faculty, courses, and scientific publications from the Department of Economics at FEA-USP.

## Workspace Layout

```text
.
├── pyproject.toml                  # uv workspace root + pytest/ruff/mypy config
├── config.toml                     # Single shared pipeline configuration
├── faculty_overrides.toml          # Curated cross-source aliases and deterministic API ID pins
├── docs/
│   ├── methodology.md              # Academic methodology, neutral sampling, sources & limitations
│   ├── reliability_audit.md        # Credibility order, false-positive guards, audit report & SQL filters
│   └── architecture.md             # Data flow, SQLite schema, and extension guide
├── packages/
│   ├── academic-core/              # Shared config, logging, text/DOI/date normalization, SQLite schema, HTTP cache
│   ├── faculty-collector/          # Stage 1: FEA portal, JúpiterWeb, Janus, OpenAlex
│   └── publication-collector/      # Stage 2: Multi-source full-text resolver, anti-stub validator, DOI archiver
├── tests/                          # Fast, offline unit & pipeline tests
├── cache/                          # Runtime HTTP cache & raw downloaded files (gitignored)
├── data/                           # Unified SQLite DB (gitignored)
└── logs/                           # Timestamped DEBUG logs (gitignored)
```

Future analysis stages plug directly into `packages/*` and share `academic-core` and `data/fea_usp_docentes.sqlite`.

## Quick Start (`uv`)

```bash
# Install core workspace packages
uv sync

# Optional: include Playwright browser fallback for JS/SPA publishers
uv sync --extra browser
uv run playwright install chromium

# Stage 1 — Collect faculty, disciplines (grad + postgrad), institutional history, and OpenAlex works
uv run collect-faculty
uv run collect-faculty --departamento-slug administracao --departamento-nome Administração --prefixo-jupiter EAD
uv run collect-faculty --nome-filtro "Azzoni" --skip-janus

# Stage 2 — Resolve and download full-text publications (PDF/XML/HTML) by DOI
uv run collect-publications --list-sources
uv run collect-publications --min-year 2024 --limit 50
uv run collect-publications --retry-metadata-only --no-playwright
uv run collect-publications --docente "Azzoni" --only-sources openalex,unpaywall,capes

# Run tests and linters
uv run pytest
uv run ruff check packages tests
```

See [docs/methodology.md](docs/methodology.md) for the academic justification, neutral sampling design, data extraction mechanics, and limitations, [docs/reliability_audit.md](docs/reliability_audit.md) for source credibility ranking, false-positive audit results, and SQL filtering recipes, and [docs/architecture.md](docs/architecture.md) for the database schema and extension guide.
