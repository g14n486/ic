# Relatório de Confiabilidade, Auditoria e Controle de Falsos Positivos

Este relatório documenta a hierarquia de credibilidade das 15 fontes de coleta, as salvaguardas contra falsos positivos, as métricas de controle (`consistency_score` e `completeness_score`) e as receitas SQL recomendadas para filtragem analítica.

---

## 1. Hierarquia de Credibilidade e Ordem de Coleta (`collect-publications`)

As fontes seguem ordem decrescente de **credibilidade acadêmica** e **utilidade esperada para Economia e Negócios (FEA-USP)**:

| Ordem | Fonte (`download_source`) | Fase | Prioridade | Identificador / Escopo | Credibilidade & Papel |
|---|---|---|---|---|---|
| 1 | `openalex` | `primary` | `10` | OpenAlex Work ID / DOI | **Muito Alta** — base bibliográfica canônica, *abstract*, tópicos, ODS, citações, financiamentos e URLs OA |
| 2 | `unpaywall` | `primary` | `15` | DOI | **Muito Alta** — índice curado exclusivamente de PDFs Open Access legais por DOI |
| 3 | `crossref_title` | `extended` | `18` | Título ($\ge 0{,}92$) + autor + ano ($\pm 1$) | **Alta** — resolve DOIs ausentes via Crossref e propaga o DOI descoberto para as fontes seguintes |
| 4 | `crossref` | `extended` | `20` | DOI | **Muito Alta** — agência oficial de registro de DOI, links TDM, *abstracts* JATS, ISSN/ISBN, financiadores |
| 5 | `scielo` | `extended` | `22` | DOI `10.1590/` ou URL `scielo.*` | **Muito Alta** — periódicos brasileiros/latino-americanos (XML JATS, PDF, *abstracts* e palavras-chave bilíngues) |
| 6 | `usp_bdpi` | `extended` | `25` | DOI ou Título estrito ($\ge 0{,}90$) | **Alta** — Repositório Institucional oficial da USP (bitstreams e artigos locais) |
| 7 | `capes` | `extended` | `30` | Título ($\ge 0{,}88$) + autor *(teses/repositórios)* | **Alta** — Catálogo oficial de Teses e Dissertações do Brasil (1987+); ignora artigos/livros |
| 8 | `repec` | `extended` | `32` | Título ($\ge 0{,}90$) *(working papers / ANPEC)* | **Alta** — RePEc/EconPapers (TDs FEA, ANPEC, IPEA, NBER) com códigos JEL, *abstract*, palavras-chave e PDF |
| 9 | `semantic_scholar` | `extended` | `35` | DOI ou Título estrito ($\ge 0{,}92$ + ano/autor) | **Alta** — índice acadêmico auxiliar para PDFs OA, *abstract*, TLDR e campos de estudo |
| 10 | `openaire` | `extended` | `40` | DOI | **Alta** — agregador europeu de repositórios institucionais (*green OA*) |
| 11 | `core` | `extended` | `45` | DOI | **Média-Alta** — agregador global de repositórios abertos (sujeito a *rate-limit*) |
| 12 | `doab` | `extended` | `48` | DOI ou Título + autor *(livros/capítulos)* | **Alta** — Directory of Open Access Books (PDFs legais de livros em acesso aberto, ISBN e sinopse) |
| 13 | `google_books` | `extended` | `50` | Título ($\ge 0{,}85$) + autor *(livros/capítulos)* | **Alta (Metadados)** — sinopses editoriais, ISBN-13/10, editora, categorias e contagem de páginas |
| 14 | `open_library` | `extended` | `55` | Título ($\ge 0{,}85$) + autor *(livros/capítulos)* | **Alta (Metadados)** — descrições, assuntos, ISBN, editora e sumário (*table of contents*) |
| 15 | `web_scraper` | `fallback` | `90` | Heurísticas / Landing / Negociação DOI / Playwright | **Variável (Fallback)** — usado **somente** quando APIs/repositórios falham; também extrai `<meta>`/JSON-LD de páginas com paywall |

