# Consistency Score (`consistency_score`)

Both `faculty.consistency_score`, `publications.consistency_score`, and `mentorship_links.consistency_score` use a continuous numeric scale clamped to **`[-1.0, 1.0]`** (implemented in [scoring.py](../packages/academic-core/src/academic_core/scoring.py)).

> **Score isolation:** Publication-level consistency (`publications.consistency_score`) and mentor–student edge consistency (`mentorship_links.consistency_score`) are stored in separate tables. Stage 2 (`collect-publications`) updates `publications.consistency_score` when enriching/downloading full text and never overwrites `mentorship_links.consistency_score`.

## Interpretation Bands

| Interval | Meaning | Recommended Use in Analysis |
| --- | --- | --- |
| **`[0.70, 1.00]`** | **High consistency** — deterministic ID (pin/ORCID), verified USP/FEA institutional context, or DOI-backed authoritative publication | Safe default for primary statistical runs |
| **`[0.30, 0.70)`** | **Moderate consistency** — strong name match or institutional repository / thesis record without a DOI, or heuristic scrape | Include in broader robustness checks |
| **`[0.00, 0.30)`** | **Low / Unmatched** — weak partial match or unresolved author (`0.00` = unmatched) | Inspect or exclude unless verified |
| **`[-1.00, 0.00)`** | **Inconsistent / Review recommended** — conflicting signals (e.g., non-economics homonym, unverified institution, or flagged author) | Exclude from main sample until manually verified |

---

## 1. Faculty Match Formula (`compute_faculty_consistency_score`)

$$\text{score} = \text{clamp}\big(B_{\text{id}} + W_{\text{inst}} + W_{\text{domain}} + W_{\text{year}}, -1.0, 1.0\big)$$

*(If `identity_source == "unmatched"`, the score is `0.0`.)*

| Component | Condition | Weight |
| --- | --- | ---: |
| **Identity base ($B_{\text{id}}$)** | `pinned` (`faculty_overrides.toml`) | `+0.80` |
| | `orcid` (exact ORCID match) | `+0.70` |
| | `name_exact` (exact normalized full name) | `+0.35` |
| | `name_variant` (compatible shortened/middle-initial variant) | `+0.20` |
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

### Worked Examples (Faculty)
- **ORCID exact + Economics domain + USP:** `0.70 + 0.25 + 0.25 = 1.00` (clamped from `1.20`)
- **Pinned in `faculty_overrides.toml` (no extra metadata):** `0.80`
- **Name exact + USP + Economics + Year overlap:** `0.35 + 0.25 + 0.25 + 0.10 = 0.95`
- **Name variant + non-USP + unknown domain:** `0.20 - 0.25 = -0.05` (flagged inconsistent)
- **ORCID match pointing to a Robotics homonym:** `0.70 - 0.75 = -0.05` (flagged inconsistent)

---

## 2. Publication Formula (`compute_publication_consistency_score`)

$$\text{score} = \text{clamp}\big(B_{\text{ident}} + W_{\text{author}} + W_{\text{source}} - P_{\text{scraper}} - P_{\text{title\_only}} - P_{\text{date}}, -1.0, 1.0\big)$$

| Component | Condition | Weight |
| --- | --- | ---: |
| **Identifier base ($B_{\text{ident}}$)** | Has valid DOI or institutional USP/BDPI/Teses handle | `+0.50` |
| | Neither DOI nor institutional handle | `+0.10` |
| **Author/mentor signal ($W_{\text{author}}$)** | Linked `faculty.consistency_score >= 0.50` (or `None`) | `+0.30` |
| | `0.00 <= faculty.consistency_score < 0.50` | `+0.10` |
| | `faculty.consistency_score < 0.00` | `-0.70` |
| **Authoritative source ($W_{\text{source}}$)** | From API / institutional repository (OpenAlex, Crossref, Unpaywall, BDPI, Teses USP, CAPES, ORCID) | `+0.20` |
| **Fallback scraper penalty ($P_{\text{scraper}}$)** | Retrieved via `web_scraper` or `playwright` fallback | `-0.10` |
| **Title-only match penalty ($P_{\text{title\_only}}$)** | Matched only by title similarity (without DOI) | `-0.15` |
| **Missing date penalty ($P_{\text{date}}$)** | `publication_date` is missing/empty | `-0.10` |

### Worked Examples (Publications)
- **DOI + high-consistency author + API source:** `0.50 + 0.30 + 0.20 = 1.00`
- **No DOI + high-consistency author + API working paper:** `0.10 + 0.30 + 0.20 = 0.60`
- **No DOI + title-match-only + fallback scraper + high-consistency author:** `0.10 + 0.30 + 0.20 - 0.10 - 0.15 = 0.35`
- **No DOI + negative-consistency author (`< 0.0`):** `0.10 - 0.70 + 0.20 = -0.40`

---

## 3. Mentor–Student Thesis Formula (`compute_mentorship_consistency_score`)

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

## Legacy Migration Mapping

When migrating databases that still contain the old categorical `match_confidence` column, values are converted via `legacy_confidence_to_score`:

- `"deterministic_id"` → `0.95`
- `"high"` → `0.85`
- `"medium"` → `0.45`
- `"unmatched"` → `0.00`
- `"review_recommended"` → `-0.50`

---

## Example Analysis Queries

```sql
-- 1. Faculty baseline corpus (includes joint mentor+student papers where is_faculty_work = 1)
SELECT p.id, p.faculty_id, p.publication_date, p.consistency_score, p.title, p.abstract
FROM publications p
WHERE p.is_faculty_work = 1
  AND p.consistency_score >= 0.50;

-- 2. Mentored student corpus in Economia, excluding papers co-authored with the mentor
-- Note: use DISTINCT p.id if aggregating text once per paper, or group by mentor_faculty_id per edge
SELECT
    p.id AS publication_id,
    ml.relation_type,
    ml.degree_level,
    ml.mentor_faculty_id,
    ml.mentor_name,
    ml.student_name,
    ml.student_department,
    ml.defense_year,
    p.publication_date,
    ml.is_mentor_coauthored,
    p.consistency_score AS publication_score,
    ml.consistency_score AS mentorship_score,
    p.title
FROM publications p
JOIN mentorship_links ml ON ml.publication_id = p.id
WHERE p.consistency_score >= 0.50
  AND ml.consistency_score >= 0.50
  AND ml.student_department = 'Economia'
  AND ml.is_mentor_coauthored = 0;
```
