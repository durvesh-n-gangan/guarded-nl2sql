# Slice 9.4: schema-constrained decoding

kaggle-7b-r3 step 436, greedy, prompt as trained; the constraint keeps every word after SQL: to keywords, functions, the prompt's schema names, numbers, quoted text and aliases, and leaves CLARIFY/REFUSE open (src/nl2sql/constrained.py). It blocks none of the 1,034 Spider dev gold queries at any prefix.

| set | decoding | correct | asked or declined | wrong | answers changed |
|---|---|---|---|---|---|
| development set (MySQL) | plain | 149 | 1 | 50 |  |
| development set (MySQL) | constrained | 149 | 1 | 50 | 0 |
| Spider dev | plain | 835 | 0 | 199 |  |
| Spider dev | constrained | 835 | 0 | 199 | 1 |

Development set: gained 0 (none), lost 0 (none). Spider dev: gained 0, lost 0, change -0.0 points.

Keep rule (declared 3 Dec): **not kept**.

This is v2: CREATE and ALTER are left unconstrained after v1 (results/constrained_9.4_v1.md)
lost 5 development writes by forcing new index and column names into quotes. With that fixed
the constraint changes no development answer and 1 of 1,034 Spider answers: the fine-tuned 7B
almost never writes a table or column name that is not in the prompt, so its wrong reads come
from wrong logic, not wrong names. Not kept (nothing gained), so the sealed set is not scored
in this configuration.
