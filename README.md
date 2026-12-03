# IC — FEA-USP Academic Research Pipeline

Modular Python `uv` workspace monorepo for collecting, archiving, processing, and analyzing historical faculty, courses, and scientific publications from FEA-USP.

## Workspace Layout

```text
.
├── pyproject.toml                  # uv workspace root + pytest/ruff/mypy config
├── config.toml                     # Single shared pipeline configuration
├── docs/architecture.md            # Data flow, SQLite schema, and extension guide
├── packages/
│   ├── ic-core/                    # Shared config, logging, text/DOI/date normalization, SQLite schema, HTTP cache
│   ├── ic-faculty/                 # Stage 1: FEA portal, JúpiterWeb, Wayback, Transparência, OpenAlex works
│   └── ic-publications/            # Stage 2: Multi-source full-text resolver, anti-stub validator, DOI archiver
├── tests/                          # Fast, offline unit & pipeline tests
├── cache/                          # Runtime HTTP cache & raw downloaded files (gitignored)
├── data/                           # Unified SQLite DB (gitignored)
└── logs/                           # Timestamped DEBUG logs (gitignored)
```

Future stages (`packages/ic-processing/`, `packages/ic-analysis/`) plug directly into `packages/*` and share `ic-core` and `data/fea_usp_docentes.sqlite`.

## Quick Start (`uv`)

```bash
# Install core workspace packages
uv sync

# Optional: include Playwright browser fallback for JS/SPA publishers
uv sync --extra browser
uv run playwright install chromium

# Stage 1 — Collect faculty, disciplines, institutional history, and OpenAlex works
uv run ic-faculty
uv run ic-faculty --departamento-slug administracao --departamento-nome Administração --prefixo-jupiter EAD
uv run ic-faculty --nome-filtro "Azzoni" --skip-wayback

# Stage 2 — Resolve and download full-text publications (PDF/XML/HTML) by DOI
uv run ic-publications --list-sources
uv run ic-publications --min-year 2024 --limit 50
uv run ic-publications --retry-metadata-only --no-playwright
uv run ic-publications --docente "Azzoni" --only-sources openalex,unpaywall,capes

# Run tests and linters
uv run pytest
uv run ruff check packages tests
```

See [docs/architecture.md](docs/architecture.md) for the database schema, layered download strategy, and instructions for adding new sources or pipeline stages.
# ic
# ic
