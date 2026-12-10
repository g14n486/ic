# Auditoria de identidade (homônimos)

Comando: `uv run audit-research identity [--output relatorio.md] [--review-sheet revisao.csv]`. Somente leitura (`mode=ro`). Resultado de referência: [`reports/qualidade/baseline_2026-12-09_identidade.md`](../../reports/qualidade/baseline_2026-12-09_identidade.md).

## Para que serve

Reúne, por docente, os sinais **a favor** e **contra** o ORCID e o OpenAlex guardados serem da pessoa certa, e gera uma planilha de revisão com colunas de decisão em branco (insumo da decisão [D3](decisoes_pendentes.md)). **É triagem, não veredito**: nada é removido, nenhum override é escrito. A precisão do instrumento **não foi medida** (depende do gold set, [protocolo](protocolo_validacao.md)).

## Sinais

| Sinal | Fonte | Direção | Observação |
|---|---|---|---|
| `career_non_economics` | formação e emprego do ORCID (pt/es/en, sem acento) | contra | Só dispara se **não** houver vocabulário de economia/administração/FEA no mesmo texto: economistas mudam de área |
| `author_topic_off` | campo/tópico do autor no OpenAlex | contra | Já existia como `has_relevant_academic_domain` |
| `works_off_topic` | tópicos das obras guardadas ([atribuição](../../reports/qualidade/baseline_2026-12-09_atribuicao.md)) | contra | Derivado do **mesmo** id OpenAlex: correlacionado com o anterior |
| `career_economics` | mesmo texto do ORCID | a favor | |
| `works_clean` | triagem de obras | a favor | |
| `lattes_id_present` | `persons.lattes_id` | nota | Não confirma: a origem do vínculo não foi verificada |

Situação: **2+ sinais contra** → provável homônimo; **1** → revisar; **0 com sinal a favor** → confirmado; **0 sem nada** → não verificado. O campo `likely_wrong_source` aponta qual id desconfiar: texto do ORCID aponta economia e o perfil OpenAlex diverge → `openalex`; o inverso → `orcid`.

## Resultado na linha de base (medido, 133 docentes)

| Situação | Docentes |
|---|---|
| Confirmado | 41 |
| Não verificado | 81 |
| Revisar (1 sinal) | 7 |
| Provável homônimo (2+ sinais) | 4 |

Os 11 sinalizados são **os mesmos** que o teste de campo do autor já apontava. O que o instrumento acrescenta:

1. **Confirmação independente** para Losso e Garcia, pelo texto do ORCID (Odontologia; Biologia Celular). Pinho e Danilo continuam apoiados só em sinais do OpenAlex.
2. **Direção do erro** em Danilo (ORCID coerente com a FEA, perfil OpenAlex divergente), o que sugere descartar o id do OpenAlex e manter o do ORCID. É inferência, a confirmar na revisão.
3. **Registro estruturado** para decisão.

**Atenção a falsos alarmes:** Denise Cavallini Cyrillo e Leila Albuquerque Rocha Pereira aparecem como "revisar / openalex". Podem ser economistas de saúde ou áreas afins (hipótese minha, não verificada). Por isso um único sinal nunca basta.

## Limites conhecidos

- **Cobertura:** 81 docentes (61%) saem "não verificados": sem formação/emprego no ORCID e sem obras com tópico. O instrumento não ajuda onde falta dado (o mesmo mecanismo de E1/E7).
- **Léxico de obras incompleto:** "chemistry" e ciência de alimentos não entram (adicionar "food" geraria falsos positivos com segurança alimentar). Alterar o léxico muda a linha de base da triagem; fazer só com nova linha de base datada.
- **Léxico de formação restrito** a saúde, ciências da vida, química e agronomia (onde os homônimos apareceram). Física e engenharia ficaram de fora de propósito.
- **Não detecta** homônimo da mesma área (outro economista com o mesmo nome).
- **Falta o sinal mais forte:** afiliação por autoria (E7), que exige recoleta (D7).

## Como usar a planilha

Preencher `decision` (`manter`, `descartar_orcid`, `descartar_openalex`, `descartar_ambos`), `reason` e `source_checked` (página consultada). Só depois transcrever para `faculty_overrides.toml`. A planilha contém nomes de docentes e deve ficar fora do controle de versão.
