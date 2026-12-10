# Consistency, Completeness & Control Metrics

All numeric quality and control metrics are implemented deterministically in [scoring.py](../packages/academic-core/src/academic_core/scoring.py) and aggregated by [audit.py](../packages/academic-core/src/academic_core/audit.py):

- **Consistency Scores (`consistency_score` in `[-1.0, 1.0]`, `REAL` in the 13-table `STRICT` schema):** measure **how well the stored attribution is supported by evidence**: for `persons`, whether the stored identifiers really name that person (§2.4); for `works`, provenance of the record plus the trust in whoever it is credited to (§2.2). They are **not** a probability of correctness and have **not yet been calibrated** against an annotated gold set (decision D1). Stored on `persons.consistency_score`, `works.consistency_score` and `work_contributions.match_confidence`.
- **Completeness Scores (`completeness_score` in `[0.0, 1.0]`):** measure **data richness / coverage** of a record. They are computed on projection and not stored.

> **Where each score is computed.** Collection assigns a first score (`faculty_store`, `work_store`, `repository`). Collection never *raises* a stored score. `audit-research rescore` (dry run by default; `--apply` backs the database up first) recomputes persons and works from the audit evidence, which is how the audit flags (taxonomy E6) reach the persisted value. **Run it after every collection.** Details in [qualidade/registro_de_correcoes.md](qualidade/registro_de_correcoes.md) (C10–C12).

---

## 1. Consistency Score Bands (`[-1.0, 1.0]`)

| Band (`audit.py`) | Interval | Meaning | Recommended Use in Analysis |
| --- | --- | --- | --- |
| `high_>=0.7` | **`[0.70, 1.00]`** | **High consistency** — deterministic ID (pin/ORCID), verified USP/FEA institutional context, or DOI-backed authoritative publication | Safe default for primary statistical runs |
| `moderate_0.3_to_0.7` | **`[0.30, 0.70)`** | **Moderate consistency** — strong name match, institutional repository/thesis without DOI, or validated fallback scrape | Include in broader robustness checks |
| `low_0.0_to_0.3` | **`[0.00, 0.30)`** | **Low / Unmatched** — weak partial match or unresolved author (`0.00` = unmatched) | Inspect or exclude unless verified |
| `inconsistent_<0.0` | **`[-1.00, 0.00)`** | **Inconsistent / Review recommended** — conflicting signals (e.g., non-economics homonym, unverified institution, or flagged author) | Exclude from main sample until manually verified |

---

## 2. Consistency Score Formulas

### 2.1 Faculty Match Formula (`compute_faculty_consistency_score`)

$$\text{score} = \text{clamp}\big(B_{\text{id}} + W_{\text{inst}} + W_{\text{domain}} + W_{\text{year}}, -1.0, 1.0\big)$$

*(Clamped to `[-1.0, 1.0]` and rounded to 3 decimals via `clamp_score`. If `identity_source == "unmatched"`, returns `0.0`.)*

| Component | Condition | Weight |
| --- | --- | ---: |
| **Identity base ($B_{\text{id}}$)** | `pinned` (`faculty_overrides.toml`) | `+0.80` |
| | `orcid` (exact ORCID match) | `+0.70` |
| | `name_exact` (exact normalized full name) | `+0.35` |
| | `name_variant` (compatible shortened/middle-initial variant; default fallback weight) | `+0.20` |
| | `unmatched` | `0.00` |
| **Institution ($W_{\text{inst}}$)** | USP affiliation confirmed (`True`) | `+0.25` |
| | Explicitly non-USP (`False`) | `-0.25` |
| | Unknown (`None`) | `0.00` |
| **Domain ($W_{\text{domain}}$)** | Economics / Business / Accounting / Social Sciences (`True`) | `+0.25` |
| | Contradictory non-economics domain (`False`, e.g., Engineering) | `-0.75` |
| | Unknown (`None`) | `0.00` |
| **Year overlap ($W_{\text{year}}$)** | Active career years overlap (`True`) | `+0.10` |
| | Disjoint career window (`False`) | `-0.15` |
| | Unknown (`None`) | `0.00` |

**Worked Examples (Faculty):**
- **ORCID exact + Economics domain + USP:** `0.70 + 0.25 + 0.25 = 1.00` (clamped from `1.20`)
- **Pinned in `faculty_overrides.toml` (no extra metadata):** `0.80`
- **Name exact + USP + Economics + Year overlap:** `0.35 + 0.25 + 0.25 + 0.10 = 0.95`
- **Name variant + non-USP + unknown domain:** `0.20 - 0.25 = -0.05` (flagged inconsistent)
- **ORCID match pointing to a Robotics homonym:** `0.70 - 0.75 = -0.05` (flagged inconsistent)

