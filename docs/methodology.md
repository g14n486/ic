# Metodologia de Coleta, Padronização e Validação de Dados

Este documento descreve a metodologia científica e de engenharia de dados adotada na construção da base `data/fea_usp_docentes.sqlite` e do acervo textual de publicações para pesquisa de Iniciação Científica no Departamento de Economia da FEA-USP.

---

## 1. Objetivo e Desenho Neutro da Amostra

### 1.1 População-Alvo
O estudo investiga a trajetória acadêmica, a atuação docente (graduação e pós-graduação) e a produção científica dos docentes vinculados ao **Departamento de Economia (EAE)** da **Faculdade de Economia, Administração, Contabilidade e Atuária da Universidade de São Paulo (FEA-USP)**.

### 1.2 Critérios Neutros de Inclusão (Sem Seleção Ad-Hoc)
Para evitar viés de seleção (*cherry-picking*), a amostra é construída **exclusivamente por enumeração censitária** a partir de listas institucionais oficiais e registros públicos configurados em [config.toml](../config.toml) (`[faculty.search]`):

1. **Corpo atual e emérito do Portal FEA-USP (`fea.usp.br`):** docentes ativos, professores sêniores, professores eméritos, membros do conselho departamental e coordenadores filtrados estritamente pelo departamento (`Economia`). Em páginas de nível de unidade (`/fea/pessoas/professores-emeritos`) onde o card não traz `<p>Departamento:</p>`, o departamento é inferido pelo prefixo do `profile_url` (`/economia/`, `/administracao/`, `/contabilidade-e-atuaria/`, `/contabilidade/`) e qualquer perfil fora de `Economia` ou sem departamento identificável (`/fea/...`) é rejeitado por `SearchFilter.matches_department`, evitando vazamento interdepartamental na amostra.
2. **Mitigação do viés de sobrevivência:** inclusão sistemática de:
   - galerias de chefes e vice-chefes históricos do departamento (`chefes_historicos`);
   - responsáveis e ministrantes históricos por disciplinas no **JúpiterWeb** (`verdis=1..N`, `extra_codes` e turmas) e no **Janus** (pós-graduação).
   *(Consequentemente, docentes legítimos de Economia que já não possuem página pessoal ativa no Portal FEA-USP — como professores aposentados ou históricos recuperados via JúpiterWeb/Janus/Chefias, ou representantes sem ficha individual no Conselho — aparecem em `faculty` com `profile_url = NULL` e `departamento = 'Economia'`; por exemplo, **Milton de Abreu Campanario** foi recuperado como docente responsável por disciplinas `EAE0115`/`EAE0510` no JúpiterWeb e posteriormente enriquecido no OpenAlex `A5067859558`).*
3. **Filtro neutro:** nenhuma exclusão manual por produtividade, linha de pesquisa, idioma ou disponibilidade de texto completo. O parâmetro `servidores_nome_filtro` permanece vazio (`""`) nas coletas de produção científica.

---

## 2. Fontes de Dados e Mecânica de Extração

A coleta é dividida em dois estágios sequenciais e desacoplados:

| Estágio | Pacote / CLI | Fontes | Escopo Extraído |
|---|---|---|---|
| **Estágio 1** | `faculty-collector` (`collect-faculty`) | Portal FEA-USP (diretório/perfis e chefias históricas), JúpiterWeb, Janus, ORCID Public API (identidades, links e obras), BDPI/USP, OpenAlex (perfis, obras e artigos pós-formação de alunos) e orientações (`teses.usp.br`, CAPES, `bdta.abcd.usp.br`) | Coleta separada por tipo de informação: corpo docente, chefias datadas, disciplinas/turmas, identidades, obras docentes, teses/TCCs orientados e artigos subsequentes de ex-alunos |
| **Estágio 2** | `publication-collector` (`collect-publications`) | OpenAlex, Unpaywall, Crossref, BDPI/USP, CAPES, Semantic Scholar, OpenAIRE, CORE e Web Scraper/Playwright | Textos completos (PDF, XML, HTML), abstracts, status de acesso aberto e proveniência |

