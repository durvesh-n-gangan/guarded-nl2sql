# Phase 5 slice 5.2: foreign-key inference on Spider

Each Spider database's declared foreign keys are removed and inferred again: a candidate needs compatible types, a name that points to the target table and 95%+ of its distinct values present in a single-column primary key. Inferred keys are candidates for the user to confirm, never used without that confirmation (PLAN §4.1). No model run: the prompt is unchanged when a database declares its keys, so the keep rule has nothing to judge here.

Code commit 6bdd723; details in runs/fk_5.2/ (gitignored).

## Declared keys, each counted once

| set | databases | without declared keys | declared keys | recovered | table or column missing | target not a single-column primary key | types differ | name rule misses | values under 95% | column holds no values | out of time or not tried |
|---|---|---|---|---|---|---|---|---|---|---|---|
| training databases (not inspected; the fair measure) | 146 | 2 | 735 | 481 | 3 | 72 | 32 | 109 | 12 | 26 | 0 |
| dev databases (the name rule was written against these) | 20 | 0 | 63 | 47 | 0 | 2 | 5 | 7 | 2 | 0 | 0 |

## Inferred keys

"Not declared" means Spider does not declare it; Spider's declarations are incomplete, so some of these may be real keys.

| set | rule | inferred | declared (recovered) | not declared | recall | share declared |
|---|---|---|---|---|---|---|
| train | types + names + overlap | 527 | 481 | 46 | 65.4% | 91.3% |
| train | types + overlap only | 3000 | 562 | 2438 | 76.5% | 18.7% |
| dev | types + names + overlap | 48 | 47 | 1 | 74.6% | 97.9% |
| dev | types + overlap only | 307 | 54 | 253 | 85.7% | 17.6% |

Pairs out of time or not tried (budget or pair cap) without the name rule: train 0, dev 0.