---

### 2.2 Publication Formula (`compute_publication_consistency_score`)

$$\text{score} = \text{clamp}\big(B_{\text{ident}} + W_{\text{author}} + W_{\text{source}} + W_{\text{corroboration}} - P_{\text{scraper}} - P_{\text{title\_only}} - P_{\text{doi\_title}} - P_{\text{date}} - P_{\text{off\_topic}}, -1.0, 1.0\big)$$

| Component | Condition | Weight |
| --- | --- | ---: |
| **Identifier base ($B_{\text{ident}}$)** | Has valid DOI or institutional USP/BDPI/Teses handle | `+0.50` |
| | Neither DOI nor institutional handle | `+0.10` |
| **Author/mentor signal ($W_{\text{author}}$)** | Linked `faculty.consistency_score >= 0.50` (or `None`) | `+0.30` |
| | `0.00 <= faculty.consistency_score < 0.50` | `+0.10` |
| | `faculty.consistency_score < 0.00` | `-0.70` |
| **Authoritative source ($W_{\text{source}}$)** | From API / institutional repository (OpenAlex, Crossref, Unpaywall, SciELO, BDPI, Teses USP, CAPES, RePEc, ORCID, DOAB, etc.) | `+0.20` |
| **Fallback scraper penalty ($P_{\text{scraper}}$)** | Retrieved via `web_scraper` or `playwright` fallback | `-0.10` |
| **Title-only match penalty ($P_{\text{title\_only}}$)** | Matched only by title similarity in `_TITLE_MATCH_SOURCES` (`usp_bdpi`, `capes`, `repec`, `semantic_scholar`, `doab`, `google_books`, `open_library`) without a DOI | `-0.15` |
| **DOI resolved by title penalty ($P_{\text{doi\_title}}$)** | Missing DOI later backfilled via `crossref_title` bibliographic title/author/year lookup | `-0.05` |
| **Missing date penalty ($P_{\text{date}}$)** | `publication_date` is missing/empty | `-0.10` |
| **Corroboration ($W_{\text{corroboration}}$)** | The work is reported by **two or more** distinct `source_records.source_system` | `+0.10` |
| **Off-topic penalty ($P_{\text{off\_topic}}$)** | Topic text carries clinical/laboratory/engineering vocabulary (`research_audit.lexicon`), the typical sign of a homonym's work | `-0.50` |

In `rescore`, the "author signal" uses the **best-supported faculty member credited with the work** (`max` of the person scores in §2.4; neutral when no faculty member is credited). Corroboration only separates records that are not already capped at `1.00`: a DOI-backed work from a trusted author is `1.00` with or without it.

**Worked Examples (Publications):**
- **DOI + high-consistency author + API source:** `0.50 + 0.30 + 0.20 = 1.00`
- **DOI resolved via `crossref_title` + high-consistency author + API source:** `0.50 + 0.30 + 0.20 - 0.05 = 0.95`
- **No DOI + high-consistency author + API working paper:** `0.10 + 0.30 + 0.20 = 0.60`
- **No DOI + title-match-only + fallback scraper + high-consistency author:** `0.10 + 0.30 + 0.20 - 0.10 - 0.15 = 0.35`
- **No DOI + negative-consistency author (`< 0.0`):** `0.10 - 0.70 + 0.20 = -0.40`

---

### 2.3 Mentor–Student Thesis Formula (`compute_mentorship_consistency_score`)

$$\text{score} = \text{clamp}\big(B_{\text{mentor}} + W_{\text{unit}} + W_{\text{degree}} + W_{\text{year}} - P_{\text{mentor\_flag}}, -1.0, 1.0\big)$$

| Component | Condition | Weight |
| --- | --- | ---: |
| **Mentor match ($B_{\text{mentor}}$)** | Exact normalized mentor name match | `+0.45` |
| | Compatible shortened/variant mentor name match | `+0.25` |
| **Institutional unit ($W_{\text{unit}}$)** | Verified FEA/USP unit (`teses.usp.br` / USP CAPES / `bdta.abcd.usp.br`) | `+0.25` |
| | Unverified institutional unit | `-0.20` |
| **Degree level ($W_{\text{degree}}$)** | Known (`graduacao_tcc`, `mestrado`, `doutorado`, `livre_docencia`) | `+0.15` |
| **Defense year ($W_{\text{year}}$)** | Known defense/base year | `+0.15` |
| **Mentor flag ($P_{\text{mentor\_flag}}$)** | Linked mentor's `faculty.consistency_score < 0.0` | `-0.30` |

---

### 2.4 Person identity score (`compute_person_identity_score`)

