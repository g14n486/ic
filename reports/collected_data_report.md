> **⚠ DESATUALIZADO (2026-12-09).** Este relatório descreve um estado de 2026-12-04 (4.775 publicações). O banco atual tem 1.681 obras. O estado vigente é gerado do banco por `audit-research coverage`; veja [`reports/qualidade/`](qualidade/) e [`docs/qualidade/`](../docs/qualidade/README.md). Mantido apenas como registro histórico.

# Micro Relatório dos Dados Coletados

> **Referência:** estado atual gravado em `data/fea_usp_docentes.sqlite` e `cache/publications/raw/` (2026-12-04). Os novos coletores implementados (`mentorship_links`, OpenAlex sem limite de 200 obras, ORCID `/works` e BDPI Estágio 1) ainda não foram executados sobre este banco; na próxima execução de `collect-faculty`, o schema migra automaticamente para 5 tabelas com `consistency_score`.

---

## 1. Docentes (`faculty`) — **131 registros**
- **Departamento:** 131 em `Economia` (FEA-USP)
- **Identificadores resolvidos:**
  - OpenAlex ID: **122** (93,1%) — 9 sem match
  - ORCID: **65** (49,6%)
  - Lattes: **52** (39,7%)

## 2. Registros Históricos (`historical_records`) — **5.065 registros** (`1945–2028`)
- `openalex` (métricas anuais): **2.703**
- `jupiterweb` (histórico de disciplinas/responsáveis): **2.168**
- `fea_portal:chefes_historicos` (chefias/vice-chefias): **194**

## 3. Disciplinas (`disciplines`) — **167 registros**
- Graduação (`jupiterweb`): **167** versões/ementas

## 4. Publicações (`publications`) — **4.775 obras** (`1945-05-01` a `2027-11-01`)
- **Metadados:** **2.484** com DOI (52,0%) | **3.138** com *abstract* (65,7%)
- **Status de texto completo (Estágio 2):**
  - `downloaded`: **2.170** (45,4%)
  - `metadata_only`: **325** (6,8%)
  - `pending`: **2.280** (47,7%)
- **Arquivos brutos em disco (`cache/publications/raw/`):** **2.170 arquivos**
  - `.pdf`: **1.947** | `.html`: **218** | `.xml`: **5**
- **Origem dos downloads (`download_source`):**
  - `openalex`: **1.744** | `web_scraper`: **323** | `openaire`: **55** | `crossref`: **45** | `unpaywall`: **1** | `semantic_scholar`: **1** | `core`: **1**
- **Categorias (`publication_category`):**
  - `journal-article`: **2.279** | `working-paper`: **825** | `repository-paper`: **556** | `conference-paper`: **183** | `editorial-and-review`: **180** | `book-chapter`: **179** | `news-and-bulletin`: **158** | `thesis-dissertation`: **123** | `book`: **122** | `white-paper`: **97** | `dataset-and-software`: **58** | `other`: **15**

## 5. Orientações (`mentorship_links`) — **0 registros (ainda não executado)**
- Estrutura pronta no código para coletar teses, dissertações e TCCs (`teses.usp.br`, CAPES 1987+, `bdta.abcd.usp.br`) e artigos subsequentes de ex-alunos via `uv run collect-faculty`.
