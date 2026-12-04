# Architecture & Extension Guide

Concise reference map for humans and AI assistants navigating the monorepo. For academic justification, neutral sampling criteria, extraction mechanics, and validity limitations, see [methodology.md](methodology.md). For source credibility hierarchy, false-positive probabilities, and audit SQL recipes, see [reliability_audit.md](reliability_audit.md).

## Pipeline Overview

```mermaid
flowchart LR
    C["config.toml + academic-core"] --> S1["Stage 1: faculty-collector"]
    S1 --> DB[("data/fea_usp_docentes.sqlite")]
    DB --> S2["Stage 2: publication-collector"]
    S2 --> DB
    S2 --> RAW[("cache/publications/raw/<year>/<category>/<doi>.<ext>")]
    DB -.-> S3["Stage 3 (planned): text-processing"]
    RAW -.-> S3
    S3 -.-> S4["Stage 4 (planned): empirical-analysis"]
```

## Package Responsibilities

| Package | Responsibility | Public Entry Points |
|---|---|---|
| `academic-core` | TOML config loading, logging, text/DOI/date normalization, consistency scoring (`[-1, 1]`), unified SQLite schema/migrations, SQLite HTTP cache, rate-limit errors, circuit breaker | `academic_core.config`, `academic_core.db`, `academic_core.http`, `academic_core.scoring`, `academic_core.text`, `academic_core.logging` |
| `faculty-collector` | Isolated collectors separated by information type: FEA-USP directory/profiles, leadership mandates, JúpiterWeb (undergrad), Janus (postgrad), ORCID identities/links/works (`pub.orcid.org`), USP BDPI works, OpenAlex (author bibliometrics, uncapped works catalog, mentored students' subsequent papers), and FEA-USP mentor–student theses (`teses.usp.br`, CAPES, `bdta.abcd.usp.br`) | CLI `collect-faculty`, `faculty_collector.FacultyPipeline`, `faculty_collector.FacultyRepository` |
| `publication-collector` | Two-pass full-text collector: (1) parallel open APIs & repositories → (2) sequential scraping (`curl_cffi`, DOI negotiation, Playwright) with discretionary filters and rate-limit isolation | CLI `collect-publications`, `publication_collector.PublicationsPipeline`, `publication_collector.PublicationRepository` |

## Unified SQLite Schema (`data/fea_usp_docentes.sqlite`)

Managed in one place: `packages/academic-core/src/academic_core/db.py`. All dates use ISO-8601 (`YYYY-MM-DD`, `YYYY-MM`, or `YYYY`).

- `faculty`: One deduplicated row per researcher (`normalized_name` unique) with typed flat URLs (`profile_url`, `website_url`, `lattes_url`, `orcid_url`, `google_scholar_url`, `repec_url`), OpenAlex author metadata (`openalex_id`, `awards_count`, `display_name_alternatives`, `primary_topic`, `primary_field`, `primary_domain`, `topics_summary`, `works_count_openalex`, `cited_by_count_openalex`), and numeric `consistency_score` in `[-1.0, 1.0]` + `match_notes` (raw JSON payloads cached under `cache/faculty/` and `cache/http_cache.sqlite`). Cross-source aliases and ID pins can be configured in `faculty_overrides.toml` (`paths.faculty_overrides`).
- `historical_records`: Long-format timeline table keyed by `(faculty_id, source_name, record_type, source_url, date)` with standardized `faculty_name` / `faculty_normalized_name`, institutional roles, mandates, JúpiterWeb/Janus/Turmas teaching history, and OpenAlex yearly metrics (`works_count`, `oa_works_count`, `cited_by_count`).
- `disciplines`: Deduplicated USP courses `(code, version)` across undergraduate (`level = 'graduacao'` via JúpiterWeb versions, `extra_codes`, and `jupiterweb:turmas`) and postgraduate (`level = 'pos_graduacao'` via Janus syllabi/versions and `janus:turmas` offerings).
- `publications`: Unified table strictly describing each deduplicated work (`dedup_key` unique), with `is_faculty_work` (`0`/`1`), `faculty_id` (populated strictly for faculty authorship), standardized `fea_authors` / `fea_authors_normalized`, `discovery_source`, `keywords`, `publication_category`, flat bibliographic fields (`volume`, `issue`, `first_page`, `last_page`), download status, raw file path, SHA-256, `abstract_source`, `download_source`, `download_method`, numeric `consistency_score` in `[-1.0, 1.0]`, `quality_flags`, and flat `metadata_sources` provenance (full raw Stage 2 metadata/biblio JSON cached in `cache/publications/metadata/<id>.json`).
- `mentorship_links`: Normalized edge table linking `publications(id)` to FEA-USP `faculty(id)` mentors (`UNIQUE(publication_id, mentor_faculty_id, student_normalized_name, degree_level, relation_type)`), storing `mentor_role` (`orientador` | `coorientador`), `student_name`, `student_normalized_name`, `student_faculty_id`, `student_openalex_id`, `student_department` (e.g., `Economia`, `Administração`, `Contabilidade e Atuária`), `student_program`, `degree_level` (`graduacao_tcc` | `mestrado` | `doutorado` | `livre_docencia`), `defense_year`, `relation_type` (`student_thesis` | `student_paper`), `is_mentor_coauthored`, `discovery_source`, and its own mentorship `consistency_score` in `[-1.0, 1.0]`. Normal faculty works have zero rows here.

## Multi-Relation Scenarios & Option 2 Tradeoffs

Separating `mentorship_links` from `publications` (Option 2) avoids silent data loss in four multi-relation scenarios that break a flat single-row design:

1. **Joint mentor + student co-authored papers:** `publications.is_faculty_work` merges with `MAX(existing, incoming)`, so a joint paper retains `is_faculty_work = 1` (`publications.faculty_id` pointing to the faculty author) **and** carries its `mentorship_links` row with `relation_type = 'student_paper'` and `is_mentor_coauthored = 1`.
2. **Multi-degree / multi-mentor students & co-advising (`orientador` + `coorientador`):** Because `mentorship_links` keys on `(publication_id, mentor_faculty_id, student_normalized_name, degree_level, relation_type)`, a student who completed a Mestrado under Prof. A and a Doutorado under Prof. B (or had an orientador and coorientador) keeps **every** mentor edge on their theses and subsequent papers.
3. **Two FEA-USP students co-authoring one paper:** Stored as **1** deduplicated row in `publications` with **2** rows in `mentorship_links` (one per student–mentor pair).
4. **Students who are or become FEA-USP faculty:** `publications.faculty_id` is reserved exclusively for faculty authorship, while `mentorship_links.student_faculty_id` records the student's `faculty.id` without blurring thesis authorship with faculty career output.
5. **SQL fan-out prevention & score isolation:** Joining `publications` directly with `mentorship_links` can return multiple rows for papers with multiple mentorship edges. Stage 2 (`PublicationRepository.select_targets`) prevents target duplication by filtering through `EXISTS (SELECT 1 FROM mentorship_links ml WHERE ml.publication_id = p.id ...)` instead of a raw `LEFT JOIN`. Likewise, Stage 2 updates `publications.consistency_score` only, leaving `mentorship_links.consistency_score` intact. When merging duplicate faculty rows, `FacultyRepository.merge_faculty_records` re-points both `mentorship_links.mentor_faculty_id` and `mentorship_links.student_faculty_id`. For downstream corpus aggregation, use `SELECT DISTINCT p.id ...` when counting unique papers across mentorship filters.

## Layered Publication Resolution (`publication-collector`)

1. **Pass 1 (Credibility-Ordered APIs & Repositories):** Queries primary sources (`openalex`, `unpaywall`) and extended sources in strict credibility order (`crossref`, `usp_bdpi`, `capes`, `semantic_scholar`, `openaire`, `core`). Downloads direct PDFs/XMLs via `requests`, auto-escalating to `curl_cffi` on HTTP `202/403/406/429/503`.
2. **Pass 2 (Sequential Fallback — `web_scraper`):** Runs only on unresolved items: publisher DOI/URL heuristics → landing page meta-refresh & embedded PDF extraction → DOI content negotiation → Playwright headless browser (aborts immediately on CAPTCHA/anti-bot challenges).
3. **Anti-Stub Validation (`validation.py`):** Rejects redirects, paywalls, and HTML/XML/TXT bodies under 250 words so empty stubs never enter `raw/`.
4. **Non-Destructive Provenance (`models.py` + `repository.py`):** Higher-priority sources win; lower-priority sources only fill missing metadata gaps.

## Adding a New Publication Source

Create `packages/publication-collector/src/publication_collector/sources/<name>.py`:

```python
from publication_collector.models import SourceResult
from publication_collector.sources import BaseSource, SourceContext, register_source

@register_source
class MySource(BaseSource):
    name = "my_source"
    description = "Short description"
    tier = "free_api"
    phase = "extended"
    priority = 65
    requires_doi = True

    def fetch(self, ctx: SourceContext) -> SourceResult:
        res = SourceResult(source_name=self.name)
        # Populate res.pdf_urls / res.xml_urls / res.landing_urls / res.meta
        return res
```

It is auto-discovered immediately (`uv run collect-publications --list-sources`) and configurable under `[publications.sources.my_source]` in `config.toml`.

## Adding Future Pipeline Stages

1. Create `packages/<stage-name>/pyproject.toml` depending on `academic-core` (`academic-core = { workspace = true }`).
2. Read `data/fea_usp_docentes.sqlite` via `academic_core.db.open_sqlite` and raw files from `paths.publications_raw_dir`.
3. Register a console script under `[project.scripts]` and add the package name to root `pyproject.toml` dependencies.
4. Keep stage-specific heavy dependencies (e.g., `pymupdf`, `pandas`, `scikit-learn`, `spacy`) scoped to that package's `pyproject.toml`.
