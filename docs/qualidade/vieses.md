# Catálogo de vieses

Viés aqui significa **erro sistemático de seleção ou de medição** que desloca uma conclusão numa direção previsível, mesmo quando cada registro individual está correto. Difere de erro pontual ([taxonomia_de_erros.md](taxonomia_de_erros.md)): corrigir um registro não elimina o viés, porque ele vem da forma como o conjunto foi montado.

Cada entrada traz: **mecanismo** neste projeto, **evidência**, **direção** do deslocamento, **inferências afetadas**, **mitigação** e a **regra de relato** que qualquer resultado deve cumprir. Os números vêm de [`baseline_2026-12-09_cobertura.md`](../../reports/qualidade/baseline_2026-12-09_cobertura.md) (banco com SHA-256 `14aa2bbc…e835c`) e usam a convenção de evidência da taxonomia: **medido**, **verificado**, **inferido**, **hipótese**.

## Resumo

| Id | Viés | Direção | Gravidade para análise histórica |
|---|---|---|---|
| [V1](#v1) | Sobrevivência: painel só com docentes atuais | Superestima continuidade e produtividade média | Alta |
| [V2](#v2) | Temporal: cobertura cresce com o ano; truncamento por recência | Subestima o passado | Crítica |
| [V3](#v3) | Camada de identificador: ORCID/OpenAlex/nenhum | Subestima quem não tem ORCID | Crítica |
| [V4](#v4) | Acesso aberto e ordem de tentativa | Corpus de texto enviesado a obras abertas | Alta |
| [V5](#v5) | Idioma e cobertura regional | Subestima produção em português | Média |
| [V6](#v6) | Classificação de tipo de obra | Distorce comparações por tipo | Alta |
| [V7](#v7) | Viés do instrumento de triagem | Penaliza interdisciplinaridade | Média |
| [V8](#v8) | Casamento por nome | Mais erro para nomes comuns | Alta |
| [V9](#v9) | Disponibilidade de fontes | Sem teses, orientações e produção institucional | Alta |
| [V10](#v10) | Medida circular (OpenAlex avaliado com OpenAlex) | Recall e correção superestimados | Alta |
| [V11](#v11) | Viés do analista | Ajuste aos casos conhecidos | Média |

---

<a id="v1"></a>
## V1 — Sobrevivência

**Mecanismo.** O painel é construído a partir das listagens atuais do portal da FEA e de chefias históricas. Docentes que saíram, se aposentaram sem vínculo ou faleceram não entram.

**Evidência (medido).** 133 docentes; **0** sem afiliação vigente (`end_date IS NULL` em todos). Os dados cobrem 1945–2026, mas o painel é "quem está aqui hoje".

**Direção.** Quem permaneceu tende a ser mais produtivo e mais bem documentado. A produtividade média histórica fica **superestimada**; evasão, rotatividade e carreiras curtas ficam invisíveis.

**Inferências afetadas.** Qualquer coisa histórica: evolução da produção do departamento, temas abandonados, composição por época, tempo de carreira.

**Mitigação.** Incluir ex-docentes com data de saída (`left_at`), a partir de chefias históricas e do histórico de disciplinas (decisão D6). Enquanto isso, **restringir as conclusões a "docentes atuais"**.

**Regra de relato.** Declarar que o painel contém apenas docentes em exercício na data da coleta. Não usar "o departamento produziu…" para períodos anteriores.

---

<a id="v2"></a>
## V2 — Temporal: cobertura crescente e truncamento por recência

Há **duas** forças distintas que se somam. É essencial separá-las.

**(a) Cobertura crescente das fontes (estrutural).** *Medido*, por década:

| Década | Obras | Com DOI | Com resumo | Texto baixado |
|---|---|---|---|---|
| 1980 | 16 | 0,0% | 0,0% | 6,2% |
| 1990 | 36 | 30,6% | 5,6% | 13,9% |
| 2000 | 179 | 61,5% | 13,4% | 41,9% |
| 2010 | 473 | 75,9% | 9,9% | 32,1% |
| 2020 | 967 | 77,1% | 73,3% | 57,1% |
| sem ano | 10 | 70,0% | 0,0% | 90,0% |

DOI e resumo se concentram nos anos 2020 (resumo: 73% contra 10–13% nas décadas anteriores). Comparações de conteúdo entre épocas medem a **cobertura do OpenAlex**, não a mudança do que se produz.

**(b) Truncamento por recência (defeito de coleta, E1).** A paginação ordenava por ano decrescente e parou na primeira página de cada lote (200 obras por 25 autores) ([E1](taxonomia_de_erros.md#e1)). Isso retira **as obras mais antigas** dos docentes com mais produção ou mais tempo de carreira, e não é um fenômeno da literatura.

**Evidência de (b).** *Medido:* os 10 docentes de menor recall (todos com ≥ 20 obras declaradas e **0** no banco) têm, em 9 dos 10 casos, afiliação registrada desde 1966–1985 e métricas anuais no OpenAlex desde 1960–1983, isto é, carreiras longas. Dos 31 docentes com cargo de chefia ou vice-chefia e OpenAlex ID, 15 não têm nenhuma obra no banco, e os 2 professores eméritos com OpenAlex ID têm 0. Ao todo, 58 dos 133 docentes não têm obra coletada, e 58% das obras do banco são dos anos 2020. A associação com a duração da carreira é uma **leitura dos dados, não um teste**: não há controle por área ou por ORCID.

**Direção.** Subestima o passado em volume, em resumo, em DOI e em texto. **Não é possível separar (a) e (b) com os dados atuais**; depois da recoleta, (b) desaparece e (a) permanece.

**Mitigação.** Resolver E1 e recoletar; apresentar sempre a cobertura por década junto de qualquer série temporal; limitar comparações de conteúdo a períodos com cobertura comparável (a definir com o relatório).

**Regra de relato.** Toda série temporal acompanha a coluna de cobertura por década. Não interpretar queda de produção antes de 2020 como fato.

---

<a id="v3"></a>
## V3 — Camada de identificador

**Mecanismo.** A coleta depende de ORCID e OpenAlex ID. Docentes sem ID forte não têm obras; docentes só com OpenAlex têm muito menos que os com ambos.

**Evidência (medido).**

| Camada | Docentes | Obras | Obras/docente | Declaradas no OpenAlex | Recuperadas |
|---|---|---|---|---|---|
| ORCID + OpenAlex | 72 | 1.602 | 22,2 | 4.769 | 1.482 |
| Só OpenAlex | 30 | 74 | 2,5 | 1.035 | 74 |
| Sem ID forte | 31 | 0 | 0,0 | n/d | 0 |

Parte da diferença entre "só OpenAlex" e "ambos" é **artefato do defeito E1** (o lote de 25 autores mantém só as 200 obras mais recentes de todos); outra parte vem de a via ORCID trazer obras (848) que a via OpenAlex não trouxe. A decomposição exata **não está medida**.

**Direção.** Subestima, de forma desigual, os docentes sem ORCID ou com ORCID recente, o que se correlaciona com idade e carreira (não testado).

**Inferências afetadas.** Rankings e comparações entre docentes; redes de coautoria; qualquer estatística "por docente".

**Mitigação.** Recoleta após E1; busca ativa de IDs (Lattes, BDPI) para os 31 sem ID; análise sempre estratificada por camada.

**Regra de relato.** Nunca comparar docentes de camadas diferentes sem estratificar ou ponderar; informar a camada de cada docente.

---

<a id="v4"></a>
## V4 — Acesso aberto e ordem de tentativa

**Mecanismo.** O texto completo só é baixado quando há versão aberta e a fonte responde. Além disso, o resultado depende da **ordem** em que as obras foram tentadas e de quando cada fonte atingiu o limite de requisições.

**Evidência (medido).** 794 de 1.681 obras com texto (47,2%); as 887 restantes têm só falhas transitórias (E4). Status de acesso aberto: `unknown` 469, `gold` 456, `green` 369, `closed` 232, `hybrid` 71, `diamond` 47, `bronze` 37.

**Direção.** O corpus de texto sobre-representa obras abertas (e as tentadas antes do limite). Conclusões sobre conteúdo valem para **obras acessíveis**, não para toda a produção.

**Mitigação.** Retry com backoff (D4); reportar sempre a parcela `downloaded / retryable / exhausted`; para estimativas, comparar obras baixadas e não baixadas em características observáveis (ano, tipo, periódico).

**Regra de relato.** Declarar a cobertura de texto e que ela é condicionada a acesso aberto.

---

<a id="v5"></a>
## V5 — Idioma e cobertura regional

**Mecanismo.** O OpenAlex cobre pior periódicos locais e em português; resumos e tópicos são mais escassos neles.

**Evidência (medido).** Idioma das obras: português 1.207; inglês 457; espanhol 14; francês 3 (≈ 72% em português). Metadados (resumo, tópico) estão faltando em proporção maior fora do eixo internacional, **mas essa relação não foi testada** (hipótese).

**Direção.** Subestima a produção em português e a de veículos nacionais; análises de texto/tópico tendem a refletir a parcela em inglês.

**Mitigação.** Medir a completude de metadados por idioma antes de qualquer análise de conteúdo (indicador a acrescentar ao relatório).

**Regra de relato.** Informar a distribuição de idioma e qualquer diferença de completude entre idiomas.

---

<a id="v6"></a>
## V6 — Classificação de tipo de obra

**Evidência (medido).** `other` = 665 obras (39,6%); artigo 409 (24,3%); texto para discussão 386 (23,0%); capítulo 85; congresso 62; livro 32; relatório 31; tese 11.

**Mecanismo.** O mapeamento de categorias do OpenAlex para os tipos do banco manda tudo o que não reconhece para `other`.

**Direção.** Contagens por tipo (por exemplo, "artigos por docente") são **subestimadas** e instáveis; o rótulo `other` mistura artigos, notícias, conjuntos de dados e itens sem classificação.

**Mitigação.** Reclassificar `other` a partir de `type`/`primary_location` do OpenAlex e anotar uma amostra para medir a precisão do mapeamento.

**Regra de relato.** Informar sempre a parcela `other`; não publicar contagens por tipo sem ela.

---

<a id="v7"></a>
## V7 — Viés do instrumento de triagem

**Mecanismo.** A detecção de homônimos usa vocabulário clínico e de laboratório ([E13](taxonomia_de_erros.md#e13)). Economistas que trabalham em saúde, energia ou alimentação têm mais chance de falso positivo; obras de fora da área sem esse vocabulário passam.

**Evidência (medido).** Para Losso, a triagem acusa 61% e a leitura manual dá 100% (falso negativo). Obras via ORCID, 100% sem tópico, não são julgadas (E8).

**Direção.** A triagem **subestima** a contaminação por homônimos e **sub-representa** os docentes cujas obras vêm via ORCID. Sua precisão e seu recall ainda não foram medidos.

**Mitigação.** Medir no gold set; enriquecer tópicos por DOI; nunca usar a triagem como filtro automático.

**Regra de relato.** A triagem pode orientar a revisão, mas não pode ser citada como taxa de erro.

---

<a id="v8"></a>
## V8 — Casamento por nome

**Mecanismo.** A atribuição de obras a docentes usa nome e contexto (`exact_name_context`). Nomes de uso comum geram mais colisões; nomes compostos e variações de grafia geram omissões.

**Evidência.** *Medido:* 1.730 atribuições com confiança constante 0,95 (E3). Os quatro casos E2 têm sobrenomes de uso comum no Brasil; **n é pequeno e a associação não foi testada estatisticamente** (hipótese).

**Direção.** Mais erro de atribuição para docentes com nomes comuns; possivelmente mais omissão para nomes incomuns ou com grafias variáveis.

**Mitigação.** Medir a precisão por estrato no gold set (o amostrador já usa estratos por camada de ID); calibrar a confiança com base nela.

**Regra de relato.** Informar a precisão medida (com intervalo) e o tamanho da amostra de validação.

---

<a id="v9"></a>
## V9 — Disponibilidade de fontes

**Evidência (medido).** Tabela de orientações **vazia**; 11 obras do tipo tese; BDPI, CAPES, OpenAIRE, BDTA e teses.usp com circuito aberto ou endpoint indisponível na última tentativa (E5).

**Direção.** O conjunto sub-representa teses, dissertações, orientações e produção institucional brasileira, que são justamente onde um departamento público costuma produzir mais fora dos periódicos internacionais.

**Mitigação.** Recoletar quando as fontes responderem (D4); relatar as fontes ausentes junto de cada análise.

**Regra de relato.** Listar as fontes que não responderam e as análises que dependem delas.

---

<a id="v10"></a>
## V10 — Medida circular

**Mecanismo.** O "recall" compara o banco com o `works_count` do **mesmo OpenAlex** que o alimenta. Esse número inclui obras de homônimos, duplicatas e itens fora do escopo.

**Evidência.** Recall medido: 26,8% (obras recuperadas limitadas ao declarado por docente; sem o limite seria 29,9%). Para docentes como Losso, o denominador contém o homônimo.

**Direção.** O recall é **uma estimativa**, e pode estar superestimado ou subestimado conforme o docente. Do mesmo modo, a correção dos IDs **não pode ser avaliada pela própria fonte**.

**Mitigação.** Referência independente: currículo Lattes ou lista de publicações do docente, em amostra (protocolo de recall em [protocolo_validacao.md](protocolo_validacao.md)).

**Regra de relato.** Sempre chamar o valor de "recall frente ao OpenAlex", nunca de "cobertura da produção".

---

<a id="v11"></a>
## V11 — Viés do analista

**Mecanismo.** O léxico e os limiares da triagem foram desenhados com casos já conhecidos (Pinho, Losso…), e o desenvolvimento de uma ferramenta de auditoria tende a se ajustar a esses casos.

**Evidência.** A primeira versão da triagem produziu um resultado implausível (nenhum docente "limpo" e 37 com contaminação parcial) e só foi rejeitada porque o resultado agregado foi conferido contra os próprios tópicos: 718 obras de economia sinalizadas ([registro_de_correcoes.md](registro_de_correcoes.md)). Se o resultado tivesse parecido plausível, o erro teria passado.

**Mitigação.** Anotação cega (anotador que não conhece o veredito da triagem), dupla anotação com acordo medido, e reserva de uma parte do gold set que **não** é usada para ajustar a triagem.

**Regra de relato.** Separar amostra de desenvolvimento e amostra de teste; informar qual foi usada em cada número.
