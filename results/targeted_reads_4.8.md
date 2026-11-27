# Targeted reads: mlx-3b-r2 vs mlx-3b-r3 (slice 4.8)

Development-set reads whose gold needs a LEFT JOIN count, an anti-join or a ratio.
Inputs (sha256): eval/items/own_v1.jsonl 4a9054edbf365395; runs/own/mlx-3b-r2/step-431.jsonl 1f9436e7d33db4ad; runs/own/mlx-3b-r3/step-436.jsonl cd7418f96697c11f.
Development-set numbers are optimistic (PLAN.md §5); the sealed set decides.

| pattern | engine | items | mlx-3b-r2 | mlx-3b-r3 | gained | lost | sign test p |
|---|---|---|---|---|---|---|---|
| left_join_count | mysql | 5 | 0 | 3 | 3 | 0 | 0.250 |
| left_join_count | sqlite | 5 | 0 | 3 | 3 | 0 | 0.250 |
| anti_join | mysql | 8 | 4 | 4 | 0 | 0 | 1.000 |
| anti_join | sqlite | 8 | 4 | 4 | 0 | 0 | 1.000 |
| ratio | mysql | 3 | 1 | 1 | 0 | 0 | 1.000 |
| ratio | sqlite | 3 | 1 | 1 | 0 | 0 | 1.000 |
| any of the three | mysql | 16 | 5 | 8 | 3 | 0 | 0.250 |
| any of the three | sqlite | 16 | 5 | 8 | 3 | 0 | 0.250 |

Changed items (MySQL, any of the three):
- gained: clinic-r-023 (left_join_count)
- gained: maker-r-017 (left_join_count)
- gained: shop-r-017 (left_join_count)
