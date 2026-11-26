# Slice 4.8 pilot: statement-first reads (23 Nov)

Run: `STAGES=own_reads scripts/generate_own_writes.sh runs/own-reads-20261123T172703.log`,
17:27-22:15 (finished under the 5 h cap, no memory-guard stop). Code f3b95c7, clean tree.
Counts from data/work/own_reads_stats.json and own_reads_raw[_dropped].jsonl (gitignored).
132 training-side databases offered, 80 gave at least one kept example; 183 kept, 2278 dropped.

| pattern | kept | target 50 | round-trip pass | round trip gave the naive result | top drop reasons |
|---|---|---|---|---|---|
| anti_join | 51 | yes | 40% | 1 | round trip differs 77, select star 75, naive same 37 |
| left_join_count | 45 | no | 57% | 6 | not the pattern 509, naive same 45 |
| ratio | 38 | no | 21% | 8 | naive same 198, round trip differs 135, values not in question 120 |
| ties | 27 | no | 45% | 31 | select star 273, naive same 213 |
| null_filter | 12 | no | 75% | 0 | naive same 32 |
| date_range | 10 | no | 29% | 22 | select star 70, round trip gave naive 22 |

Round-trip pass = kept / (kept + round trip differs + round trip gave the naive result).

## Pass criteria (recorded in BUILD_STATE before the run)

- At least 30 kept for at least 4 of the 6 patterns: **FAIL** (3 of 6: anti_join, left_join_count, ratio; ties 27).
- Independent agent review, 5 per pattern (sample seed 0, results shown via run_read; the
  reviewer ran no SQL): correct **27/30 (90%)**, no pattern below 4/5: **PASS**.
  Per pattern correct: left_join_count 4, null_filter 5, ratio 5, ties 4, anti_join 4, date_range 5.
  Other judgments: canonical 29/30; realistic naive 19/30 (all null_filter and date_range
  naive variants judged unrealistic, plus one anti-join); natural 23/30.

Overall: **the pilot fails** (quantity), and the review flags the naive variants of two patterns.

## Review findings (agent's words condensed)

- Wrong golds: a left-join count grouped by a non-key (Issue_Date) instead of the parent key;
  a ties question on MAX over a text column ("highest alphabetical order", ambiguous); an
  anti-join whose subquery condition fixes the join key itself (tautology, teaches nothing).
- null_filter naive = drop the WHERE: not a real slip (real ones: `= NULL`, `!= 'x'` losing
  NULL rows, `= ''`). date_range naive `<= last day` on a single day: real slips are
  `= 'YYYY-MM-DD'` and `BETWEEN` with an end date; all 5 sampled were single-day ranges.
- Ratio naive (integer division) is a SQLite mistake; on MySQL, the target engine, `/` is
  already decimal.
- Cue phrases ("including those with no X", "all ... with the highest", "non-null", "on or
  after ... and before") and raw column identifiers in questions.
- Every anti-join gold uses the alias `anti_t`, a generator artefact in training targets.

## Bug found and fixed after the run

The NOT EXISTS canonicaliser and the anti-join naive builder retagged columns inside a nested
`IN (SELECT ...)` to `anti_t` (or the outer table). In the pilot this made about 40 golds fail
to run (dropped); where the name also exists in the anti table it could change the meaning.
Fixed: only columns directly in the anti subquery are retagged (test
`test_not_exists_leaves_a_nested_subquery_alone`).

# Pilot 2 (after the fixes in 7a06c47), 23-26 Nov

Run: `STAGES=own_reads scripts/generate_own_writes.sh runs/own-reads-<stamp>.log`, code 63e2a78,
clean tree. Started 23 Nov, paused by the user at 42/792 units, resumed 26 Nov 15:29 and
finished 19:26 (under the 5 h cap, no memory-guard stop). 675 units run (patterns that reached
50 skip their remaining units). Counts from data/work/own_reads_stats.json and
own_reads_raw[_dropped].jsonl (gitignored), output sha256 a01b6991…; 80 of 132 databases gave
at least one kept example; 176 kept, 2050 dropped.

| pattern | kept | target 50 | round-trip pass | round trip gave the naive result | top drop reasons |
|---|---|---|---|---|---|
| anti_join | 52 | yes | 66% | 1 | select star 41, naive same 37, round trip differs 26 |
| left_join_count | 51 | yes | 82% | 4 | not the pattern 425, naive same 21, round trip differs 7 |
| ratio | 35 | no | 19% | 10 | naive same 198, round trip differs 136, values not in question 120 |
| ties | 18 | no | 36% | 20 | naive same 237, select star 148, not the pattern 90, ties over text 68 |
| null_filter | 16 | no | 46% | 6 | select star 15, round trip differs 13, naive same 9 |
| date_range | 4 | no | 67% | 2 | select star 100, naive same 16, empty result 8 |

## Pass criteria (recorded in BUILD_STATE before the run)

- At least 30 kept for at least 4 of the 6 patterns: **FAIL** (3 of 6: anti_join,
  left_join_count, ratio). ties fell from 27 to 18 (the new text-column and same-rows filters),
  date_range from 10 to 4 (the teacher writes `SELECT *` for most date questions).
- Independent agent review, stratified by pattern, sample seed 1, 29 examples (date_range had
  only 4 kept). Results came from run_read and the reviewer ran no SQL. Thresholds were set for 30;
  29 is the denominator here:
  - Correct **25/29**, needed at least 27: **FAIL**.
  - Correct per pattern: left_join_count 4, null_filter 4, ratio 3 (below 4/5: **FAIL**), ties 5,
    anti_join 5, date_range 4/4.
  - Realistic naive **24/29**; null_filter has 1/5, below 4/5: **FAIL**. Every other pattern is
    at least 4/5.
  - Natural **20/29**, needed at least 24: **FAIL**.
  - Canonical 27/29.

Overall: **pilot 2 fails** on quantity, correctness, the null_filter naive variant and
naturalness. Nothing has been added to training.

## Pilot 2 review findings (the agent's words, condensed; not re-verified)

- Wrong golds:
  - ratio: a text year range CAST to REAL and divided by height, so the "ratio" has no meaning.
  - ratio: counts log rows where the question asks about problems (DISTINCT problem_id is needed).
  - left_join_count on twitter_1 `follows`: the direction is probably reversed against Spider's
    own golds.
  - null_filter: a NULL foreign-key id answers "no airline" even though the airline code column
    is filled.
- null_filter naive variants:
  - `= ''` on integer id columns is not a realistic slip.
  - The OR form drops a clause that the question states outright.
  - One gold's filter matches the whole table.
- Unnatural questions: null_filter questions list column names or quote exact timestamps; there
  is a "between D and D" date template, a count that can only be 0 or 1, "lowest major number",
  and an attribute value given without the attribute's name.
- Artefacts:
  - Naive variants are rendered as `NOT x = 'v'` and `NOT x IS NULL`.
  - A `film_2` self NOT EXISTS where the idiom is a scalar `<>`.
  - A needless subquery in one ratio gold.
- Every left_join question ends with an "including those with none" cue.