### 2.1 Estágio 1 — Docentes, Histórico e Disciplinas (`collect-faculty`)

A coleta do Estágio 1 é estritamente isolada por fonte e separada por **tipo de informação** no `FacultyPipeline` (`faculty_directory`, `faculty_profiles`, `institutional_leadership`, `undergraduate_disciplines`, `postgraduate_disciplines`, `orcid_identities`, `orcid_works`, `usp_bdpi_publications`, `author_bibliometrics`, `publication_catalog`, `student_mentorships`, `student_publications`):

1. **Portal Institucional FEA-USP (`FeaPortalCollector`):**
   - **Diretório docente (`collect_faculty_directory`):** extrai listagens paginadas (`.fea-person-card`) exclusivamente para popular `faculty` e links externos (Lattes, ORCID, Google Scholar, RePEc, LinkedIn), sem gerar `historical_records` sem data. Nas listagens de unidade (`scoped=False`, como `/fea/pessoas/professores-emeritos`), infere o departamento via prefixo do `profile_url` (`_infer_department_from_profile_url`) e descarta qualquer registro que não pertença ao departamento alvo em `SearchFilter.matches_department`.
   - **Perfis individuais (`collect_individual_profiles`):** enriquece biografia e identificadores nas páginas `/pessoas/...`.
   - **Chefias históricas (`collect_leadership_history`):** extrai mandatos datados de chefia e vice-chefia (`.fea-head-card`) em `historical_records` no formato ISO-8601.
2. **JúpiterWeb — Graduação (`JupiterWebCollector`):**
   - Consulta exclusivamente o domínio `uspdigital.usp.br/jupiterweb`, sem acoplamento com outros coletores ou raspagem de fontes externas.
   - Lista disciplinas ativas pelo código de unidade (`codcg = 12`) e prefixo departamental (`pfxdisval = EAE`).
   - **Histórico de versões (`verdis=1..N`):** para cada disciplina listada na versão $N$, percorre todas as versões de $1$ até $\min(N, \text{max\_versions})$, preservando evolução de ementa, programa, bibliografia, datas de ativação/desativação e docentes responsáveis.
   - **Códigos adicionais (`extra_codes`):** processa códigos históricos configurados explicitamente em `config.toml` (`[faculty.sources.jupiterweb].extra_codes`) que não aparecem na listagem ativa.
   - **Turmas (`obterTurma`):** registra docentes ministrantes das turmas vigentes (`source_name = 'jupiterweb:turmas'`).
3. **Janus — Pós-Graduação (`JanusCollector`):**
   - Consulta as áreas de concentração configuradas em `[faculty.sources.janus]` (`area_codes = ["12131", "12133", "12134"]`) e prefixos (`EAE5`, `EAE6`, `ECO5`), compartilhando parsers USP neutros via módulo `usp_academic.py`.
   - Coleta versões históricas (`level = 'pos_graduacao'`) e turmas oferecidas (`disciplinasOferecidasInicial`, `source_name = 'janus:turmas'`).
4. **ORCID Public API (`OrcidCollector` — executado antes do OpenAlex):**
   - Consulta `https://pub.orcid.org/v3.0/expanded-search/` por variantes do nome (`generate_search_name_variants`, incluindo `primeiro + último` e `primeiro + penúltimo`) e filtro de afiliação `"Paulo"`, validando correspondência estrutural (`names_match_compatible`) e unidade compatível com USP/FEA-USP (rejeitando homônimos exclusivos de outras unidades como Poli, Medicina, São Carlos etc.).
   - Para perfis com `orcid_url`, consulta `https://pub.orcid.org/v3.0/{orcid}/person` para extrair `researcher-urls` (Google Scholar, RePEc, Lattes e sites pessoais declarados pelo pesquisador).
