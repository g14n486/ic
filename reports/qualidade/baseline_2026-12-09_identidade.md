# Auditoria de identidade (ORCID / OpenAlex)

Gerado em 2026-12-10T01:35:33Z · banco `data/fea_usp_docentes.sqlite` · SHA-256 `14aa2bbcf585e10d58aee18e631350725d062ea47180593d0741ab894b8e835c`

**Instrumento de triagem, não veredito.** Reúne sinais a favor e contra a identidade de cada docente. Cada caso sinalizado exige decisão humana registrada (planilha de revisão). A precisão deste instrumento ainda não foi medida. Os sinais `author_topic_off` e `works_off_topic` vêm do mesmo identificador OpenAlex e são correlacionados; só `career_non_economics` (texto do ORCID) é fonte independente.

## Resumo

| Situação | Docentes |
|---|---|
| Sem sinal contra, com sinal a favor | 41 |
| Sem evidência para nenhum lado | 81 |
| Um sinal contra: revisar | 7 |
| Dois ou mais sinais contra: provável homônimo | 4 |

## Casos que exigem decisão

| Docente | Situação | Sinais contra | Termos da formação | Id provavelmente errado |
|---|---|---|---|---|
| Bruno Gabriel Witzel de Souza | Um sinal contra: revisar | author_topic_off | - | - |
| Danilo Paula de Souza | Dois ou mais sinais contra: provável homônimo | author_topic_off, works_off_topic | - | openalex |
| Leila Albuquerque Rocha Pereira | Um sinal contra: revisar | author_topic_off | - | openalex |
| Marcos Ross Fernandes | Um sinal contra: revisar | author_topic_off | - | - |
| Rodrigo de Losso da Silveira Bueno | Dois ou mais sinais contra: provável homônimo | career_non_economics, author_topic_off, works_off_topic | dentist, odontolog | - |
| Sérgio Pinheiro Almeida | Um sinal contra: revisar | author_topic_off | - | - |
| Darcy Carvalho | Um sinal contra: revisar | author_topic_off | - | - |
| Denise Cavallini Cyrillo | Um sinal contra: revisar | author_topic_off | - | openalex |
| Manuel Enriquez Garcia | Dois ou mais sinais contra: provável homônimo | career_non_economics, author_topic_off, works_off_topic | biolog | - |
| Carlos Marques Pinho | Dois ou mais sinais contra: provável homônimo | author_topic_off, works_off_topic | - | - |
| Heraldo Barbuy | Um sinal contra: revisar | author_topic_off | - | - |
