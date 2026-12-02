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
