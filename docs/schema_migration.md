# Migração de schema legado

Bancos gerados por versões anteriores do projeto são migrados automaticamente, sem perda de dados, para o schema atual de 13 tabelas `STRICT` (veja [data_model.md](data_model.md)). O código fica em [`academic_core/schema_migration/`](../packages/academic-core/src/academic_core/schema_migration/__init__.py) e é acionado por `academic_core.db.ensure_schema`, que roda a migração v53 e depois a de colunas `*_json` antes de criar o schema atual.

## Gerações de schema

| Geração | Como é detectada | Função de migração | Sufixo do backup |
|---|---|---|---|
| v53 (53 tabelas EER) | existem `entities` e `name_variants`, não existe `source_records` | `migrate_v53_database_if_needed` | `.v53_backup` |
| v13 com colunas `*_json` | existe `persons` e alguma tabela do domínio tem coluna `*_json` | `migrate_json_v13_database_if_needed` | `.pre_nojson_backup` |
| Atual (v13 sem JSON) | nenhuma das anteriores | nada a fazer (retorna `None`) | — |

Cada função retorna `None` quando não há nada a migrar, ou um dicionário com a contagem de linhas migradas por tabela. Rodar duas vezes é seguro: a segunda execução não altera o arquivo.

## Garantias

1. **Backup antes de tudo.** `<nome>.<sufixo>.sqlite` é criado ao lado do banco, apenas se ainda não existir (nunca sobrescreve um backup anterior).
2. **Troca atômica.** O banco novo é construído em `<nome>.migrating.sqlite` e só substitui o original por `os.replace` depois de passar em `PRAGMA integrity_check`, `PRAGMA foreign_key_check` e na conferência de contagens contra a origem.
3. **Falha não corrompe.** Se qualquer etapa lançar erro, o arquivo temporário é removido, o original permanece intacto e a exceção é propagada.

## Estrutura do código

```text
schema_migration/
├── __init__.py        # API pública: has_*_schema, migrate_*_database_if_needed
├── detection.py       # Qual geração de schema o banco usa
├── atomic.py          # Backup + construção em arquivo temporário + troca atômica
├── from_json_v13.py   # v13 com *_json -> v13 sem JSON
└── from_v53/
    ├── __init__.py    # Orquestra as etapas e confere contagens finais
    ├── persons.py     # pessoas, aliases, afiliações, métricas anuais
    ├── works.py       # obras, autorias, orientadores, arquivos, source_records
    ├── venues.py      # periódicos/veículos
    ├── courses.py     # disciplinas, ofertas, tarefas de coleta
    └── _shared.py     # helpers puros (ver abaixo)
```

## Regras de conversão (v53)

| Situação na origem | Resultado no schema atual |
|---|---|
| Vários IDs do mesmo provedor (ex.: dois `openalex_author`) | Vale o de maior confiança (verificado, depois `match_confidence_bps`, depois o mais antigo). Os demais não são migrados para a coluna principal |
| Mesmo ID já usado por outro registro | Coluna fica `NULL` (`claim_unique_id`). Na origem v53 isso não ocorre, pois `external_ids` tem `PRIMARY KEY (provider_code, external_id)`; é só proteção |
| Pessoa/obra sem nome canônico | `Person <id>` / `Work <id>` |
| Várias métricas por data | Vale o snapshot mais recente |
| Sem métricas | pessoa: `NULL`; obra: `cited_by_count = 0`, demais `NULL` |
| Valores em milésimos (`*_milli`) | Convertidos para `REAL` com 3 casas |
| Pontos-base (`*_bps`) | `bps_to_score`: dividido por 10 000, limitado a [-1, 1], 4 casas |
| Pessoa sem afiliação além de `employment`, descoberta por `teses_usp`, `capes` ou `bdta_usp` | `is_fea_faculty = 0` |
| Afiliação `student_representative` | `is_student_representative = 1` |
| Pessoa sem IDs externos | `consistency_score = 0.35` (confiança padrão de 3500 bps) |
| Autoria sem pessoa resolvida | Mantida, com `person_id` e `match_confidence` `NULL` |

## Testes

| Arquivo | O que cobre |
|---|---|
| `tests/test_schema_migration_v53.py` | Uma regra da tabela acima por teste, sobre um banco v53 sintético |
| `tests/test_schema_migration.py` | Detecção, banco ausente/atual, falha atômica, idempotência e helpers puros |
| `tests/legacy_v53.py` | Construtor do banco v53 sintético |
| `tests/fixtures/legacy_v53_schema.sql` | DDL v53 capturado de um banco real (somente schema, sem dados coletados) |
| `tests/fixtures/legacy_v53_reference_data.sql` | Tabelas de códigos (fontes, tipos, papéis) do mesmo banco |

Para um novo caso de borda, adicione as linhas em `tests/legacy_v53.py` com uma constante de ID nomeada e escreva o teste que afirma a regra correspondente nesta página.

## Verificação contra dados reais

Os testes sintéticos não substituem comparar a migração com dados reais. Ao refatorar `from_v53/` ou `from_json_v13.py`, rode a implementação antiga e a nova sobre **cópias** dos backups (`data/*.v53_backup.sqlite`, `data/*.pre_nojson_backup.sqlite`) e compare o conteúdo das tabelas, ignorando os timestamps de `source_records`. Nunca migre os arquivos de `data/` diretamente num teste.

## Limitações conhecidas

- Os carregadores usam `fetchall()` sobre tabelas inteiras; adequado para milhares de obras, mas consumiria muita memória com dezenas de milhares.
- `migrate_courses` e `migrate_venues` ainda são funções longas (≈140 e ≈115 linhas) e não têm testes de comportamento próprios; os testes sintéticos cobrem pessoas e obras.
- A migração `from_json_v13` é verificada só pela comparação com dados reais e pelos testes de detecção/falha, não por testes de regras individuais.
