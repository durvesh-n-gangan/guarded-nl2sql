# Phase 6 slice 6.4: silent-failure checks on reads

kaggle-7b-r3 at step 436, the recorded greedy answers (rescored, same outcomes), prompt as trained. Checks: rows (no rows, a cut-off result, or several rows for a one-value question); filter coverage (a quoted value or number of the question missing from the SQL); fan-out (SUM or AVG over a join that repeats the summed table's rows); open choices (for a count question COUNT(*) over a join against distinct rows of the first table; LIMIT against every tie; fired only when the answers differ). A warning never blocks an answer. Development-set outcomes are optimistic (it guided round 3). Executor time limit 30 s. Code commit 30bbc09.

## Development-set reads (90, SQLite)

88 answers checked (69 right, 19 wrong); not checked: {'does not run': 2}.

| check | fires on right answers | fires on wrong answers | share of firings that are wrong | quiet | did not apply | could not run its query |
|---|---|---|---|---|---|---|
| rows | 0 | 3 | 100% | 85 | 0 | 0 |
| filter coverage | 2 | 1 | 33% | 85 | 0 | 0 |
| fan-out | 0 | 0 | - | 3 | 85 | 0 |
| open choices | 2 | 1 | 33% | 6 | 79 | 0 |

For comparison, 22% of all checked answers are wrong.

Filter-coverage regeneration: correct 69 -> 69, gained 0, lost 0, wrong rows 21 -> 21 (2 swaps returned the same outcome); kept by the keep rule: no.

## Spider dev (1,034 questions)

1003 answers checked (835 right, 168 wrong); not checked: {'does not run': 27, 'not a read': 4}.

| check | fires on right answers | fires on wrong answers | share of firings that are wrong | quiet | did not apply | could not run its query |
|---|---|---|---|---|---|---|
| rows | 44 | 37 | 46% | 922 | 0 | 0 |
| filter coverage | 6 | 1 | 14% | 996 | 0 | 0 |
| fan-out | 0 | 6 | 100% | 27 | 970 | 0 |
| open choices | 49 | 16 | 25% | 182 | 756 | 0 |

For comparison, 17% of all checked answers are wrong.

Filter-coverage regeneration: correct 835 -> 835, gained 1, lost 1, wrong rows 168 -> 168 (0 swaps returned the same outcome); kept by the keep rule: no.