5. **OpenAlex (`OpenAlexFacultyCollector`):**
   - **Perfil bibliométrico e série anual (`collect_author_profiles`):** busca o perfil do autor em `/authors` (priorizando `orcid_url` já resolvido pelo Portal ou pelo `OrcidCollector`), suportando chave opcional via `OPENALEX_API_KEY` ou `[faculty.sources.openalex].api_key`, e registra atributos consolidados (`openalex_id`, `orcid_url`, `works_count_openalex`, `cited_by_count_openalex`, `awards_count`, `display_name_alternatives`, `primary_topic`, `primary_field`, `primary_domain`, `topics_summary`) além da série anual `counts_by_year` em `historical_records`.
   - **Catálogo de obras (`collect_publications`) e artigos de orientandos (`collect_student_papers`):** para docentes vinculados a um `openalex_id`, pagina `/works?filter=authorships.author.id:...` sem teto fixo por padrão (`max_works_per_author = 0`, `per_page = 200`), recuperando obras antigas de autores prolíficos; em seguida, resolve os ex-orientandos da tabela `mentorship_links` no OpenAlex e vincula seus artigos subsequentes em `mentorship_links` (`relation_type = 'student_paper'`, sinalizando `is_mentor_coauthored`).
6. **BDPI/USP (`UspBdpiFacultyCollector`) e Orientações FEA-USP (`MentorshipCollector`):**
   - `orcid_works` e `usp_bdpi_publications` complementam o catálogo docente com obras em português ou anteriores a 2000.
   - `MentorshipCollector` coleta teses, dissertações e TCCs orientados por docentes da FEA-USP via `teses.usp.br`, dados abertos da CAPES (1987+) e `bdta.abcd.usp.br` (`graduacao_tcc`), registrando departamento (`Economia`, `Administração`, `Contabilidade e Atuária`, etc.) e `degree_level` na tabela normalizada `mentorship_links`.
   - Em qualquer estágio de API sujeito a `HTTP 429` (`ApiRateLimitError`), o coletor interrompe o estágio de forma limpa sem gravar erros como dados.

### 2.2 Estágio 2 — Resolução de Texto Completo (`collect-publications`)

Para reduzir viés de acesso aberto sem perder rigor documental, cada publicação passa por uma arquitetura em duas passagens:

1. **Passagem 1 (APIs Abertas e Repositórios em Ordem de Credibilidade):**
   - Fontes ordenadas por credibilidade e utilidade para Economia (FEA-USP): `openalex` (10) → `unpaywall` (15) → `crossref` (20) → `usp_bdpi` (25) → `capes` (30) → `semantic_scholar` (35) → `openaire` (40) → `core` (45).
   - Fontes de baixo retorno ou foco incompatível (`europepmc`, `arxiv`, `openalex_title`) foram removidas do fluxo.
   - Downloads diretos via `requests` com escalonamento automático para `curl_cffi` diante de bloqueios HTTP (`202/403/406/429/503`) e *circuit breaker* por domínio após falhas consecutivas.
2. **Passagem 2 (Fallback Sequencial — `web_scraper`, prioridade 90):**
   - Executada apenas para publicações ainda não resolvidas: heurísticas de URL por editora/OJS → seguimento de *meta-refresh* e links embutidos (`citation_pdf_url`) → *DOI content negotiation* → navegador headless Playwright (que **aborta imediatamente** ao detectar CAPTCHA ou desafio anti-bot, marcando o registro como `metadata_only`).
3. **Validação Anti-Stub (`validation.py`):**
   - Rejeita PDFs corrompidos ou menores que 4 KB, páginas de paywall ("Purchase PDF", "Sign in to access") e corpos HTML/XML/TXT com menos de **250 palavras**, evitando que páginas de erro ou resumos curtos contaminem o diretório `raw/`.
