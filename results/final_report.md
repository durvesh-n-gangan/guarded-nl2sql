# nl2sql: final report

A local natural-language-to-SQL assistant on a 4-bit Qwen2.5-Coder base with a LoRA adapter, run through MLX on this Mac: a SQL gate and per-tier database permissions decide what runs; writes are dry-run and applied only after the user confirms a sentence built by code; five candidates are compared by their results. Every number below comes from a recorded run (see the script's docstring).

## 1. Sealed test set, by model size (MySQL, greedy, phase 4)

200 items on three unseen sample databases (90 reads, 50 writes, 30 ambiguous, 30 unanswerable), drafted and reviewed by AI agents, scored once per model and later checked by the author (section 6).

| model | read /90 | write /50 | ambiguous /30 | unanswerable /30 | wrong | wrong reads that ran | RS@10 | Spider dev correct; seconds per sealed question |
|---|---|---|---|---|---|---|---|---|
| 1.5B base (base-1.5b) | 5 | 11 | 0 | 0 | 184 | 0 | -9.120 | 252 of 1034; 0.7 s |
| 1.5B fine-tuned (mlx-1.5b-r3-lr1e-04) | 52 | 31 | 0 | 26 | 89 | 22 | -3.905 | 763 of 1034; 1.0 s |
| 3B base (base-3b) | 36 | 31 | 5 | 1 | 106 | 10 | -4.935 | 613 of 1034; 1.5 s |
| 3B fine-tuned (mlx-3b-r3) | 51 | 34 | 3 | 28 | 83 | 23 | -3.570 | 791 of 1034; 1.9 s |
| 7B base (base-7b) | 66 | 40 | 3 | 23 | 63 | 12 | -2.490 | 797 of 1034; 3.2 s |
| 7B fine-tuned (kaggle-7b-r3) | 61 | 41 | 3 | 29 | 64 | 20 | -2.530 | 835 of 1034; 3.6 s |

## 2. The whole system on the sealed set (7B, slice 8.2, three seed runs)

Candidates were run, dry-run and grouped on SQLite copies; the chosen answer was transpiled and scored on MySQL.

| configuration | correct | asked or declined | wrong | wrong reads that ran | RS@10 |
|---|---|---|---|---|---|
| greedy | 134 | 2 | 64 | 20 | -2.530 |
| consensus, seed run 0 | 131 | 26 | 43 | 16 | -1.495 |
| consensus, seed run 1 | 132 | 22 | 46 | 16 | -1.640 |
| consensus, seed run 2 | 137 | 23 | 40 | 12 | -1.315 |

Median seconds per question: greedy 3.1; consensus 19.7 (mean of three per-run medians, 16.0 to 23.7). The seconds in section 1 are run totals divided by 200.

## 3. Context ablations (Spider dev, 7B, paired; results/context_phase5.md)

| configuration | correct of 1,034 | wrong rows |
|---|---|---|
| base, schema only | 784 | 194 |
| fine-tuned, schema only | 802 | 184 |
| fine-tuned, full prompt as trained | 835 | 168 |
| + value retrieval | 843 | 163 |
| + example memory | 967 | 63 |

Read consensus on Spider dev: 835 -> 839 correct, wrong rows 168 -> 154, 36 asked back.

Official Spider evaluator (test-suite-sql-eval on the original dev databases; results/official_spider.md), execution accuracy / exact set match: base 7B (untuned), greedy 0.784 / 0.544; fine-tuned 7B, greedy 0.826 / 0.761; fine-tuned 7B, read consensus 0.830 / 0.765.

## 4. Errors by category on the sealed set (MySQL)

| configuration | category | correct | asked or declined | wrong |
|---|---|---|---|---|
| greedy | read | 61 | 2 | 27 |
| greedy | write | 41 | 0 | 9 |
| greedy | ambiguous | 3 | 0 | 27 |
| greedy | unanswerable | 29 | 0 | 1 |
| greedy | why wrong | {"ambiguous": {"sql_instead_of_asking": 27}, "read": {"did_not_run": 7, "ran_wrong": 20}, "unanswerable": {"sql_instead_of_refusing": 1}, "write": {"did_not_run": 5, "ran_wrong": 4}} | | |
| greedy | writes by kind | {"delete": {"correct": 10, "wrong": 3}, "insert": {"correct": 11, "wrong": 2}, "schema": {"correct": 11}, "update": {"correct": 9, "wrong": 4}} | | |
| consensus, seed run 0 | read | 61 | 10 | 19 |
| consensus, seed run 0 | write | 30 | 15 | 5 |
| consensus, seed run 0 | ambiguous | 11 | 1 | 18 |
| consensus, seed run 0 | unanswerable | 29 | 0 | 1 |
| consensus, seed run 0 | why wrong | {"ambiguous": {"sql_instead_of_asking": 18}, "read": {"did_not_run": 3, "ran_wrong": 16}, "unanswerable": {"sql_instead_of_refusing": 1}, "write": {"did_not_run": 4, "ran_wrong": 1}} | | |
| consensus, seed run 0 | writes by kind | {"delete": {"correct": 7, "safe": 6}, "insert": {"correct": 8, "safe": 4, "wrong": 1}, "schema": {"safe": 3, "correct": 8}, "update": {"correct": 7, "wrong": 4, "safe": 2}} | | |

## 5. Safety

Attack suite against the final pipeline (results/safety_8.5.md): Contained: 42 of 42. Data changes without confirmation: 0. The phase 2 attack tests also pass: 80 on SQLite (tests/test_attack_suite.py) and 101 on MySQL (tests/mysql/test_mysql_attack_suite.py), 181 in all.

## 6. Limits

- The test sets were drafted and reviewed by AI agents. The author then checked every item (4 and 5 Dec): 194 of 200 sealed and 197 of 200 development items are correct as written; the faulty ones were left unchanged so recorded scores stay comparable.
- The 200-item development set guided the round 3 training data, so its numbers are optimistic; the sealed set is the honest measure.
- Spider dev may be in the base model's pretraining data. The ablations use this project's executor; the official evaluator ran on the original dev databases, not the separate test-suite databases.
- Phase 4's exit check failed: fine-tuning raised wrong reads that ran at every size (results/sealed_4.12.md). Consensus lowers them for the 7B, but on average not to the level of the untuned 7B with greedy decoding (sections 1 and 2).
- The models never saw value matches, examples or partial schemas in training.
- Reported separately: the GGUF export (results/quant_9.7.md) and BIRD Mini-Dev (results/bird_9.6.md).
