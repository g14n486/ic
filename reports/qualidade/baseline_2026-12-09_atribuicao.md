# Triagem de atribuição de obras

- Gerado em: `2026-12-10T00:44:43Z` (UTC)
- Banco: `data/fea_usp_docentes.sqlite`
- SHA-256 do banco: `14aa2bbcf585e10d58aee18e631350725d062ea47180593d0741ab894b8e835c`

> **Isto é triagem, não veredito.** Uma obra é sinalizada quando o texto de tópico traz vocabulário claramente clínico, de laboratório ou de engenharia (`lexicon.py`); a heurística erra nos dois sentidos e sua precisão ainda não foi medida. Nenhum docente deve ser corrigido ou removido sem conferência manual; registre a decisão em `faculty_overrides.toml` com motivo e fonte.

Limiares: contaminação parcial ≥ 30% das obras fora da área; identidade provavelmente errada quando, além disso, ≥ 60% e o tópico do próprio autor também está fora.

| Veredito | Docentes |
|---|---|
| likely_wrong_identity | 4 |
| partial_contamination | 0 |
| person_topic_flag_only | 7 |
| clean | 37 |
| insufficient_evidence | 85 |

## Casos para revisão

### Danilo Paula de Souza (id 19) — `likely_wrong_identity`

- Obras no banco: 12; julgáveis (com tópico): 8; fora da área: 6 (75%)
- Tópico do autor fora da área: sim

| Obra | Ano | Tópico | Termos que casaram | Título |
|---|---|---|---|---|
| 392 | 2026 | Infectious Diseases and Mycology | infect, mycolog | Estudo dos diferentes genótipos de lentivirus de pequenos ruminates no Brasil e  |
| 478 | 2025 | Cardiac electrophysiology and arrhythmias | arrhythm, cardiac, electrophysiolog | Corrigendum to “The pesticide fungicide difenoconazole modulates the biophysical |
| 517 | 2025 | Layered Double Hydroxides Synthesis and Applications | hydroxide | Experimental Design of Composites Based on Layered Double Hydroxide, PVP, and PV |
| 587 | 2024 | Food Chemistry and Fat Analysis | food chemistry | DESENVOLVIMENTO DE CHOCOLATE A PARTIR DA SUBSTITUIÇÃO PARCIAL DO NIBS POR GERGEL |
| 592 | 2024 | Food composition and properties | food composition | DESENVOLVIMENTO DE BOLOS E COOKIES INCORPORANDO A TORTA DE GERGELIM COMO FORMA D |

### Carlos Marques Pinho (id 105) — `likely_wrong_identity`

- Obras no banco: 132; julgáveis (com tópico): 103; fora da área: 77 (75%)
- Tópico do autor fora da área: sim

| Obra | Ano | Tópico | Termos que casaram | Título |
|---|---|---|---|---|
| 359 | 2026 | Colorectal and Anal Carcinomas | carcinom, colorectal | Efficacy and safety of chemoradiation with cisplatin plus capecitabine in locali |
| 377 | 2026 | Colorectal Cancer Surgical Treatments | cancer, colorectal, surg | Local recurrence in rectal cancer: from detection to structured reporting |
| 396 | 2026 | Inflammatory Bowel Disease | bowel | Upper and small bowel Crohn's disease in Brazilian children: Phenotypic characte |
| 399 | 2026 | Colorectal Cancer Surgical Treatments | cancer, colorectal, surg | Rectal Neovagina With Turnbull–Cutait: A Solution for Large Rectovaginal Fistula |
| 400 | 2026 | Colorectal Cancer Surgical Treatments | cancer, colorectal, surg | Managing Reach Problems in Pouch Surgery: Lengthening Maneuvers and S-Pouch Crea |

### Rodrigo de Losso da Silveira Bueno (id 57) — `likely_wrong_identity`

- Obras no banco: 38; julgáveis (com tópico): 18; fora da área: 11 (61%)
- Tópico do autor fora da área: sim

| Obra | Ano | Tópico | Termos que casaram | Título |
|---|---|---|---|---|
| 1253 | 2026 | Dental materials and restorations | dental | Precision and predictability in tooth rehabilitation using a chairside digital w |
| 1266 | 2026 | Dental Implant Techniques and Outcomes | dental | Analysis of osseodensification with two drill systems versus conventional techni |
| 1275 | 2026 | Oral microbiology and periodontitis research | periodont | Effect of LPS and IFN-γ transient inflammatory priming on periodontal ligament c |
| 1291 | 2025 | Dental materials and restorations | dental | Forensic behavior of dental posts under high temperatures: macroscopic and imagi |
| 1326 | 2025 | Dental materials and restorations | dental | Clinical maneuvers comprising the preparation of the dental substrate, the const |

### Manuel Enriquez Garcia (id 82) — `likely_wrong_identity`

- Obras no banco: 15; julgáveis (com tópico): 5; fora da área: 3 (60%)
- Tópico do autor fora da área: sim

| Obra | Ano | Tópico | Termos que casaram | Título |
|---|---|---|---|---|
| 1012 | 2025 | AI in cancer detection | cancer | USE OF THE NUCLEAR IRREGULARITY INDEX IN THE PROGRESSION OF ORAL CAVITY CARCINOM |
| 1102 | 2023 | Urological Disorders and Treatments | urolog | Morphogenesis of penis and spongy urethraduring human gestation |
| 1152 | 2022 | Cancer Cells and Metastasis | cancer | Caracterización de marcadores de células madre tumorales en cáncer escamocelular |

### Sérgio Pinheiro Almeida (id 60) — `person_topic_flag_only`

- Obras no banco: 8; julgáveis (com tópico): 6; fora da área: 1 (17%)
- Tópico do autor fora da área: sim

| Obra | Ano | Tópico | Termos que casaram | Título |
|---|---|---|---|---|
| 1366 | 2024 | Advanced machining processes and optimization | machining | EFFECT OF CUTTING FLUID ON SURFACE FINISH OF 316L DURING MILLING FROM PIECES OBT |

### Denise Cavallini Cyrillo (id 72) — `person_topic_flag_only`

- Obras no banco: 18; julgáveis (com tópico): 8; fora da área: 1 (12%)
- Tópico do autor fora da área: sim

| Obra | Ano | Tópico | Termos que casaram | Título |
|---|---|---|---|---|
| 656 | 2026 | Food Nutrient Composition and Product Development | nutrient | Tabela brasileira de Composição de Alimentos-USP: compilação de dados a serviço  |

### Bruno Gabriel Witzel de Souza (id 16) — `person_topic_flag_only`

- Obras no banco: 1; julgáveis (com tópico): 0; fora da área: 0
- Tópico do autor fora da área: sim

### Leila Albuquerque Rocha Pereira (id 34) — `person_topic_flag_only`

- Obras no banco: 12; julgáveis (com tópico): 8; fora da área: 0 (0%)
- Tópico do autor fora da área: sim

### Marcos Ross Fernandes (id 39) — `person_topic_flag_only`

- Obras no banco: 7; julgáveis (com tópico): 5; fora da área: 0 (0%)
- Tópico do autor fora da área: sim

### Darcy Carvalho (id 70) — `person_topic_flag_only`

- Obras no banco: 0; julgáveis (com tópico): 0; fora da área: 0
- Tópico do autor fora da área: sim

### Heraldo Barbuy (id 110) — `person_topic_flag_only`

- Obras no banco: 4; julgáveis (com tópico): 0; fora da área: 0
- Tópico do autor fora da área: sim

