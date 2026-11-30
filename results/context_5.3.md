# Phase 5 slice 5.3: value retrieval on Spider dev

kaggle-7b-r3 at step 436, greedy decoding, execution accuracy through this project's executor on the 1,034 Spider dev questions. `full` is prompt-v2 as trained (phase 4 record); `full-matches` adds stored values equal to words of the question to their column's `[values: ...]` list (src/nl2sql/data/value_match.py). 232 of 1,034 prompts change; 2 columns were read only up to the cap of 5,000 values and 0 not read (both the same on every run).

The model never saw value matches in training (PLAN §6), and a single value on a column with many distinct values is an untrained use of the trained syntax, so a result that is not kept means "not kept with this model", not "value retrieval does not help".

| questions | correct | gained | lost | p | wrong rows |
|---|---|---|---|---|---|
| all 1,034 | 835 -> 843 | 17 | 9 | 0.169 | 168 -> 163 |
| prompt changed | 164 -> 172 | 17 | 9 | 0.169 | 58 -> 53 |
| prompt unchanged | 671 -> 671 | 0 | 0 | 1.000 | 110 -> 110 |

An unchanged prompt must give the same outcome in both runs (greedy decoding); any difference withholds the verdict (a strict rule, chosen on purpose). Unchanged prompts whose outcome differs: 0.

Keep rule (approved 30 Nov): kept only if more questions are gained than lost and wrong-row reads do not rise. **Kept: yes.**
