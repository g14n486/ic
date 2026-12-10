# Registro de correções

Em pesquisa, um erro encontrado e corrigido vale mais registrado do que escondido. Este arquivo lista **afirmações e resultados que estavam errados ou imprecisos** durante o trabalho de qualidade de dados, como foram detectados e o que mudou. Inclui erros das ferramentas e das análises preliminares, não só dos dados.

| # | Data | O que estava errado | Como foi detectado | Correção |
|---|---|---|---|---|
| C1 | 2026-12-09 | Análise preliminar afirmava que o score "não percebe" docentes com identificador errado. | Execução de `run_database_audit` sobre uma cópia do banco. | O `audit.py` **já sinaliza 11 docentes** (`non_economics_topics_detected`), mas só no relatório; o score persistido não muda (E6). O problema real é a sinalização não chegar ao dado, e não a falta de detecção. |
| C2 | 2026-12-09 | Triagem por obra baseada em lista de termos "relevantes" de economia (reuso do critério do autor). | Resultado implausível: 0 docentes "limpos" e 37 com contaminação parcial; conferência dos tópicos mostrou 718 de 822 obras classificadas "fora da área", quase todas de economia. | Versão descartada. Substituída por léxico de vocabulário clínico/laboratório com contexto econômico como exceção (`lexicon.py`), com testes de regressão para os tópicos que a primeira versão errava. Ver E13 e V11. |
| C3 | 2026-12-09 | Afirmou-se que Rodrigo de Losso era "economista real com obras contaminadas", e depois que "as 38 obras são de odontologia" por amostragem de 8 títulos. | Leitura dos **38 títulos**. | Os 38 títulos são de odontologia, logo ORCID **e** OpenAlex apontam para um homônimo; não se trata de contaminação parcial. A afirmação sobre a pessoa ser economista é conhecimento externo, não dado do banco. A triagem acusa só 61% das obras julgáveis (falso negativo). |
| C4 | 2026-12-09 | Recall de 29,9% (obras guardadas ÷ obras declaradas). | Revisão do cálculo ao implementar o indicador. | Passa a limitar cada docente ao seu declarado, para que excesso em um não esconda falta em outro: **26,8%**. |
| C5 | 2026-12-09 | "880 obras só com falhas transitórias e 7 com falha definitiva". | Implementação da classificação por obra. | Regra nova: se **qualquer** fonte falhou de forma transitória, a obra é `retryable` (um novo `retry` ainda pode funcionar). Resultado: 887 `retryable`, 0 `exhausted`. |
| C6 | 2026-12-09 | A causa do recall baixo estava em aberto (limite de 200 obras, filtros, etc.). | Leitura dos logs de coleta: 5 respostas 200 e 4 respostas 401 nas requisições de lote. | Causa identificada (E1): paginação truncada por HTTP 401 na segunda página, tratada como "sem mais resultados". Defeito corrigido no relato; **a causa do 401 permanece hipótese** (chave de API). |
| C7 | 2026-12-09 | Protocolo dizia que o anotador não vê o veredito da triagem, mas a planilha trazia a coluna `stratum`, que revela as linhas sinalizadas. | Releitura do protocolo contra o formato do CSV. | A planilha não tem mais o estrato; ele vai para um arquivo-chave separado usado só na avaliação. Teste: `test_gold_sample_is_reproducible_blind_and_stratified`. |
| C8 | 2026-12-09 | Rascunhos da documentação continham números errados ou não verificados (parcelas por docente em E2; contagens de chefias em V2: "33/16" em vez de **31/15**). | Conferência de cada número contra o relatório gerado e consultas diretas. | Corrigidos antes da publicação. A tabela de E2 hoje reproduz os valores do relatório. |
| C9 | 2026-12-09 | Primeiros testes do pacote de auditoria com contagens esperadas incorretas (4 obras sem tentativa foram contadas como 3; limite de Wilson comparado com igualdade exata em ponto flutuante). | Falha dos próprios testes. | Erro do teste, não do código; corrigido. |

## Como usar este registro

- Ao encontrar um erro (nos dados, na ferramenta ou numa afirmação), **acrescentar uma linha** com data, descrição, detecção e correção, em vez de editar a história.
- Se uma correção muda um número já citado em algum texto, atualizar o texto e referenciar o item aqui.
- Itens que continuam como **hipótese** (por exemplo, a causa do HTTP 401) ficam marcados na [taxonomia](taxonomia_de_erros.md) até serem verificados.
