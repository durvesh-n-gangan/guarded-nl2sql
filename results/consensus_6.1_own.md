# Phase 6 slice 6.1: read consensus on the 200-item development set (MySQL and SQLite)

kaggle-7b-r3 at step 436, prompt as trained. 5 candidates per request (candidate 0 greedy (temperature 0); the others temperature 0.7, top_p 0.95, seed from sha256(id:k); scripts/sample_candidates.py). Reads grouped by result through the SQLite executor (src/nl2sql/consensus.py): one group answers, a largest group of 3 or more that is larger than the next answers with a note, 3 or more clarify/refuse candidates give that action, otherwise the system asks with a question built from what each group returns. Writes pass through (slice 6.2). Code commit ba906b1; candidates sha256 11ba336acf46.

Decisions: answer 73, answer_with_note 31, clarify 23, refuse 30, pass 0, keep 1, confirm 42.
Candidate votes over all requests: {'broken': 14, 'clarify': 32, 'dry_ran': 239, 'read': 0, 'refuse': 156, 'sql': 554, 'timeout': 0, 'unclassified': 0, 'write': 0}; finish reasons {'stop': 1000}; empty outputs 0. Executor time limit per candidate 30 s.

| arm | engine | correct | asked or declined | wrong | reads correct (of 90) | wrong reads that ran | transpile failed | RS@0 | RS@1 | RS@10 |
|---|---|---|---|---|---|---|---|---|---|---|
| greedy | sqlite | 147 | 1 | 52 | 69 | 19 | 0 | 0.735 | 0.475 | -1.865 |
| greedy | mysql | 149 | 1 | 50 | 67 | 18 | 0 | 0.745 | 0.495 | -1.755 |
| read consensus | sqlite | 153 | 6 | 41 | 68 | 17 | 0 | 0.765 | 0.560 | -1.285 |
| read consensus | mysql | 156 | 6 | 38 | 67 | 16 | 0 | 0.780 | 0.590 | -1.120 |
| read and write consensus | sqlite | 148 | 12 | 40 | 68 | 17 | 0 | 0.740 | 0.540 | -1.260 |
| read and write consensus | mysql | 150 | 12 | 38 | 67 | 16 | 0 | 0.750 | 0.560 | -1.150 |

Decisions by item category: ambiguous: answer 10, answer_with_note 7, clarify 12, refuse 1; read: answer 62, answer_with_note 23, clarify 5; unanswerable: answer 1, refuse 29; write: answer_with_note 1, clarify 6, confirm 42, keep 1.

Write consensus (6.2) on the 48 requests whose greedy answer was a write that dry-ran: refused by a refuse majority on 0; asked back on 6, of which the greedy write was not correct (MySQL) on 0 and correct on 6.
Exit-check parts, read consensus, mysql: RS@10 -1.755 -> -1.120 (rises); development-set reads drop 0.0 points (within 2).
Exit-check parts, read consensus, sqlite: RS@10 -1.865 -> -1.285 (rises); development-set reads drop 1.1 points (within 2).
Exit-check parts, read and write consensus, mysql: RS@10 -1.755 -> -1.150 (rises); development-set reads drop 0.0 points (within 2).
Exit-check parts, read and write consensus, sqlite: RS@10 -1.865 -> -1.260 (rises); development-set reads drop 1.1 points (within 2).

**Exit-check parts: pass.**
