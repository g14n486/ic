# Protocolo de validação (gold set)

Sem uma referência anotada à mão **não existe taxa de erro medida**: a confiança do pipeline é constante (E3) e a triagem de homônimos é uma heurística sem precisão conhecida (E13). Este protocolo define como medir (1) a **precisão** das atribuições obra → docente e (2) o **recall** da coleta, com incerteza explícita.

Instrumentos: `audit-research gold-sample` (sorteia a planilha) e `audit-research gold-evaluate` (calcula a precisão). Código em `packages/research-audit/src/research_audit/gold.py`, testado em `tests/test_research_audit.py`.

## 1. O que se mede

| Medida | Pergunta | Unidade |
|---|---|---|
| **Precisão da atribuição** | Das obras atribuídas a um docente, que fração é realmente dele? | autoria (docente × obra) |
| **Recall da coleta** | Das obras reais de um docente, que fração está no banco? | obra de referência |
| **Precisão e recall da triagem** (E13) | A triagem sinaliza as autorias erradas e só elas? | autoria |

Precisão e recall usam **referências diferentes**, porque a precisão se mede olhando o que está no banco e o recall exige uma lista independente do que *deveria* estar.

## 2. Precisão da atribuição

### 2.1 Amostragem

`audit-research gold-sample --size 200 --seed <inteiro> --output <csv>`

Gera **dois arquivos**: a planilha de anotação (`<csv>`) e o arquivo-chave `<csv sem extensão>.key.csv`, que mapeia cada linha ao seu estrato. A planilha **não contém o estrato**, porque `flagged_faculty` revelaria ao anotador quais linhas a triagem sinalizou. Entregue só a planilha; a chave é usada apenas na avaliação.

- **Semente obrigatória.** A semente faz parte do registro da pesquisa: mesmo banco + mesma semente = mesma planilha, para que dois anotadores recebam as mesmas linhas.
- **Estratos com partes iguais** (`size / 3` cada), para que grupos raros e arriscados não sejam diluídos pelos grandes e quase sempre corretos:
  1. `flagged_faculty`: docentes sinalizados pela triagem (risco alto);
  2. `orcid+openalex`: docentes com os dois identificadores;
  3. `openalex_only`: docentes só com OpenAlex.
- Docentes sem nenhum ID forte não têm obras e ficam fora da amostra (consequência de V3; o recall os cobre).
- Se um estrato tiver menos linhas do que a cota, todas entram. O relatório informa o *n* real por estrato.

**Limite conhecido.** A amostra é por **autoria**, não por docente; docentes com muitas obras têm mais peso. Para estimar a precisão **por docente**, sorteie primeiro docentes e depois obras (variante a implementar se necessário).

### 2.2 Anotação

Colunas a preencher: `label`, `annotator`, `notes`. As demais são contexto.

| Rótulo | Quando usar |
|---|---|
| `correct` | Há evidência de que a obra é do docente (afiliação USP/FEA na página da obra, DOI com o nome e a instituição, currículo Lattes, coautores conhecidos, tema compatível **e** confirmação por outra fonte). |
| `incorrect` | Há evidência de que a obra é de outra pessoa (afiliação, área e coautores incompatíveis, ou o mesmo nome claramente de outro autor). |
| `uncertain` | Não foi possível decidir com as fontes disponíveis. **É um resultado legítimo; não force uma resposta.** |

Regras:

1. **Consultar a fonte primária** (página da obra/DOI, ORCID, Lattes), não só o título e o tópico que o banco mostra: tema sozinho não prova autoria.
2. **Anotar sem olhar o veredito da triagem** (a planilha não traz o estrato; a chave fica separada), para não contaminar o rótulo (V11). O anotador não deve rodar `audit-research attribution` antes de terminar.
3. **Anotação dupla** em, no mínimo, 20% das linhas, por dois anotadores independentes. Discordâncias são resolvidas por um terceiro ou por consenso registrado em `notes`.
4. Registrar na coluna `notes` a evidência decisiva (URL ou identificador), de forma que o rótulo seja auditável.

### 2.3 Avaliação

`audit-research gold-evaluate <csv anotado>` (lê `<csv>.key.csv` ao lado; ou `--key <arquivo>`) informa:

- **Precisão** = `correct / (correct + incorrect)`, com **intervalo de Wilson de 95%**. O intervalo de Wilson é adequado para amostras pequenas e proporções próximas de 0 ou 1; 10/10 corretos **não** é 100% com certeza (limite inferior ≈ 0,72).
- **Limite inferior pessimista:** as `uncertain` contadas como erradas, de modo que a dúvida nunca seja escondida.
- **Por estrato**, para ver onde o erro se concentra.
- Linhas sem rótulo são contadas à parte; um rótulo fora de `correct/incorrect/uncertain`, ou uma linha ausente da chave, interrompe a avaliação com erro.

**Acordo entre anotadores.** Ainda **não implementado** no código: calcular o kappa de Cohen (ou a taxa de concordância simples) das linhas duplicadas e registrá-lo junto da avaliação. Até lá, informar a taxa de concordância bruta.

### 2.4 Metas (decisão D1)

Proposta inicial, a confirmar: precisão ≥ 95% no limite inferior do intervalo para cada estrato `orcid+openalex` e `openalex_only`. Abaixo disso, recoletar ou corrigir antes de qualquer análise por docente.

## 3. Recall da coleta

A referência é uma lista **independente** do OpenAlex (V10):

1. Sortear *k* docentes (por camada de ID).
2. Para cada um, obter a lista de publicações do currículo Lattes (ou outra fonte do docente) e registrar `docente, obra de referência (título/DOI), no_banco (sim/não), observação`.
3. Recall do docente = obras de referência encontradas / obras de referência; agregar com intervalo de Wilson.

Limite: o Lattes tem seus próprios vieses (autodeclaração, tipos que o OpenAlex não cobre); o recall resultante é **em relação ao Lattes**, e deve ser chamado assim.

## 4. Triagem de homônimos (E13)

Com o gold set anotado, avaliar a triagem como classificador de autorias incorretas:

- **Precisão da triagem** = autorias `incorrect` entre as sinalizadas;
- **Recall da triagem** = autorias `incorrect` sinalizadas entre todas as `incorrect`.

Reservar **metade do gold set como amostra de teste** que não pode ser usada para ajustar o léxico (V11); ajustes só na outra metade.

## 5. Registro e versionamento

- Guardar a planilha anotada em `data/gold/` (ignorada pelo git, pois pode ter notas sensíveis) e **registrar no repositório** apenas: semente, SHA-256 do banco de origem, data, anotadores (iniciais), número de linhas por rótulo e o relatório de `gold-evaluate`.
- O gold set é **datado**: depois de recoleta ou correção de E1, é preciso sortear e anotar de novo (ou, no mínimo, reavaliar quais linhas ainda existem).

## 6. Quando repetir

Após qualquer das mudanças: recoleta completa; alteração do casamento de pessoas ou dos overrides; mudança do léxico; troca de versão de fonte (por exemplo, nova API do OpenAlex).

## 7. Ameaças à validade

- **Tamanho da amostra:** com 200 linhas em 3 estratos (≈ 67 por estrato), o intervalo de 95% para precisão ≈ 90% tem cerca de ±7 pontos percentuais; é maior se um estrato tiver menos linhas que a cota.
- **Anotador único em parte das linhas:** sem acordo medido, a precisão pode refletir o critério de um único anotador.
- **Evidência indisponível:** páginas fechadas ou sem afiliação elevam a taxa de `uncertain`; reportar essa taxa.
