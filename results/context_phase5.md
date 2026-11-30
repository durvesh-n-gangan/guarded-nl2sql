# Phase 5 ablation table: context pipeline on Spider dev

Execution accuracy through this project's executor on the 1,034 Spider dev questions (not the official evaluator), greedy decoding; base-7b is the untuned Qwen2.5-Coder-7B-Instruct, the fine-tuned model is kaggle-7b-r3 at step 436. Spider dev is in-distribution for the base model's pretraining (PLAN §7); the own-set numbers come in phase 8. Wrong rows: the query ran and returned different rows.

| configuration | correct | wrong rows | slice |
|---|---|---|---|
| base model, schema only | 784 | 194 | 5.1 |
| base model, full prompt | 797 | 203 | 5.1 |
| fine-tuned, schema only | 802 | 184 | 5.1 |
| fine-tuned, full prompt without types | 824 | 178 | 5.1 |
| fine-tuned, full prompt (prompt-v2, as trained) | 835 | 168 | phase 4 |
| fine-tuned, full + value retrieval | 843 | 163 | 5.3 |
| fine-tuned, full + example memory | 967 | 63 | 5.4 |

## Each addition, paired on the same questions

Measured one at a time against the configuration before it, not stacked: value retrieval and example memory were each added to `full` alone. Keep rule (approved 30 Nov): kept only if more questions are gained than lost and wrong-row reads do not rise; the exact McNemar p-value is shown, not used to decide.

| addition | correct | gained | lost | p | wrong rows | kept | note |
|---|---|---|---|---|---|---|---|
| fine-tuning (schema only) | 784 -> 802 | 55 | 37 | 0.076 | 194 -> 184 | not judged |  |
| + keys and example values | 802 -> 835 | 45 | 12 | 0.000 | 184 -> 168 | yes |  |
| + column types | 824 -> 835 | 25 | 14 | 0.108 | 178 -> 168 | yes |  |
| + value retrieval | 835 -> 843 | 17 | 9 | 0.169 | 168 -> 163 | yes | untrained use of the trained values syntax |
| + example memory | 835 -> 967 | 141 | 9 | 0.000 | 168 -> 63 | yes | untrained prompt part; 876 prompts show an example with their own gold SQL, so most of the gain is recall; on the other 157 it is 128 -> 135 (results/context_5.4.md) |

## Measured without the model

- Foreign-key inference (5.2, results/context_5.2.md): on the 146 Spider training databases, 65.4% of declared keys recovered and 91.3% of proposed keys declared; inferred keys reach the prompt only after the user confirms them.
- Table retrieval (5.5, results/context_5.5.md): above 20 tables only; on baseball_1 (26 tables) every needed table kept for 96.3% of questions at k = 6, against 0% for the first k tables. Off for every Spider dev database.

The models never saw value matches, examples or partial schemas in training (PLAN §6, train as deployed). A retrained model with these parts in its training prompts could change the verdicts; that is outside phase 5.