### Rastreabilidade de Fonte vs. Método (`download_source` × `download_method`)
- **`download_source`:** registra exatamente **qual provedor** forneceu o documento ou URL vencedora (`openalex`, `unpaywall`, `crossref`, `scielo`, `usp_bdpi`, `capes`, `repec`, `semantic_scholar`, `openaire`, `core`, `doab`, `web_scraper`, `doi_negotiation`, `playwright`).
- **`download_method`:** registra **como** o arquivo foi obtido (`api`, `api_curl_cffi`, `web_scraper`, `web_scraper_curl_cffi`, `doi_negotiation`, `playwright`, `metadata_only`).

---

## 2. Medidas Anti-Falso Positivo e Controle de Qualidade

### 2.1 Camada de Autores (`faculty` — `faculty-collector`)
1. **Guarda estrita de escopo departamental:** listagens de unidade (`/fea/pessoas/professores-emeritos`) inferem o departamento pelo prefixo da URL e rejeitam perfis fora de `Economia`.
2. **Separação de representação discente (`is_student_representative`):** membros identificados como representação discente no Conselho do Departamento recebem `is_student_representative = 1` e `categoria_principal = 'Representante Discente (Conselho)'`, permitindo filtrá-los de métricas estritamente docentes e excluindo-os de alertas de `review_recommended_faculty`.
3. **Bloqueio de homônimos fora de área (`_score_author_candidate`):** perfis OpenAlex sem aderência a Economia, Administração, Contabilidade ou Ciências Sociais são rejeitados (`0`), salvo fixação explícita em `faculty_overrides.toml`.
4. **Métricas contínuas (`consistency_score` em `[-1.0, 1.0]` e `completeness_score` em `[0.0, 1.0]`):** documentadas com todas as fórmulas e pesos em [consistency_score.md](consistency_score.md).

### 2.2 Camada de Publicações (`publications` — `publication-collector` & `text-processing`)
1. **Guardas estritas em buscas por título:**
   - `crossref_title`: exige `title_similarity >= 0.92`, ano dentro de $\pm 1$ e sobrenome compatível; registra flag `doi_resolved_by_title` e penalidade `-0.05`.
   - `semantic_scholar`: exige `title_similarity >= 0.92`, ano $\pm 1$ e sobrenome compatível.
   - `usp_bdpi` e `repec`: exigem `title_similarity >= 0.90`.
   - `doab`, `google_books`, `open_library`: atuam apenas em livros/capítulos e exigem `title_similarity >= 0.85` + sobrenome compatível.
   - Toda obra sem DOI originada/enriquecida por fontes baseadas em título recebe `title_match_only` (`-0.15`).
2. **Validação anti-stub (`validation.py`):** rejeita PDFs `< 4 KB`, páginas de paywall/CAPTCHA e textos HTML/XML/TXT `< 250` palavras; ainda assim, extrai `<meta>` tags e JSON-LD antes de rejeitar a página.
3. **Proveniência não destrutiva:** APIs de maior prioridade preservam `abstract` e identificadores existentes; o Estágio 3 (`text-processing`) só preenche `abstract` quando ausente (`abstract_source = 'local_fulltext'`).

---

## 3. Probabilidade Estimada de Falso Positivo por Faixa de `consistency_score`

| Faixa (`consistency_score`) | Probabilidade Estimada de Falso Positivo | Justificativa Metodológica |
|---|---|---|
| `[0.70, 1.00]` (DOI/handle + API primária) | **< 0,5%** | Identificadores únicos (ORCID, OpenAlex ID, DOI) + verificação de domínio e afiliação USP |
| `[0.30, 0.70)` (`no_doi`, `fallback_scraper` ou `doi_resolved_by_title` parcial) | **1% – 5%** | Nome compatível na USP ou extração via repositório/HTML sem DOI |
| `[0.00, 0.30)` (`title_match_only` sem DOI ou autor fraco) | **2% – 8%** | Títulos curtos podem colidir apesar dos limiares $\ge 0{,}85\text{--}0{,}92$ |
| `[-1.00, 0.00)` (`possible_false_positive_author` / `non_economics_topics_detected`) | **> 50% (Risco Alto)** | Tópicos do perfil incompatíveis com Economia/FEA-USP — **excluir antes da análise** |

---

## 4. Auditoria Automatizada (`academic_core.audit.run_database_audit`)

