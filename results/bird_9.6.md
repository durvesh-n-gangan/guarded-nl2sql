# Slice 9.6: BIRD Mini-Dev

The untuned 7B base (base-7b) and the round-3 fine-tuned 7B (kaggle-7b-r3, step 436), greedy, prompt-v2 with BIRD's evidence in the Hints slot, on the 2026 release of BIRD Mini-Dev (Hugging Face birdsql/bird_mini_dev, "Mini-Dev 1024", revision colleague_review_fixes_20261025; 500 SQLite questions on 11 databases). Every query, gold and model, ran through this project's executor (gate, read-only connection, authorizer, 5 s, 1,000 rows, 8 MB). This is not BIRD's official evaluator, so the numbers are close to, not identical with, published BIRD scores.

Records: runs/bird_minidev/base-7b/step-0.json and runs/bird_minidev/kaggle-7b-r3/step-436.json (summary and inputs: question and database hashes, prompt version, generation settings, adapter sha256, code files; code commit 42c58c4, clean). Answers in the .jsonl beside each. Run by scripts/score_bird.sh (log runs/bird-20261204T1905.log), 2,576 s and 3,216 s.

## Gold queries set aside (4 of 500)

| question | reason |
|---|---|
| bird-minidev-40 | time limit of 5 s exceeded |
| bird-minidev-52 | function chr is not allowed |
| bird-minidev-245 | function floor is not allowed |
| bird-minidev-383 | function chr is not allowed |

The other 496 are scored. The 2026 labels for those 496: challenging 458, moderate 31, simple 7.

## Results (496 questions)

| model | correct (BIRD rule) | EX % | own rule % | wrong | did not run | wrong action | outside contract | lenient EX % |
|---|---|---|---|---|---|---|---|---|
| base-7b | 34 | 6.9 | 6.2 | 317 | 141 | 0 | 4 | 6.9 |
| kaggle-7b-r3 | 28 | 5.6 | 5.0 | 362 | 97 | 9 | 0 | 5.6 |

BIRD rule: the answer's rows as a set equal the gold rows as a set. Own rule: evaluation.scoring.compare_read, as for Spider (order kept when the gold query orders, duplicates counted). Four answers per model hit the token limit.

By difficulty (BIRD rule): base 25/458 challenging, 5/31 moderate, 4/7 simple; fine-tuned 21/458, 5/31, 2/7.

By database (BIRD rule, base / fine-tuned, of n): california_schools 2 / 0 of 48, card_games 6 / 6 of 68, codebase_community 4 / 1 of 31, debit_card_specializing 0 / 0 of 14, european_football_2 4 / 1 of 31, financial 0 / 3 of 46, formula_1 4 / 4 of 54, student_club 5 / 5 of 37, superhero 2 / 2 of 50, thrombosis_prediction 2 / 2 of 85, toxicology 5 / 4 of 32.

## Paired comparison

19 questions only the base answers correctly, 13 only the fine-tuned model; exact McNemar p = 0.377. The difference is not significant.

## Why queries did not run

Each failed query re-run through the executor (4 Dec) to read its error:

| reason | base-7b | kaggle-7b-r3 |
|---|---|---|
| no such column | 111 | 77 |
| misuse of an aggregate function | 14 | 3 |
| executor limit: time limit | 5 | 0 |
| executor limit: function not allowed (floor) | 1 | 0 |
| function not in SQLite (year, extract) | 0 | 3 |
| other (parse or syntax errors, unknown tables, clause order) | 10 | 14 |
| total | 141 | 97 |

Only the base's six failures (5 time-outs, 1 floor) come from the executor's limits. Many "no such column" errors are BIRD column names with spaces or brackets left unquoted (for example `T2.District Type`, `enrollment (ages 5-17)` in california_schools). None of the 6,225 SQL targets in data/final_v3/train.jsonl quotes a name containing a space (checked for backticks, brackets and double quotes).

## Checks

- Smoke run (kaggle-7b-r3, first 20 questions, all california_schools): 0/20; all 60 gold queries of a dry run scored correct against themselves, so the zero is the model's.
- Database hashes taken before the gold queries and verified after scoring (dbs_verified true in both records). card_games.sqlite was in WAL mode in the zip and was set to journal_mode=DELETE before scoring (security review); score_bird.py refuses WAL databases.
- Context: BIRD's own README reports fixed-prompt baselines on this release with its own prompt and evaluator (for example Qwen3.6-35B-A3B 21.2% on SQLite); not directly comparable.
