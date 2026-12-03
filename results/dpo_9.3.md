# Slice 9.3: DPO on near-miss pairs

kaggle-7b-r3-dpo (the round-3 adapter after one DPO epoch on 2,348 pairs) against kaggle-7b-r3, greedy, prompt as trained.

| adapter | dev correct | dev asked or declined | dev wrong | wrong reads that ran | ambiguous+unanswerable correct | Spider dev correct |
|---|---|---|---|---|---|---|
| kaggle-7b-r3 | 149 | 1 | 50 | 18 | 34 | 835 |
| kaggle-7b-r3-dpo | 145 | 4 | 51 | 21 | 38 | 831 |

Development set: gained 6, lost 10.

Keep rule (declared 3 Dec): wrong reads that ran fall: no; correct drops by at most 4: yes; ambiguous+unanswerable correct do not drop: yes; Spider dev drops by at most 20: yes -> **not kept**.