$$\text{score} = \text{clamp}\big(B_{\text{ids}} + 0.15\cdot\min(S, 2) - 0.45\cdot A, -1.0, 1.0\big)$$

$S$ = independent **supporting** signals and $A$ = independent **signals against**, both from `audit-research identity` (economics career text in ORCID; works free of off-topic vocabulary / non-economics career, author-topic and works off-topic).

| Component | Condition | Value | Why this value |
| --- | --- | ---: | --- |
| **$B_{\text{ids}}$** | no ORCID, OpenAlex or Lattes id | `0.35` | Same weight as an exact name match (§2.1): a name alone is weak evidence |
| | one identifier | `0.55` | An id is one registry's claim, not proof that it names this person |
| | two or more identifiers | `0.65` | Agreement between registries is stronger, still unverified |
| **Support** | each confirmation, at most 2 counted | `+0.15` | Confirmations are correlated (they derive from the same author id), so they saturate |
| **Against** | each contradiction | `-0.45` | Two contradictions must push even a fully identified person below `0` (band *inconsistent*) |

**Examples:** ORCID + OpenAlex + economics career + clean works = `0.95`; ORCID + OpenAlex with no signal either way = `0.65`; ORCID + OpenAlex with one signal against = `0.20`; the three signals against of a likely homonym = `-0.70`; no identifier and no signal = `0.35`.

**Reading the result.** A person needs *confirmation* to reach the high band (`>= 0.70`): identifiers alone give at most `0.65`. In the 2026-12-09 database, 83 of 133 faculty are in the moderate band because the audit had **insufficient evidence** for them (85 faculty), not because anything points against them ([relatório](../reports/qualidade/rescore_2026-12-09.md)).

**Limits (read before filtering by this score).**
- The weights are **documented judgments**, not fitted values. Calibration needs the annotated gold set (D1/D10); until then use the score to *order* review, never as a probability.
- Signals against come from a screening instrument whose precision is unmeasured (E13), and two of its three signals share the OpenAlex author id.
- `faculty_overrides.toml` pins are not yet an input (a pin is human confirmation and should count as support; D3).
- `work_contributions.match_confidence` is still constant per method (E3); it is not recomputed.

---

## 3. Completeness Score Formulas (`[0.0, 1.0]`)

All completeness scores are clamped to `[0.0, 1.0]` and rounded to 3 decimals via `clamp_unit_score`.

### 3.1 Completeness Control Bands (`audit.py`)

| Band (`audit.py`) | Interval | Interpretation |
| --- | --- | --- |
| `complete_>=0.80` | **`[0.80, 1.00]`** | **Complete** — rich metadata, identifiers, topics/subjects, and (for publications) abstract + full text |
| `substantial_0.50_to_0.80` | **`[0.50, 0.80)`** | **Substantial** — core bibliographic profile and identifiers present; missing secondary enrichment or full text |
| `partial_0.25_to_0.50` | **`[0.25, 0.50)`** | **Partial** — basic stub with limited identifiers or missing abstract/metrics |
| `minimal_<0.25` | **`[0.00, 0.25)`** | **Minimal** — sparse name/title-only record needing enrichment |

### 3.2 Faculty Completeness Formula (`compute_faculty_completeness_score`)

$$\text{score} = \text{clamp\_unit}\big(W_{\text{inst}} + W_{\text{ids}} + W_{\text{biblio}} + W_{\text{topics}} + W_{\text{career}}\big)$$

| Dimension (Max) | Condition | Weight |
| --- | --- | ---: |
| **Institutional profile ($W_{\text{inst}}$, max `0.20`)** | `departamento` populated | `+0.10` |
| | Any of `titulacao`, `categoria_principal`, `bio`, `email` populated | `+0.10` |
| **External identifiers ($W_{\text{ids}}$, max `0.30`)** | `openalex_id` populated | `+0.15` |
| | `orcid_url` populated | `+0.10` |
| | Any of `lattes_url`, `repec_url`, `google_scholar_url` populated | `+0.05` |
| **Bibliometrics ($W_{\text{biblio}}$, max `0.20`)** | `works_count_openalex` is not `None` | `+0.10` |
| | `h_index` is not `None` | `+0.10` |
| **Research topics ($W_{\text{topics}}$, max `0.15`)** | `primary_topic` or `topics_summary` populated | `+0.15` |
| **Career timeline ($W_{\text{career}}$, max `0.15`)** | Any of `affiliations_summary`, `educations_summary`, `employments_summary` populated, or `first_seen_year` is not `None` | `+0.15` |

### 3.3 Publication Completeness Formula (`compute_publication_completeness_score`)

$$\text{score} = \text{clamp\_unit}\big(W_{\text{core}} + W_{\text{ident}} + W_{\text{abstract}} + W_{\text{subjects}} + W_{\text{fulltext}} + W_{\text{impact}}\big)$$

