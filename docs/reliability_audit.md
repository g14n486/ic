# Relatório de Confiabilidade, Auditoria e Controle de Falsos Positivos

Este relatório documenta a hierarquia de credibilidade das fontes de coleta, as salvaguardas implementadas contra falsos positivos, o resultado da auditoria automatizada na base `data/fea_usp_docentes.sqlite` e as regras SQL recomendadas para filtragem analítica.

---

## 1. Hierarquia de Credibilidade e Ordem de Coleta (`collect-publications`)

As fontes de publicações seguem ordem decrescente de **credibilidade acadêmica** e **utilidade esperada para Economia (FEA-USP)**. Foram **removidas** `europepmc` (foco biomédico), `arxiv` (busca por título sem DOI em área pouco representativa para Economia aplicada brasileira) e `openalex_title` (busca por título sem DOI com risco de troca de versão).

| Ordem | Fonte (`download_source`) | Fase | Prioridade | Identificador Primário | Credibilidade & Papel |
|---|---|---|---|---|---|
| 1 | `openalex` | `primary` | `10` | OpenAlex Work ID / DOI | **Muito Alta** — base bibliográfica canônica, metadados, *abstract* e URLs OA |
| 2 | `unpaywall` | `primary` | `15` | DOI | **Muito Alta** — índice curado exclusivamente de PDFs Open Access legais por DOI |
| 3 | `crossref` | `extended` | `20` | DOI | **Muito Alta** — agência oficial de registro de DOI, links TDM e *abstracts* JATS |
| 4 | `usp_bdpi` | `extended` | `25` | DOI ou Título estrito ($\ge 0{,}90$) | **Alta** — Repositório Institucional oficial da USP (bitstreams e teses/artigos locais) |
| 5 | `capes` | `extended` | `30` | Título + Autor (dados abertos CAPES) | **Alta** — Catálogo oficial de Teses e Dissertações do Brasil (1987+) |
| 6 | `semantic_scholar` | `extended` | `35` | DOI ou Título estrito ($\ge 0{,}92$ + ano/autor) | **Alta** — índice acadêmico auxiliar para PDFs OA, *abstract* e TLDR |
| 7 | `openaire` | `extended` | `40` | DOI | **Alta** — agregador europeu de repositórios institucionais (*green OA*) |
| 8 | `core` | `extended` | `45` | DOI | **Média-Alta** — agregador global de repositórios abertos (sujeito a *rate-limit*) |
| 9 | `web_scraper` | `fallback` | `90` | Heurísticas / Landing / Negociação DOI / Playwright | **Variável (Fallback)** — usado **somente** quando todas as APIs/repositórios falham |

### Rastreabilidade de Fonte vs. Método (`download_source` × `download_method`)
Cada publicação baixada registra **explicitamente** as duas dimensões na tabela `publications`:
- **`download_source`:** identifica exatamente **qual provedor** forneceu o documento ou URL vencedora (`openalex`, `unpaywall`, `crossref`, `usp_bdpi`, `capes`, `semantic_scholar`, `openaire`, `core`, `web_scraper`, `doi_negotiation`, `playwright`). Quando uma *landing page* descoberta por repositório (ex.: `usp_bdpi` ou `capes`) leva a um PDF embutido ou *meta-refresh*, a proveniência original é preservada em `download_source`.
- **`download_method`:** identifica **como** o arquivo foi obtido (`api`, `api_curl_cffi`, `web_scraper`, `web_scraper_curl_cffi`, `doi_negotiation`, `playwright`, `metadata_only`).

---

## 2. Medidas Anti-Falso Positivo e Alertas Automáticos