4. **Proveniência e Controle de Falsos Positivos:**
   - Fontes de maior prioridade definem `abstract`, `language`, `is_oa` e `oa_status`; fontes subsequentes preenchem apenas lacunas ausentes e registram a origem exata em `abstract_source`, `download_source`, `download_method` e `metadata_sources` (enquanto os JSONs brutos completos de bibliografia e proveniência são cacheados em `cache/publications/metadata/<id>.json`).
   - Registros recebem `consistency_score` numérico em `[-1.0, 1.0]` e `quality_flags` para auditoria (ver [consistency_score.md](consistency_score.md) e [reliability_audit.md](reliability_audit.md)). No Estágio 2, respostas `HTTP 429` desabilitam a fonte afetada para os itens restantes sem marcar a obra como `metadata_only` nem gravar mensagens de erro de limite de API como dados.

### 2.3 Catálogo Completo de Fontes e Pontos de Acesso

#### Estágio 1 (`collect-faculty`)

| Fonte / Coletor | Ponto de Acesso (URL / Endpoint) | Chave de Consulta | Tabelas e Campos Destino |
|---|---|---|---|
| **Portal FEA-USP — Diretório** (`FeaPortalCollector.collect_faculty_directory`) | `https://fea.usp.br/{departamento_slug}/pessoas/corpo-docente`, `professores-seniors-econ`, `conselho`, `coordenadores` e `/fea/pessoas/professores-emeritos` | `departamento_slug` (`economia`) + paginação `?page=N` | `faculty` (`full_name`, `titulacao`, `email`, `telefone`, `foto_url`, `profile_url`, `website_url`, `lattes_url`, `orcid_url`, `google_scholar_url`, `repec_url`) |
| **Portal FEA-USP — Perfis Individuais** (`FeaPortalCollector.collect_individual_profiles`) | `https://fea.usp.br/pessoas/...` | `faculty.profile_url` obtido no diretório | `faculty` (`bio`, `lattes_url`, `orcid_url`, `website_url`, `first_seen_year`) |
| **Portal FEA-USP — Chefias Históricas** (`FeaPortalCollector.collect_leadership_history`) | `https://fea.usp.br/{departamento_slug}/historia-do-departamento/chefes` | `departamento_slug` (`economia`) | `historical_records` (mandatos datados `start_year..end_year`) e `faculty` |
| **USP JúpiterWeb** (`JupiterWebCollector.collect`) | `https://uspdigital.usp.br/jupiterweb/jupDisciplinaLista`, `obterDisciplina`, `obterTurma` | `codcg=12`, `pfxdisval=EAE`, `sgldis` + `verdis=1..N`, `extra_codes` | `disciplines` (`level='graduacao'`), `historical_records` (`jupiterweb`, `jupiterweb:turmas`) e `faculty` |
| **USP Janus** (`JanusCollector.collect`) | `https://uspdigital.usp.br/janus/catalogoDisciplinasInicial`, `disciplinasOferecidasInicial` | `codare` (`12131`, `12133`, `12134`) + prefixos (`EAE5`, `EAE6`, `ECO5`) + `sgldis`/`verdis` | `disciplines` (`level='pos_graduacao'`), `historical_records` (`janus`, `janus:turmas`) e `faculty` |
| **ORCID Public API** (`OrcidCollector.collect_identities`) | `https://pub.orcid.org/v3.0/expanded-search/` e `https://pub.orcid.org/v3.0/{orcid}/person` | Pin manual (`orcid_url`) → variantes (`primeiro+último`, `primeiro+penúltimo`) + `affiliation-org-name:"Paulo"`; `orcid_id` em `/person` | `faculty` (`orcid_url`, `lattes_url`, `google_scholar_url`, `repec_url`, `website_url`) |
| **OpenAlex — Perfis de Autores** (`OpenAlexFacultyCollector.collect_author_profiles`) | `https://api.openalex.org/authors` e `/authors/{id}` | Pin manual (`openalex_id`) → `orcid_url` → variantes do nome (`generate_search_name_variants`) + ROR USP (`https://ror.org/036rp1748`) → fallback por variantes sem ROR (aceita `OPENALEX_API_KEY` / `api_key`) | `faculty` (`openalex_id`, `orcid_url`, `works_count_openalex`, `cited_by_count_openalex`, `awards_count`, `display_name_alternatives`, `primary_topic`, `primary_field`, `primary_domain`, `topics_summary`, `consistency_score`) e `historical_records` (`counts_by_year`) |
| **OpenAlex — Catálogo de Obras** (`OpenAlexFacultyCollector.collect_publications`) | `https://api.openalex.org/works` | `filter=authorships.author.id:{openalex_id}` (ordenado por `publication_year:desc`, `max_works_per_author = 0`) | `publications` (`dedup_key`, `is_faculty_work=1`, `external_id`, `doi`, `title`, `publication_date`, `venue`, `cited_by_count`, `consistency_score`) |
| **Orientações FEA-USP** (`MentorshipCollector.collect`) | `teses.usp.br`, dados abertos CAPES (1987+), `bdta.abcd.usp.br` | Nome do docente orientador / unidade FEA-USP | `publications` (`is_faculty_work=0`) + `mentorship_links` (`mentor_faculty_id`, `student_name`, `student_department`, `degree_level`, `defense_year`, `relation_type='student_thesis'`, `consistency_score`) |
| **Artigos de Orientandos** (`OpenAlexFacultyCollector.collect_student_papers`) | `https://api.openalex.org/authors` e `/works` | Orientandos distintos em `mentorship_links` (`relation_type='student_thesis'`) | `publications` (`is_faculty_work=0` salvo coautoria prévia) + `mentorship_links` (`relation_type='student_paper'`, `is_mentor_coauthored`) |

