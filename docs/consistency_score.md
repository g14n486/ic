# Consistency, Completeness & Control Metrics

All numeric quality and control metrics are implemented deterministically in [scoring.py](../packages/academic-core/src/academic_core/scoring.py) and aggregated by [audit.py](../packages/academic-core/src/academic_core/audit.py):

- **Consistency Scores (`consistency_score` in `[-1.0, 1.0]`, stored in SQLite `STRICT` as exact integer basis points `_bps` in `[-10000, 10000]` via `Decimal`):** measure **entity/provenance reliability**. Stored on `works.consistency_score_bps`, `external_ids.match_confidence_bps`, `work_authorships.match_confidence_bps`, and `thesis_advisors.match_confidence_bps`. Continuous impact metrics use exact integers scaled by `10^3` (`_milli`: `fwci_milli`, `sjr_score_milli`, `two_year_mean_citedness_milli`).
- **Completeness Scores (`completeness_score` in `[0.0, 1.0]`):** measure **data richness / coverage** of a record across institutional, identifier, abstract, topical, full-text, and impact dimensions (computed deterministically on projection/projection views).

> **Zero float storage & score isolation:** No SQLite table stores `REAL`/`FLOAT` columns (`float_to_bps`/`bps_to_float` and `float_to_milli`/`milli_to_float` guarantee exact binary-free persistence). Stage 2 (`collect-publications`) and Stage 3 (`process-texts`) update `works.consistency_score_bps` and never overwrite `thesis_advisors.match_confidence_bps`.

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

$$\text{score} = \text{clamp}\big(B_{\text{ident}} + W_{\text{author}} + W_{\text{source}} - P_{\text{scraper}} - P_{\text{title\_only}} - P_{\text{doi\_title}} - P_{\text{date}}, -1.0, 1.0\big)$$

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
-- 1. Pipeline completeness & quality overview (normalized STRICT schema)
SELECT
    COUNT(*) AS total_works,
    ROUND(AVG(CAST(w.consistency_score_bps AS REAL) / 10000.0), 3) AS avg_consistency,
    SUM(CASE WHEN w.abstract IS NOT NULL AND TRIM(w.abstract) != '' THEN 1 ELSE 0 END) AS with_abstract,
    SUM(CASE WHEN EXISTS (SELECT 1 FROM work_keywords k WHERE k.work_id = w.work_id) THEN 1 ELSE 0 END) AS with_keywords,
    SUM(CASE WHEN EXISTS (SELECT 1 FROM work_jel_codes j WHERE j.work_id = w.work_id) THEN 1 ELSE 0 END) AS with_jel,
    SUM(CASE WHEN EXISTS (SELECT 1 FROM work_files wf WHERE wf.work_id = w.work_id AND wf.text_extracted_at IS NOT NULL) THEN 1 ELSE 0 END) AS stage3_extracted
FROM works w;

-- 2. Faculty baseline corpus (excluding student representatives on Conselho)
SELECT w.work_id, dn.display_name AS title, w.publication_date,
       CAST(w.consistency_score_bps AS REAL) / 10000.0 AS consistency_score, w.abstract
FROM works w
JOIN v_entity_display_names dn ON dn.entity_id = w.work_id
WHERE w.is_faculty_attributed = 1
  AND w.consistency_score_bps >= 5000
  AND NOT EXISTS (
      SELECT 1 FROM work_authorships wa
      JOIN affiliations sr ON sr.person_id = wa.person_id
      WHERE wa.work_id = w.work_id AND sr.affiliation_role_code = 'student_representative'
  );

-- 3. Mentored student corpus in Economia, excluding co-authored mentor papers
SELECT
    v.subsequent_work_id AS work_id,
    t.degree_level_code,
    v.advisor_person_id,
    o.organization_code,
    w.publication_date,
    v.is_advisor_coauthor,
    CAST(w.consistency_score_bps AS REAL) / 10000.0 AS publication_score,
    dn.display_name AS title
FROM v_student_subsequent_works v
JOIN theses t ON t.work_id = v.thesis_work_id
JOIN organizations o ON o.organization_id = t.program_organization_id
JOIN works w ON w.work_id = v.subsequent_work_id
JOIN v_entity_display_names dn ON dn.entity_id = w.work_id
WHERE w.consistency_score_bps >= 5000
  AND o.organization_code = 'usp.fea.eae'
  AND v.is_advisor_coauthor = 0;
```
