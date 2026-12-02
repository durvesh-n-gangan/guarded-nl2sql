# Slice 9.4: schema-constrained decoding

kaggle-7b-r3 step 436, greedy, prompt as trained; the constraint keeps every word after SQL: to keywords, functions, the prompt's schema names, numbers, quoted text and aliases, and leaves CLARIFY/REFUSE open (src/nl2sql/constrained.py). It blocks none of the 1,034 Spider dev gold queries at any prefix.

| set | decoding | correct | asked or declined | wrong | answers changed |
|---|---|---|---|---|---|
| development set (MySQL) | plain | 149 | 1 | 50 |  |
| development set (MySQL) | constrained | 144 | 1 | 55 | 9 |
| Spider dev | plain | 835 | 0 | 199 |  |
| Spider dev | constrained | 835 | 0 | 199 | 1 |

Development set: gained 0 (none), lost 5 (clinic-w-005, clinic-w-017, maker-w-005, maker-w-016, shop-w-016). Spider dev: gained 0, lost 0, change -0.0 points.

Keep rule (declared 3 Dec): **not kept**.

v1 (this file): every word after SQL: constrained, CREATE and ALTER included. All 9 changed development answers were schema statements naming something new (an index, a column), forced into quotes or mangled; 5 became wrong. v2 leaves CREATE and ALTER unconstrained (results/constrained_9.4.md). Records: runs/own/constrained-v1, runs/spider_dev/kaggle-7b-r3/constrained-v1.
