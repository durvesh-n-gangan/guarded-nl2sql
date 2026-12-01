# Phase 6 slice 6.1: read consensus on Spider dev (1,034 questions)

kaggle-7b-r3 at step 436, prompt as trained. 5 candidates per request (candidate 0 greedy (temperature 0); the others temperature 0.7, top_p 0.95, seed from sha256(id:k); scripts/sample_candidates.py). Reads grouped by result through the SQLite executor (src/nl2sql/consensus.py): one group answers, a largest group of 3 or more that is larger than the next answers with a note, 3 or more clarify/refuse candidates give that action, otherwise the system asks with a question built from what each group returns. Writes pass through (slice 6.2). Code commit 4f4c13f; candidates sha256 2b06bc1ef540.

Decisions: answer 850, answer_with_note 143, clarify 33, refuse 3, pass 0, keep 5, confirm 0.
Candidate votes over all requests: {'broken': 163, 'clarify': 5, 'refuse': 17, 'sql': 4984, 'timeout': 0, 'unclassified': 1, 'write': 0}; finish reasons {'length': 2, 'stop': 5168}; empty outputs 0. Executor time limit per candidate 30 s.

| arm | correct | wrong rows | asked back |
|---|---|---|---|
| greedy | 835 | 168 | 0 |
| consensus | 839 | 154 | 36 |

Paired: gained 13, lost 9 (exact McNemar p = 0.523). Of the 176 questions consensus flagged (asked back or answered with a note), the greedy answer was not correct on 88.

Exit-check part: Spider dev accuracy drops -0.4 points (within 2).

**Exit-check parts: pass.**