`run_database_audit(db_path)` consolida no esquema normalizado (`STRICT`):
- `integrity_check`, `foreign_key_check`, `table_counts` (39 tabelas centrais + `entity_counts_by_type`), `pending_match_reviews_count`, `student_representatives_count`
- Distribuições por faixa de `consistency_score` (`*_bps / 10000` calculado via `Decimal`): `faculty_by_consistency_band`, `publications_by_consistency_band`
- **`publication_metadata_coverage`**: contagens de `with_doi`, `with_abstract`, `with_keywords`, `with_topics`, `with_jel_codes`, `with_isbn_or_issn`, `with_qualis_or_sjr` (`venue_rankings`) e `full_text_extracted` (`work_files`)
- Resumos de status (`publications_by_status` via `v_work_retrieval_status`, incluindo **`not_collected`**), `theses_by_degree_level`, `not_collected_summary` (detalhamento por fonte/motivo em `v_latest_collection_status`) e `review_recommended_faculty`

---

## 5. Como Filtrar os Dados na Análise (Receitas SQL no Esquema Normalizado)

Para agregações combinando produção, turmas e orientações sem *fan-out*, utilize `academic_core.queries.query_department_faculty_summary` (CTEs descritas em [data_model.md](data_model.md)).

### 5.1 Amostra Conservadora (Máxima Precisão — Artigos Docentes Auditados)
```sql
SELECT w.work_id, dn.display_name AS title, w.publication_date,
       CAST(w.consistency_score_bps AS REAL) / 10000.0 AS consistency_score
FROM works w
JOIN v_entity_display_names dn ON dn.entity_id = w.work_id
WHERE w.is_faculty_attributed = 1
  AND w.consistency_score_bps >= 7000
  AND EXISTS (
      SELECT 1 FROM work_authorships wa
      WHERE wa.work_id = w.work_id AND wa.person_id IS NOT NULL
        AND NOT EXISTS (
            SELECT 1 FROM affiliations sr
            WHERE sr.person_id = wa.person_id AND sr.affiliation_role_code = 'student_representative'
        )
  );
```

### 5.2 Amostra Padrão de Análise (Inclui Working Papers sem DOI, Exclui Alertas Graves)
```sql
SELECT w.work_id, dn.display_name AS title, w.publication_date, wrs.retrieval_status
FROM works w
JOIN v_entity_display_names dn ON dn.entity_id = w.work_id
JOIN v_work_retrieval_status wrs ON wrs.work_id = w.work_id
WHERE w.is_faculty_attributed = 1
  AND w.consistency_score_bps >= 0;
```

### 5.3 Corpus de Orientandos (Sem Coautoria com o Orientador e Sem Fan-Out Duplicado)
```sql
SELECT DISTINCT v.subsequent_work_id AS work_id, dn.display_name AS title,
       w.publication_date, w.abstract, v.advisor_person_id, t.degree_level_code
FROM v_student_subsequent_works v
JOIN theses t ON t.work_id = v.thesis_work_id
JOIN organizations o ON o.organization_id = t.program_organization_id
JOIN works w ON w.work_id = v.subsequent_work_id
JOIN v_entity_display_names dn ON dn.entity_id = w.work_id
WHERE o.organization_code = 'usp.fea.eae'
  AND v.is_advisor_coauthor = 0
  AND w.consistency_score_bps >= 5000;
```

### 5.4 Apenas Textos Completos de Fontes de Alta Credibilidade
```sql
SELECT w.work_id, dn.display_name AS title, wf.storage_path, wf.retrieval_source_system_code
FROM works w
JOIN v_entity_display_names dn ON dn.entity_id = w.work_id
JOIN work_files wf ON wf.work_id = w.work_id
WHERE w.consistency_score_bps >= 5000
  AND wf.retrieval_source_system_code IN ('openalex', 'unpaywall', 'crossref', 'scielo', 'usp_bdpi', 'capes', 'repec', 'semantic_scholar', 'openaire', 'core', 'doab');
```

### 5.5 Consulta de Auditoria para Revisão Manual & Itens `not_collected`
```sql
SELECT mr.match_review_id, mr.raw_name, mr.source_system_code, mr.best_candidate_score_bps
FROM match_reviews mr
WHERE mr.review_status = 'pending'
ORDER BY mr.best_candidate_score_bps DESC, mr.match_review_id ASC;

SELECT source_system_code, collection_task_type_code, not_collected_reason_code, COUNT(*) AS total
FROM v_latest_collection_status
WHERE collection_status = 'not_collected'
GROUP BY source_system_code, collection_task_type_code, not_collected_reason_code;
```