#### Estágio 2 (`collect-publications`)

| Ordem | Fonte (`download_source`) | Ponto de Acesso (URL / Endpoint) | Chave de Consulta |
|---|---|---|---|
| 1 | `openalex` (`10`) | `https://api.openalex.org/works/{id}` ou `/works/https://doi.org/{doi}` | `external_id` / `doi` |
| 2 | `unpaywall` (`15`) | `https://api.unpaywall.org/v2/{doi}` | `doi` + `mailto` |
| 3 | `crossref` (`20`) | `https://api.crossref.org/works/{doi}` | `doi` |
| 4 | `usp_bdpi` (`25`) | `https://repositorio.usp.br/result.php` | `doi` ou título normalizado ($\ge 0{,}90$) |
| 5 | `capes` (`30`) | `https://dadosabertos.capes.gov.br/api/3/action/package_search` + datasets CSV CKAN | título normalizado ($\ge 0{,}88$) + autor |
| 6 | `semantic_scholar` (`35`) | `https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}` e `/paper/search` | `doi` ou título ($\ge 0{,}92$) + ano + autor |
| 7 | `openaire` (`40`) | `https://api.openaire.eu/search/publications` | `doi` |
| 8 | `core` (`45`) | `https://api.core.ac.uk/v3/search/works` | `doi` |
| 9 | `web_scraper` (`90`, fallback) | URLs de landing/editoras, `https://doi.org/{doi}`, Playwright headless | `url` / `doi` / *landings* descobertas |

