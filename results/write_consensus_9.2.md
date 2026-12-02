# Slice 9.2: write-consensus refinements

Schema statements that differ only in an index name or IF [NOT] EXISTS share a group; a sampled candidate that changes nothing forms no group. kaggle-7b-r3 step 436, recorded development-set candidates, read consensus then write consensus. The old arm reproduces the recorded phase 6 numbers. Code commit 82eaaaa.

## Development set (200 items; optimistic, it guided round 3)

| arm | engine | correct | asked or declined | wrong | wrong reads that ran | RS@1 | RS@10 |
|---|---|---|---|---|---|---|---|
| old | sqlite | 148 | 12 | 40 | 17 | 0.540 | -1.260 |
| old | mysql | 150 | 12 | 38 | 16 | 0.560 | -1.150 |
| new | sqlite | 153 | 7 | 40 | 17 | 0.565 | -1.235 |
| new | mysql | 155 | 7 | 38 | 16 | 0.585 | -1.125 |

Decisions: old {'answer': 73, 'answer_with_note': 31, 'confirm': 42, 'clarify': 23, 'refuse': 30, 'keep': 1}; new {'answer': 73, 'answer_with_note': 31, 'confirm': 47, 'clarify': 18, 'refuse': 30, 'keep': 1}.

Keep rule on MySQL: gained 5 (clinic-w-005, clinic-w-016, maker-w-003, maker-w-016, shop-w-016), lost 0 (none), wrong 38 -> 38: **kept**.

## Sealed set (scored once, three seed runs, MySQL)

| configuration | correct | asked or declined | wrong | RS@10 |
|---|---|---|---|---|
| system, slice 8.2 | 133.3 (131 to 137) | 23.7 (22 to 26) | 43.0 (40 to 46) | -1.483 (-1.640 to -1.315) |
| system with 9.2 refinements | 134.7 (133 to 137) | 22.3 (21 to 23) | 43.0 (40 to 46) | -1.477 (-1.635 to -1.315) |

Code commit 70685d4.

Both measurements decide with SQLite dry runs (as slices 6.2 and 8.2 did; MySQL only scores), so
the MySQL backend's part of the change (pipeline.MysqlBackend.effect, which never calls a schema
preview a no-op) is covered by tests/mysql, not by these numbers. Reviews: code-reviewer
APPROVE and security-reviewer no CRITICAL/HIGH; fixed before measuring: many no-ops still ask
(a no-op group forms when no-ops are at least as many as the largest group), a greedy no-op
groups as before, MySQL schema previews are never called no-ops, the sealed run needs a clean
dev record on the same code and is marked as started before scoring.