| Dimension (Max) | Condition | Weight |
| --- | --- | ---: |
| **Core citation ($W_{\text{core}}$, max `0.20`)** | `title` populated | `+0.08` |
| | `authors` or `fea_authors` populated | `+0.06` |
| | `publication_date` populated **and** (`venue` or `publisher` populated) | `+0.06` |
| **Persistent IDs ($W_{\text{ident}}$, max `0.15`)** | Any of `doi`, `isbn`, `issn`, `openalex_work_id` populated | `+0.15` |
| **Summary / Abstract ($W_{\text{abstract}}$, max `0.25`)** | `abstract` populated | `+0.25` |
| | *(Else, if no `abstract`)* `tldr` populated | `+0.10` |
| **Topical descriptors ($W_{\text{subjects}}$, max `0.15`)** | Any of `keywords`, `primary_topic`, `topics`, `jel_codes` populated | `+0.15` |
| **Full text ($W_{\text{fulltext}}$, max `0.15`)** | `download_status == 'downloaded'` **and** `full_text_extracted == 1` | `+0.15` |
| | *(Else)* `download_status == 'downloaded'` (not yet Stage-3 processed) | `+0.10` |
| **Impact & citations ($W_{\text{impact}}$, max `0.10`)** | `cited_by_count` not `None`, **or** `fwci` not `None`, **or** any of `referenced_works`, `qualis_stratum`, `sjr_quartile` populated | `+0.10` |

---

## 4. Quality Flags (`publications.quality_flags`) & Control Metrics

### Quality Flags
- `no_doi`: publication has no valid DOI.
- `doi_resolved_by_title`: publication previously lacked a DOI and received one via `crossref_title` bibliographic title/author/year lookup (`-0.05` consistency adjustment).
- `title_match_only`: publication without a DOI enriched or downloaded from a title-matching source (`usp_bdpi`, `capes`, `repec`, `semantic_scholar`, `doab`, `google_books`, `open_library`).
- `fallback_scraper`: retrieved via `web_scraper` or `playwright` fallback instead of structured APIs.
- `possible_false_positive_author`: linked faculty member has `faculty.consistency_score < 0.0`.

### Automated Control Metrics (`academic_core.audit.run_database_audit`)
`run_database_audit(db_path)` computes end-to-end pipeline control indicators over the 53-table normalized schema:
- `integrity_check`, `foreign_key_check`, `table_counts`, `entity_counts_by_type`, `pending_match_reviews_count`
- `student_representatives_count` (from `affiliations WHERE affiliation_role_code = 'student_representative'`)
- `faculty_by_consistency_band`, `publications_by_consistency_band`, `review_recommended_faculty`
- `publications_by_status` (from `v_work_retrieval_status`: `downloaded`, `metadata_only`, `not_collected`, `pending`), `publications_by_download_source`, `publications_by_download_method`, `theses_by_degree_level`
- `publication_metadata_coverage` (`with_doi`, `with_abstract`, `with_keywords`, `with_topics`, `with_jel_codes`, `with_isbn_or_issn`, `with_qualis_or_sjr`, `full_text_extracted`)
- `not_collected_summary` (from `v_latest_collection_status`) & `publications_without_doi`

---

## 5. Legacy Migration Mapping

When migrating databases containing the old categorical `match_confidence` column, values convert via `legacy_confidence_to_score`:
- `"deterministic_id"` → `0.95`
- `"high"` → `0.85`
- `"medium"` → `0.45`
- `"unmatched"` → `0.00`
- `"review_recommended"` → `-0.50`

---

## 6. Example Control & Analysis Queries

```sql
-- 1. Distribution by band (current schema)
SELECT CASE WHEN consistency_score >= 0.7 THEN 'high'
            WHEN consistency_score >= 0.3 THEN 'moderate'
            WHEN consistency_score >= 0.0 THEN 'low'
            ELSE 'inconsistent' END AS band,
       COUNT(*) AS works
FROM works GROUP BY band;

-- 2. Faculty baseline corpus: works of faculty whose identity is supported
SELECT w.work_id, w.title, w.publication_year, w.consistency_score
FROM works w
WHERE w.is_faculty_work = 1 AND w.consistency_score >= 0.5;

-- 3. Faculty to review first (lowest identity score)
SELECT person_id, full_name, consistency_score
FROM persons WHERE is_fea_faculty = 1 ORDER BY consistency_score LIMIT 20;
```

> The queries of earlier versions of this document used the 53-table schema (`*_bps`, `external_ids`, `work_authorships`), which no longer exists; see [schema_migration.md](schema_migration.md).