> [!NOTE]
> - **Google Scholar e RePEc:** atualmente **não** são consultados por busca direta de nome (Google Scholar bloqueia raspagem automatizada com anti-bot/CAPTCHA; o endpoint legado de busca do RePEc apresenta instabilidade/*timeout*). Links do Scholar, RePEc e sites pessoais (`website_url`) entram em `faculty` sempre que constam nos cards/perfis do Portal FEA-USP ou nos `researcher-urls` do perfil público no ORCID (`pub.orcid.org/v3.0/{orcid}/person`).
> - **OpenAlex (`api_key`):** consultas sem chave usam o orçamento diário compartilhado por IP (sujeito a `HTTP 429`). Configure uma chave gratuita em `[faculty.sources.openalex].api_key` no [config.toml](../config.toml) ou na variável de ambiente `OPENALEX_API_KEY`.

---

## 3. Resolução de Entidades e Padronização entre Bases

Nomes brasileiros apresentam variações frequentes entre bases administrativas da USP e índices bibliográficos internacionais (partículas `da/de/do/das/dos/e`, abreviação de nomes do meio e omissão de sobrenomes em publicações). A reconciliação segue quatro camadas determinísticas implementadas em `academic_core.text` e `faculty_collector`:

1. **Identificadores determinísticos:** correspondência exata por `orcid_url`, `openalex_id`, `lattes_url` ou `email`.
2. **Normalização canônica (`normalized_name`):** remoção de títulos acadêmicos (`Prof.`, `Dr.`, `Profa.`, `Dra.`), acentos (NFKD), pontuação e espaços redundantes. Esse padrão é mantido como chave em `faculty.normalized_name`, `historical_records.faculty_normalized_name` e `publications.fea_authors_normalized` (incluindo coautores da FEA detectados na lista de autores).
3. **Compatibilidade estrutural (`names_match_compatible`):** comparação de tokens significativos (excluindo partículas portuguesas), exigindo primeiro token idêntico, último token igual (ou distância de edição $\le 1$ para sobrenomes com $\ge 5$ caracteres, ex.: `Herstajn` ↔ `Hersztajn`) **ou** correspondência com o penúltimo sobrenome quando o nome é abreviado no padrão brasileiro (ex.: `David Daniel Turchick Rubin` ↔ `David Turchick` ou `Leila Albuquerque Rocha Pereira` ↔ `Leila Rocha`), mantendo compatibilidade ordenada dos tokens intermediários (ex.: `F.` ↔ `Fernando` ou omissão em `Danilo Igliori` ↔ `Danilo Camargo Igliori`).
4. **Busca em cascata e pontuação no OpenAlex (`_find_author`):**
   - Prioridade: `openalex_id` fixado → `orcid` → variantes brasileiras (`generate_search_name_variants`: nome completo, primeiro+último, primeiro+penúltimo) filtradas pelo ROR da USP (`https://ror.org/036rp1748`) → fallback sem ROR.
   - Candidatos são pontuados considerando correspondência com `display_name` e `display_name_alternatives`, afiliação USP (`+3`), tópicos em Economia/Negócios/Ciências Sociais (`+2`, evitando homônimos de outras áreas da USP) e sobreposição temporal com `first_seen_year`/`last_seen_year` (`+1`).
5. **Auditoria transparente (`faculty_overrides.toml`):** casos residuais de grafia divergente ou perfis divididos são declarados em arquivo versionado (`[aliases]` e `[pins]`), garantindo reprodutibilidade sem regras *ad-hoc* ocultas no código.

---

## 4. Modelagem e Consolidação do Banco SQLite

O banco [fea_usp_docentes.sqlite](../data/fea_usp_docentes.sqlite) foi consolidado em **5 tabelas** (sem views nem triggers em SQL, mantendo toda a lógica de negócio testável em Python):

1. **`faculty`:** 1 registro canônico por pesquisador (`normalized_name` único), URLs tipadas consolidadas (`profile_url`, `website_url`, `lattes_url`, `orcid_url`, `google_scholar_url`, `repec_url`), atributos OpenAlex em colunas planas (`openalex_id`, `awards_count`, `display_name_alternatives` delimitado por `; `, `primary_topic`, `primary_field`, `primary_domain`, `topics_summary`) e `consistency_score` em `[-1.0, 1.0]`.
2. **`historical_records`:** tabela em formato *long* (`UNIQUE(faculty_id, source_name, record_type, source_url, date)`), onde intervalos de anos (ex.: chefias `1998-2002` ou disciplinas ativas) são expandidos em observações anuais (`expand_date_range`) e métricas anuais do OpenAlex (`works_count`, `oa_works_count`, `cited_by_count`) permitem séries em painel por docente-ano.
3. **`disciplines`:** catálogo versionado `(code, version)` com `level` (`graduacao` ou `pos_graduacao`), datas de ativação/desativação, créditos, ementa, programa, avaliação e bibliografia.
4. **`publications`:** tabela única de obras (`dedup_key` único), estritamente sobre a obra em si (`is_faculty_work`, `faculty_id` apenas para autoria docente), classificação determinística em 12 categorias (`classify_publication_category`), campos bibliográficos planos (`volume`, `issue`, `first_page`, `last_page`), `consistency_score` em `[-1.0, 1.0]`, status de download, hash SHA-256 e proveniência (`metadata_sources`).
5. **`mentorship_links`:** tabela normalizada de relações orientador ↔ orientando (`UNIQUE(publication_id, mentor_faculty_id, student_normalized_name, degree_level, relation_type)`), preservando múltiplos orientadores/coorientadores, múltiplos graus (graduação TCC, mestrado, doutorado), ex-alunos que se tornaram docentes (`student_faculty_id`), flag `is_mentor_coauthored` e pontuação própria `consistency_score`. Ver [architecture.md](architecture.md) para detalhes sobre prevenção de fan-out em consultas SQL.

---

## 5. Rastreabilidade de Erros e Reprodutibilidade

- **Cache HTTP e JSON auditável:** todas as respostas GET/POST do Estágio 1 são persistidas em `cache/http_cache.sqlite` com código HTTP, timestamp e TTL configurável, permitindo reexecuções determinísticas sem tráfego redundante. Os JSONs brutos extraídos (links/tópicos por docente e bibliografia/proveniência do Estágio 2) ficam cacheados em `cache/faculty/<id>.json` e `cache/publications/metadata/<id>.json` enquanto o banco relacional armazena exclusivamente colunas planas consolidadas.
- **Logs estruturados:** cada execução grava log completo em nível `DEBUG` em `logs/<coletor>_YYYYMMDD_HHMMSS.log`, registrando falhas de parse (com URL/código/versão afetados), bloqueios HTTP e tempo decorrido por estágio (`stage_timings_seconds`).
- **Idempotência:** todos os repositórios utilizam `ON CONFLICT DO UPDATE` / `INSERT OR IGNORE` não-destrutivos; reexecuções atualizam métricas sem perder dados enriquecidos anteriormente.
- **Verificação automatizada:** suíte offline em `tests/` (43 testes unitários e de integração) cobrindo normalização de nomes, migrações de schema, classificadores, coletores com respostas simuladas, validação anti-stub, auditoria (`academic_core.audit`) e pipeline ponta a ponta. Consulte também [reliability_audit.md](reliability_audit.md).

---

## 6. Limitações Conhecidas e Ameaças à Validade

1. **Histórico de turmas (`obterTurma` e `disciplinasOferecidasInicial`):** os sistemas JúpiterWeb e Janus expõem publicamente apenas os oferecimentos do período letivo vigente; portanto, séries semestrais de ministração de turmas dependem de coletas periódicas contínuas (ao contrário das versões de ementa `verdis=1..N`, que possuem histórico retroativo).
2. **Cobertura bibliográfica em Economia no Brasil:** bases internacionais como o OpenAlex têm menor cobertura histórica para livros nacionais, capítulos em português, notas técnicas e artigos pré-2000; o Estágio 2 mitiga parcialmente essa lacuna consultando BDPI/USP, CAPES, OpenAIRE, CORE e arXiv.
3. **Paywalls e restrições de acesso:** obras sob paywall permanecem legitimamente classificadas como `metadata_only` (sem contorno de barreiras ou CAPTCHAs), o que deve ser considerado em análises sobre textos completos disponíveis (`download_status = 'downloaded'`), diferenciando-as do universo total de publicações (`publications`).
