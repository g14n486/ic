# Avaliação do banco de dados — 2026-12-09

Revisão do banco `data/fea_usp_docentes.sqlite` (schema, integridade, dados e consultas), feita em modo somente leitura sobre o arquivo de SHA-256 `14aa2bbc…` (o mesmo da [linha de base](baseline_2026-12-09.md)), e o que foi corrigido depois. **Veredito:** o desenho do schema é bom; os dados ainda não sustentam análise por docente. Os problemas estão na coleta e na reconciliação, não no motor.

## O que está bem

- `integrity_check = ok`, `foreign_key_check` vazio, sem órfãos em `source_records`, `course_*` e `collection_tasks`; nenhuma obra sem autoria.
- 13 tabelas `STRICT` com `CHECK` de formato (ORCID, ISSN, DOI, timestamps), de período e de domínio fechado; índices únicos parciais para identificadores.
- Proveniência em três camadas e `collection_tasks` com `reason_code` obrigatório quando não coletado: as falhas ficam explícitas.
- Resolução de pessoas conservadora (sem homônimos duplicados; 7 casamentos difusos em 1.737).
- Views sem *fan-out* (CTEs independentes); o desempenho não é um problema com 11 MB.

## Problemas e destino

| # | Problema | Estado | Onde |
|---|---|---|---|
| 1 | Recall de 26,8% frente ao OpenAlex; 54 docentes sem obra | **Não corrigível offline.** Exige recoletar (D2: chave de API) | [plano](plano.md) fase 3 |
| 2 | Falhas por HTTP 429 e circuito aberto, não por ausência de dado; 887 obras `retryable` | **Não corrigível offline** (D4, retry com backoff) | E4, E5 |
| 3 | Qualis e SJR vazios em 555 periódicos | **Não corrigível offline**: faltam os arquivos oficiais da CAPES e do SCImago | — |
| 4 | 665 obras `other` (39,6%) | **Parcial.** Mapeamento do ORCID ampliado (C13); o tipo bruto não foi guardado, então só recoleta reclassifica | C13 |
| 5 | 30 grupos de título duplicado (60 obras): preprint e versão publicada com DOIs distintos | **Não alterado.** Mesclar é decisão de política (D9); o relatório de cobertura já os conta | D9, E10 |
| 6 | `consistency_score` bimodal, cego às sinalizações da auditoria (4 docentes com identidade provável de homônimo tinham 0,95–1,00) | **Corrigido**: `audit-research rescore` | C11, C12, E6 |
| 7 | O coletor elevava o score a 0,95 a cada coleta, desfazendo qualquer correção | **Corrigido** | C11 |
| 8 | 4 docentes com identidade provável de homônimo | **Sinalizados no score** (negativo); remoção do ID e das obras é decisão humana (D3) | D3, E2 |
| 9 | `user_version = 0` apesar de duas migrações | **Corrigido**: `SCHEMA_VERSION = 1` gravado por `ensure_schema` e no banco atual | `sql_schema.py` |
| 10 | Documentação do score descrevia o esquema antigo de 53 tabelas | **Corrigido** | C10 |
| 11 | `work_files.storage_path` absoluto (100% das 794 linhas); `extracted_word_count` nulo | **Não alterado.** Mudar para caminho relativo exige alterar três pacotes e mover dados; o texto nunca foi extraído (estágio 3 não rodou) | — |
| 12 | Autorias externas sem pessoa (2.191); `raw_affiliation` nulo em todas | **Não corrigível offline** (E7, D7: o coletor descarta a afiliação) | E7 |
| 13 | `CHECK` de ano até 2100 (há 1 obra de 2027); campos multivalorados em texto | **Não alterado.** Mudar `CHECK` exige reconstruir a tabela; normalizar tópicos é projeto à parte | — |
| 14 | `department_code` único (`usp.fea.eae`) em 133 pessoas | **Não alterado.** Provavelmente reflete o painel coletado; conferir na recoleta | — |

## Mudança nos scores

Fórmulas e pesos: [consistency_score.md](../consistency_score.md) §2.2 e §2.4. Resultado medido: [rescore_2026-12-09.md](../../reports/qualidade/rescore_2026-12-09.md).

| | Antes | Depois |
|---|---|---|
| Docentes na faixa alta (≥ 0,7) | 102 | 41 |
| Docentes na faixa inconsistente (< 0) | 0 | 4 |
| Obras na faixa alta | 1.233 | 1.046 |
| Obras na faixa inconsistente | 0 | 110 (todas de docentes com score negativo) |

**Limites.** (1) Os pesos são julgamentos documentados, não valores ajustados; sem gold set anotado (D1) não há calibração, e o score serve para **ordenar a revisão**, não como probabilidade. (2) Dois dos três sinais contra vêm do mesmo identificador OpenAlex (E13). (3) Menos docentes na faixa alta não significa mais erro: significa que a faixa alta agora exige confirmação, e 85 docentes não têm evidência suficiente em nenhum sentido.

## Como reproduzir

```bash
uv run audit-research rescore --output reports/qualidade/rescore.md          # simulação
uv run audit-research rescore --apply --output reports/qualidade/rescore.md  # faz backup e grava
```

Rodar depois de cada coleta. O backup fica ao lado do banco como `*.pre_rescore_<UTC>.sqlite` (o diretório `data/` não é versionado).