### 2.1 Camada de Autores (`faculty` — `faculty-collector`)
1. **Guarda estrita de escopo departamental (`_infer_department_from_profile_url` + `SearchFilter.matches_department`):** listagens de unidade no Portal FEA-USP (`/fea/pessoas/professores-emeritos`) não exibem campo textual de departamento no card HTML. O coletor infere o departamento pelo prefixo do `profile_url` (`/economia/`, `/administracao/`, `/contabilidade-e-atuaria/`, `/contabilidade/`) e `SearchFilter.matches_department` rejeita registros sem departamento confirmado ou de outros departamentos, impedindo que eméritos de Administração ou Contabilidade contaminem a amostra de Economia.
2. **Bloqueio de homônimos fora de área (`_score_author_candidate`):** quando um candidato no OpenAlex possui `topics` preenchidos e **nenhum** pertence a Economia, Econometria, Finanças, Administração/Negócios, Ciências Sociais, Estatística, Matemática, História, Direito, Políticas Públicas ou Demografia, a correspondência automática é **rejeitada** (pontuação `0`), a menos que exista fixação explícita em `faculty_overrides.toml`.
3. **Pontuação multi-sinal:** exige correspondência compatível de nome (`display_name` ou `display_name_alternatives`), afiliação USP (`+3`), aderência temática (`+2`) e sobreposição temporal com os anos observados na FEA (`+1`).
4. **Pontuação contínua de consistência (`consistency_score` em `[-1.0, 1.0]` e `match_notes`):**
   Substitui o antigo rótulo categórico `match_confidence` por uma fórmula numérica contínua (documentada em [consistency_score.md](consistency_score.md)):
   - **`[0.70, 1.00]` (Alta):** pin manual (`faculty_overrides.toml`) ou ORCID exato + USP/tema compatível.
   - **`[0.30, 0.70)` (Moderada):** correspondência por nome na USP sem ORCID ou cobertura parcial de sinais.
   - **`[0.00, 0.30)` (Baixa / Não resolvido):** `0.00` = perfil não encontrado no OpenAlex (`unmatched`).
   - **`[-1.00, 0.00)` (Inconsistente — revisão recomendada):** ex.: `non_economics_topics_detected` quando um ORCID ou match aponta para tópicos fora de Economia/Ciências Sociais.

### 2.2 Camada de Publicações (`publications` — `publication-collector`)
1. **Rejeição em `usp_bdpi`:** em consultas sem DOI, links `/bitstream/` e `/item/` só são aceitos se o título do registro tiver similaridade $\ge 0{,}90$ com o título da obra.
2. **Guarda tripla em `semantic_scholar`:** fallback por título exige `title_similarity >= 0.92`, ano dentro de $\pm 1$ (quando ambos disponíveis) e interseção de sobrenome de autor (quando disponível).
3. **Validação anti-stub (`validation.py`):** rejeita PDFs menores que 4 KB, páginas de paywall/CAPTCHA e textos HTML/XML/TXT com menos de 250 palavras.
4. **Flags de alerta (`quality_flags` e `consistency_score`):**
   - `no_doi`: obra sem DOI válido (maior risco de ambiguidade em repositórios/buscas por título).
   - `fallback_scraper`: arquivo recuperado via scraping/Playwright em vez de API estruturada.
   - `title_match_only`: documento obtido por busca apenas por título em fonte sem DOI.
   - `possible_false_positive_author`: obra vinculada a um docente com `faculty.consistency_score < 0.0`.
   - `mentorship_links.consistency_score`: calculado de forma independente para relações orientador ↔ orientando e nunca sobrescrito pelo Estágio 2.

---

## 3. Probabilidade Estimada de Falso Positivo por Faixa de `consistency_score`

| Faixa (`consistency_score`) | Probabilidade Estimada de Falso Positivo | Justificativa Metodológica |
|---|---|---|
| `[0.70, 1.00]` (com DOI/handle + API primária) | **< 0,5%** | Identificadores únicos (ORCID, OpenAlex ID, DOI) + verificação de domínio temático e afiliação USP |
| `[0.30, 0.70)` (autor sem ORCID ou obra `no_doi` / `fallback_scraper`) | **1% – 5%** | Nome compatível na USP com aderência temática, ou extração via repositório/HTML sem DOI |
| `[0.00, 0.30)` (`title_match_only` sem DOI ou autor fraco) | **2% – 8%** | Mesmo com limiar $\ge 0{,}90\text{--}0{,}92$, títulos genéricos curtos podem colidir |
| `[-1.00, 0.00)` (`possible_false_positive_author` / `non_economics_topics_detected`) | **> 50% (Risco Alto)** | Tópicos do perfil incompatíveis com Economia/FEA-USP (ex.: Robótica, Sistemas de Potência) — **excluir ou revisar antes da análise** |

---

## 4. Testes de Auditoria e Estado Real da Base (`data/fea_usp_docentes.sqlite`)

A auditoria automatizada (`academic_core.audit.run_database_audit`) verifica integridade estrutural, candidatos duplicados por `names_match_compatible`, consistência entre `faculty`, `historical_records` e `publications`, e distribuição de confiança/alertas.

Resultado observado após a migração e auditoria na base atual:

- **Integridade SQLite (`PRAGMA integrity_check`):** `ok`
- **Contagem das 4 tabelas ativas:** `faculty` = **131** | `historical_records` = **5.065** | `disciplines` = **167** | `publications` = **4.775**
- **Candidatos duplicados em `faculty`:** **0**
- **Inconsistências de nome em `historical_records`:** **0** | **`publications` sem `fea_authors_normalized`:** **0**
- **Distribuição de `faculty.consistency_score` (snapshot anterior à migração para `mentorship_links`, convertido pelas faixas equivalentes):**
  - Alta ($\ge 0{,}70$): **63**
  - Moderada ($[0{,}30, 0{,}70)$): **57**
  - Não resolvido ($0{,}00$): **9**
  - Inconsistente ($< 0{,}00$, `quality_flags = 'possible_false_positive_author'` em 95 obras): **2**
    1. **`id = 102` — Antônio Morales** (`A5021954445`): tópicos *Robot Manipulation and Learning*, *Soft Robotics and Applications*.
    2. **`id = 103` — Heraldo Barbuy** (`A5004584179`): tópicos *Power System Optimization and Stability*, *Optimal Power Flow Distribution*.
  *(Ação recomendada: revisar/desvincular esses 2 perfis via `faculty_overrides.toml` ou filtrá-los nas análises).*
- **Distribuição de `publications.consistency_score`:**
  - Alta ($\ge 0{,}70$): **2.408**
  - Moderada ($[0{,}30, 0{,}70)$): **2.272** (`2.291` obras no total com flag `no_doi`)
  - Inconsistente ($< 0{,}00$): **95**
- **Status de coleta do Estágio 2:** `pending` = **4.775** (o comando `collect-publications` ainda não foi executado sobre esta base).
- **Testes automatizados (`pytest`):** **43/43** testes unitários e de integração aprovados offline, incluindo verificação da ordem das 9 fontes, bloqueio de homônimo em OpenAlex, rejeição de bitstream não relacionado no BDPI, filtro departamental de eméritos, consolidação de JSONs em colunas planas e auditoria SQLite.

---

## 5. Como Filtrar os Dados na Análise (Receitas SQL)

### 5.1 Amostra Conservadora (Máxima Precisão — Artigos Docentes Auditados)
Use para inferência principal onde falsos positivos devem ser minimizados ao máximo:
```sql
SELECT p.*
FROM publications p
JOIN faculty f ON f.id = p.faculty_id
WHERE p.is_faculty_work = 1
  AND f.consistency_score >= 0.70
  AND p.consistency_score >= 0.70
  AND (p.quality_flags IS NULL OR p.quality_flags = '');
```

### 5.2 Amostra Padrão de Análise (Inclui Working Papers sem DOI e Scrapers Validados, Exclui Alertas Graves)
Use para cobertura ampla da produção econômica (incluindo teses, textos para discussão e periódicos brasileiros):
```sql
SELECT p.*
FROM publications p
JOIN faculty f ON f.id = p.faculty_id
WHERE p.is_faculty_work = 1
  AND f.consistency_score >= 0.30
  AND p.consistency_score >= 0.00;
```

### 5.3 Corpus de Orientandos (Sem Coautoria com o Orientador e Sem Fan-Out Duplicado)
```sql
SELECT DISTINCT p.id, p.title, p.publication_date, p.abstract, ml.mentor_faculty_id, ml.student_department, ml.degree_level
FROM publications p
JOIN mentorship_links ml ON ml.publication_id = p.id
WHERE ml.student_department = 'Economia'
  AND ml.is_mentor_coauthored = 0
  AND p.consistency_score >= 0.50
  AND ml.consistency_score >= 0.50;
```

### 5.4 Apenas Textos Completos Obtidos por Fontes de Alta Credibilidade (Sem Fallback Scraper)
```sql
SELECT p.*
FROM publications p
WHERE p.download_status = 'downloaded'
  AND p.consistency_score >= 0.00
  AND p.download_source IN ('openalex', 'unpaywall', 'crossref', 'usp_bdpi', 'capes', 'semantic_scholar', 'openaire', 'core');
```

### 5.5 Consulta de Auditoria para Revisão Manual
```sql
SELECT id, full_name, openalex_id, orcid_url, consistency_score, match_notes
FROM faculty
WHERE consistency_score < 0.30
ORDER BY consistency_score, full_name;
```
