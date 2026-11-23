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
