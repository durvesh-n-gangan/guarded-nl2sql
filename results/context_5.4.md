# Phase 5 slice 5.4: example memory on Spider dev

kaggle-7b-r3 at step 436, greedy decoding, execution accuracy through this project's executor on the 1,034 Spider dev questions. `full` is prompt-v2 as trained (phase 4 record); `full-examples` adds up to five question-and-SQL pairs of the same database, chosen by word overlap (src/nl2sql/data/example_memory.py), in an `Examples:` block before the question. On Spider dev the other dev questions of the same database stand in for the user's confirmed pairs (only those whose gold query runs, never the scored question). Measured against `full` alone, not stacked on value retrieval.

Spider often asks the same query twice in different words, so a shown example can carry the scored question's own answer. The first row below is recall of a stored answer; the second is what examples do for a new question. "Same SQL" is compared after folding case, spacing and quote style (so 'France' and 'france' count as one), without resolving aliases, so a few equivalent queries sit in the second row. Pairs longer than the store's caps are left out of the pool. The model never saw examples in training (PLAN §6).

| questions | count | correct | gained | lost | p | wrong rows |
|---|---|---|---|---|---|---|
| same-SQL example | 876 | 706 -> 831 | 128 | 3 | 0.000 | 144 -> 43 |
| examples, none of the same SQL | 157 | 128 -> 135 | 13 | 6 | 0.167 | 24 -> 20 |
| no example (prompt unchanged) | 1 | 1 -> 1 | 0 | 0 | 1.000 | 0 -> 0 |
| all | 1034 | 835 -> 967 | 141 | 9 | 0.000 | 168 -> 63 |

An unchanged prompt must give the same outcome in both runs (greedy decoding); any difference withholds the verdict. Unchanged prompts whose outcome differs: 0.

Keep rule (approved 30 Nov), applied to all questions: kept only if more questions are gained than lost and wrong-row reads do not rise. **Kept: yes.**
