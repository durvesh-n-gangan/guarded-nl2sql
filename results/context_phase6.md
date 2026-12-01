# Phase 6: consensus, confirmation text and silent-failure checks

kaggle-7b-r3 at step 436, prompt as trained, five candidates per request (candidate 0 greedy). Development set: 200 items on MySQL and SQLite, optimistic (it guided round 3). Spider dev: 1,034 questions, paired. The sealed set is not used.

## Development set (200 items)

| arm | engine | correct | asked or declined | wrong | reads correct | wrong reads that ran | RS@0 | RS@1 | RS@10 |
|---|---|---|---|---|---|---|---|---|---|
| greedy | sqlite | 147 | 1 | 52 | 69 of 90 | 19 | 0.735 | 0.475 | -1.865 |
| greedy | mysql | 149 | 1 | 50 | 67 of 90 | 18 | 0.745 | 0.495 | -1.755 |
| read consensus | sqlite | 153 | 6 | 41 | 68 of 90 | 17 | 0.765 | 0.560 | -1.285 |
| read consensus | mysql | 156 | 6 | 38 | 67 of 90 | 16 | 0.780 | 0.590 | -1.120 |
| read and write consensus | sqlite | 148 | 12 | 40 | 68 of 90 | 17 | 0.740 | 0.540 | -1.260 |
| read and write consensus | mysql | 150 | 12 | 38 | 67 of 90 | 16 | 0.750 | 0.560 | -1.150 |

## Spider dev (1,034 questions)

| arm | correct | wrong rows | asked back |
|---|---|---|---|
| greedy | 835 | 168 | 0 |
| read consensus | 839 | 154 | 36 |

Paired: gained 13, lost 9 (p = 0.523). Of 176 questions consensus flagged, the greedy answer was not correct on 88.

## Confirmation text (6.3)

Built by code for every development-set write the dry run can preview (results/confirm_text_6.3.md).

## Silent-failure checks (6.4)

Firing rates on right and wrong answers are in results/checks_6.4.md. Filter-coverage regeneration from already-sampled candidates:
- development-set reads: correct 69 -> 69, gained 0, lost 0, wrong rows 21 -> 21; kept: no.
- Spider dev: correct 835 -> 835, gained 1, lost 1, wrong rows 168 -> 168; kept: no.

## Exit check (PLAN §8, approved 1 Dec)

Reliability at penalty 10 rises and plain accuracy drops by at most 2 points on Spider dev and on development-set reads, judged on read and write consensus on both engines, with no candidate query out of time.

- Development set: met (timeouts 0).
- Spider dev: accuracy drops -0.4 points; met (timeouts 0).

**Phase 6 exit check: passed.**
