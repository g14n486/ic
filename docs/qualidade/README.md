# Qualidade dos dados: cobertura, erros e viés

Esta pasta documenta **o quanto se pode confiar nos dados** do projeto e **em que direção eles estão distorcidos**. Foi escrita para uso em pesquisa: cada afirmação diz se foi *medida*, *verificada no código ou log*, *inferida* ou é *hipótese*.

## Ordem de leitura

| Documento | Para quê |
|---|---|
| [taxonomia_de_erros.md](taxonomia_de_erros.md) | Catálogo de erros (E1…E13): evidência, detecção, efeito, estado |
| [vieses.md](vieses.md) | Catálogo de vieses (V1…V11) com **regra de relato** para cada um |
| [avaliacao_do_banco_2026-12-09.md](avaliacao_do_banco_2026-12-09.md) | Avaliação do banco: pontos fortes, problemas e o que foi (ou não) corrigido |
| [baseline_2026-12-09.md](baseline_2026-12-09.md) | Números medidos antes de qualquer correção, com SHA-256 do banco |
| [identidade.md](identidade.md) | Auditoria de homônimos: sinais a favor/contra por docente e planilha de revisão |
| [protocolo_validacao.md](protocolo_validacao.md) | Como medir precisão e recall com um gold set anotado |
| [plano.md](plano.md) | Fases, estado de cada entrega e ordem recomendada |
| [decisoes_pendentes.md](decisoes_pendentes.md) | O que depende do pesquisador (D1…D10) |
| [registro_de_correcoes.md](registro_de_correcoes.md) | Erros das próprias análises e ferramentas, e como foram corrigidos |

Relatórios gerados (não editar à mão): [`reports/qualidade/`](../../reports/qualidade/).

## Regra de ouro para qualquer texto de pesquisa

Antes de citar um número do banco, confira em [vieses.md](vieses.md) a **regra de relato** do viés aplicável e acompanhe o resultado da tabela de cobertura (por década e por camada de identificador). Pontos que mais mudam conclusões hoje:

1. **V2/E1:** o passado está subestimado (truncamento por recência + cobertura crescente).
2. **V1:** o painel só tem docentes atuais.
3. **V3/E2:** docentes sem ORCID estão sub-representados e há identificadores de homônimos.
4. **E4/V4:** "texto não coletado" ≠ "texto indisponível".

## Reproduzir os números

```bash
# Relatório de cobertura (somente leitura); falha com código 3 se algum portão for violado
uv run audit-research coverage --output reports/qualidade/cobertura_AAAA-MM-DD.md \
    --min-openalex-recall 0.8 --max-retryable-share 0.2 --max-defective-works 0

# Triagem de atribuição (orienta revisão manual; não é veredito)
uv run audit-research attribution --output reports/qualidade/atribuicao_AAAA-MM-DD.md

# Identidade: sinais a favor/contra por docente + planilha de revisão (D3)
uv run audit-research identity --output reports/qualidade/identidade_AAAA-MM-DD.md --review-sheet data/gold/revisao_identidade.csv

# Gold set: sorteio reproduzível (semente obrigatória) e avaliação
uv run audit-research rescore --output reports/qualidade/rescore_AAAA-MM-DD.md   # simulação; --apply faz backup e grava
uv run audit-research gold-sample --size 200 --seed 20261209 --output data/gold/amostra.csv
uv run audit-research gold-evaluate data/gold/amostra_anotada.csv
```

Todos os comandos abrem o banco em modo somente leitura (`mode=ro`) e o relatório registra o SHA-256 do arquivo auditado. Código em `packages/research-audit/`; testes em `tests/test_research_audit.py`.

## Como manter esta documentação

- Um número no texto sempre aponta para um relatório gerado ou para uma consulta reproduzível.
- Novo erro ou viés: acrescentar à taxonomia ou ao catálogo com id sequencial, evidência e estado; descobrir que algo estava errado: acrescentar linha em [registro_de_correcoes.md](registro_de_correcoes.md).
- Depois de recoleta ou correção de dados, gerar **nova** linha de base datada; nunca sobrescrever a anterior.
