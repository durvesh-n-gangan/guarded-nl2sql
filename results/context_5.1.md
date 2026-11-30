# Phase 5 slice 5.1: context ablations on Spider dev

Execution accuracy through this project's executor on the 1,034 Spider dev questions (not the official evaluator), greedy decoding, each model at its chosen step. `full` is prompt-v2 as trained (phase 4 records); `schema` is tables and columns with types only; `full-no-types` is `full` without column types. Wrong rows: the query ran and returned different rows.

| model | context | correct | wrong rows | does not run | other | code commit |
|---|---|---|---|---|---|---|
| base-7b | schema | 784 | 194 | 53 | 3 | 15196f6 |
| base-7b | full | 797 | 203 | 32 | 2 | 9bd98fa |
| kaggle-7b-r3 | schema | 802 | 184 | 43 | 5 | 15196f6 |
| kaggle-7b-r3 | full | 835 | 168 | 27 | 4 | 756d874 |
| kaggle-7b-r3 | full-no-types | 824 | 178 | 27 | 5 | 15196f6 |

## Paired comparisons

Keep rule (approved 30 Nov): kept only if more questions are gained than lost and wrong-row reads do not rise. The exact McNemar p-value is shown, not used to decide.

| change | before | after | correct | gained | lost | p | wrong rows | kept |
|---|---|---|---|---|---|---|---|---|
| fine-tuning, schema only | base-7b/schema | kaggle-7b-r3/schema | 784 -> 802 | 55 | 37 | 0.076 | 194 -> 184 | not judged |
| + keys and example values (base) | base-7b/schema | base-7b/full | 784 -> 797 | 50 | 37 | 0.198 | 194 -> 203 | not judged |
| + keys and example values | kaggle-7b-r3/schema | kaggle-7b-r3/full | 802 -> 835 | 45 | 12 | 0.000 | 184 -> 168 | yes |
| + column types | kaggle-7b-r3/full-no-types | kaggle-7b-r3/full | 824 -> 835 | 25 | 14 | 0.108 | 178 -> 168 | yes |
