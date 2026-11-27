# Clarify v3: questions whose two readings both run and differ (slice 4.9)

PLAN.md §5, second-round mix change, step 3. Code: src/nl2sql/data/clarify_readings.py, stages
`clarify_readings_smoke`, `clarify_readings_pilot` and `clarify_readings` in
scripts/build_dataset.py. Teacher: the local qwen2.5-coder:14b (decision 6).

## Why

On the development set, mlx-3b-r3 answered 22 of the 30 ambiguous items with SQL (5 clarify, 3
refuse). The 317 clarify examples in training (clarify v2) are almost all vague by a cue phrase
("in that region", "a certain major") and were kept only when the teacher itself answered
CLARIFY. The development set's ambiguity is natural: an unstated measure ("best customer"), a
missing cut-off ("cheap"), or which rows count. Duplicate names ("which Sam Lee?") are out of
scope: the run-time prompt shows the schema and a few example values, not the rows.

Leakage note: the session read all 30 ambiguous development items before designing this
slice, and the three kinds (measure, threshold, scope) follow their types. The teacher prompt's
worked examples use a made-up library database and none of their wording. Development-set
ambiguous scores after retraining are therefore optimistic by construction; the sealed set
(4.11) decides.

## Fixed before the run (27 Nov)

**Exit check for the data (all must pass):**

1. At least 150 kept groups, at least 40 per kind.
2. Agent review of 30 groups (10 per kind, `random.Random(49)` over kept groups), read-only
   through the executor tool, with this rubric for each group:
   - *genuinely ambiguous*: a careful analyst would have to ask, and both readings are things
     the person could mean. Fail: one reading is far more likely, or a reading adds a filter the
     question does not hint at, or the difference is only duplicates against distinct rows.
   - *natural*: a person could type the vague question. Fail: it names columns as written in
     the schema, uses a cue ("a certain", "that ..."), or reads as a template.
   - *clarify names the choice*: the clarifying question names both readings in plain words.
     Fail: a generic "Can you be more specific?" or only one choice named.
   - *both readings correct*: each reading's SQL answers its own specific question (these are
     the two contrast reads that go into training).
   Pass bars: ambiguous ≥ 27/30 and ≥ 8/10 per kind; natural ≥ 24/30 and ≥ 7/10 per kind;
   names the choice ≥ 27/30; readings correct ≥ 27/30.
3. Diversity: the 10 most common first three words of the vague questions cover under 20% of
   groups; no database holds more than 3% of groups; report databases covered and the
   teacher's own answer to the vague question (`check_kind`).

**Pilot first (mle-reviewer H1):** the first 20 databases of the shuffled list run, and the
review above is applied to the pilot's groups (all of them if under 30). If ambiguous or
natural falls below its bar, the full run does not start.

**Gate for slice 4.10 (over-clarification), fixed now:** after retraining with these examples,
against mlx-3b-r3 at each run's chosen checkpoint:

- clarify or refuse answers on the 90 answerable development reads rise by at most 2, and on
  the 50 development writes by at most 1;
- held-out read and write questions answered with clarify or refuse rise by at most 1;
- development ambiguous correct (clarify) rises by at least 4 (from 5/30, MySQL);
- held-out clarify stays at least 9/10.

## Filters

A group is kept only if:

- the vague question passes the 4.8 lint, the cue lint and the SQL-word check, is at most 25
  words, and is not a near copy of a reading;
- the clarifying question ends with "?", is short, has no SQL, and names a word that sets each
  reading apart;
- both readings pass the gate as reads, run through `run_read`, return rows, are not
  `SELECT *`, have no wrong habit, state their values in their question, differ in result, and
  do not differ only by DISTINCT;
- a plain judge (the teacher at temperature 0, not the run-time prompt) says a careful analyst
  would ASK;
- each specific question round-trips to its own reading and not the other.

The teacher's answer to the vague question under the run-time prompt is recorded, not used.

## Reviews of the code (before the run)

- security-reviewer: APPROVE WITH WARNINGS, no CRITICAL/HIGH. Fixed: group ids carry a hash of
  the question (a resumed unit could overwrite a kept group), a missing dropped file, the
  database path computed before the seen set changes, atomic rewrites, prompt version and
  sample-row settings in the digest. Not taken: no time limit on numeric_facts (Spider
  databases are small).
- mle-reviewer: APPROVE WITH WARNINGS. Fixed before the run: H1 (scope readings with an
  arbitrary filter: plain ASK/ANSWER judge, pilot reviewed first), H2 (databases in a seeded
  shuffle, not smallest first; coverage reported), M1 (clarify names each reading), M4 (per-kind
  floors, fixed rubric, diversity), M5 (4.10 gate above), L2 (cap restored on resume; code
  hashes in the digest), L3 (no id or foreign-key columns in the numeric facts). Recorded, not
  changed: M2 (threshold readings are nested sets), M3 (the round trip favours simpler SQL; drop
  reasons per kind are reported), L4 (no stage test).

## Smoke runs (3 databases)

1. Without numeric facts: 3 groups kept of 27 proposals; most threshold readings returned no
   rows (cut-offs outside the data).
2. With numeric facts: 5 groups of 9 units in 416 s; 2 of the 3 scope groups were
   duplicates-against-distinct, which led to the DISTINCT rule and the prompt rule against
   unhinted filters. The teacher's own run-time answer was SQL on 3 of 5 kept groups.

## Pilot (20 shuffled databases, 27 Nov 11:33-12:18, commit c242f7a): FAILED

Kept 14 groups (threshold 12, measure 2, scope 0) from 60 units and 177 proposals; 10 of the 20
databases gave at least one. At this yield the full run projects to about 90 groups, below
150 and far below 40 per kind for measure and scope.

Drops by kind (proposals): scope: judge said ANSWER 16, clarify does not name the choice 14,
readings gave the same result 10, a reading failed 15. Almost every scope proposal was "all
rows" against a filter the question never hints at ("excluding those under 30", "only female
artists"); the judge rejected them as intended. Spider schemas rarely have a status or type
column that makes "which rows count" a real question. measure: clarify does not name the
choice 13, same result 11, a reading failed 14, judge 7. threshold: a reading failed 21 (mostly
empty), judge 14, same result 6.

The teacher's run-time answer on kept vague questions: CLARIFY 8, SQL 6.

Agent review of all 14 (sonnet, read-only through the executor), passes:

| criterion | overall | threshold (12) | measure (2) | bar |
|---|---|---|---|---|
| genuinely ambiguous | 9/14 | 8/12 | 1/2 | 27/30, 8/10 per kind |
| natural | 11/14 | 9/12 | 2/2 | 24/30, 7/10 per kind |
| clarify names the choice | 14/14 | 12/12 | 2/2 | 27/30 |
| readings correct | 13/14 | 12/12 | 1/2 | 27/30 |

Failures: cut-offs too close or odd (157 vs 160 where the data holds 160, 160, 161; "less than
2" vs "less than 1"; snatch 135 vs 140), a column forced onto a meaning ("recent series" on an
episode rank, one reading matching every row), column names in the question ("high launch
year", "share in percent"), and a measure group with neither reading natural and a tie under
LIMIT 1. Clean groups: 7 of 14 pass all four.

Per the plan fixed before the run, the full run does not start. Nothing goes to training.

## Rework (user, 27 Nov: "Rework, re-pilot"), clarify-v3.1, fixed before the re-pilot

- Scope dropped (Spider schemas give no real "which rows count" ambiguity). Kinds: measure and
  threshold.
- Threshold: the teacher sees each numeric column's quartiles and is told to take cut-offs near
  the lower and upper quartile, never 0 or 1. Kept only if no cut-off is 0 or 1, two cut-offs on
  one column are at least 25% of its range apart, each reading returns at least 2 rows, and a
  single-table reading does not match every row.
- Measure: a top-1 reading whose first ORDER BY key is tied between the first two rows is
  dropped (checked through `run_read`; fails closed).
- A vague question that contains a two-word-or-longer table or column name as a phrase ("share
  in percent") is dropped.
- 4 proposals per call (was 3).
- Count bar lowered with the user's agreement to what 132 databases can give: at least 100
  groups and at least 30 per kind. Quality bars unchanged (ambiguous ≥ 90% and ≥ 8/10 per kind;
  natural ≥ 80% and ≥ 7/10 per kind; names the choice ≥ 90%; readings correct ≥ 90%).
- Re-pilot on the same 20 shuffled databases, every kept group reviewed (all, if under 30) with
  the same rubric; the full run starts only if the quality bars hold and the projected count
  reaches 100.

Reviews of the rework (e344d81), applied before the re-pilot:

- security-reviewer: APPROVE WITH WARNINGS, no CRITICAL/HIGH. Fixed: column statistics cached
  per database file; tie probe resolves ORDER BY ordinals (a false tie on `ORDER BY 2`) and
  drops DISTINCT; GROUP BY found by parsing, not a substring; a column name shared by two
  tables is not used for the gap.
- mle-reviewer: APPROVE WITH WARNINGS with changes. Fixed: (H) the gap is now the share of the
  column's values between the two cut-offs (at least 15%), not a share of its range, which
  dropped quartile pairs on skewed columns; cut-offs are paired by column, not by sort order;
  aggregate, negative and BETWEEN cut-offs are read (an aggregate pair must differ by at least
  2 and half the smaller), and readings that differ in a number the check cannot classify are
  dropped. (M) `names_both` compares rough stems and ignores superlatives; measure gets two
  proposal calls per database; the tie check compares all ORDER BY keys and drops OFFSET;
  threshold readings must differ by at least 2 rows (or 10%); an aggregate-only reading may
  be one row; drop reasons for reading a and b are counted together. (L) column phrases allow
  plurals and split acronyms. Not changed: the 100,000-value cap and the 40-line fact cap
  (Spider databases are small); multi-table "matches every row" is not checked.
- Count bar for measure kept at 30 (the user's agreed bar); if the re-pilot projects below it
  with quality bars met, that goes to the user.

## Re-pilot (clarify-v3.1, same 20 databases, 27 Nov 12:25-13:21, commit ea6df91): FAILED

Kept 4 groups (threshold 3, measure 1) from 3 of the 20 databases, 60 units and about 240
proposals; projects to about 26 groups over 132 databases, against the bar of 100. Not reviewed:
the count alone fails, and 4 groups cannot support the quality bars.

Drops (proposals): clarify does not name the choice 44, readings give the same result 36,
column name in the question 25, judge said ANSWER 21, a reading empty 20, a threshold reading
with too few rows 18, a top-1 tie 14, values not stated 12, near copy of a reading 15, other 33.

Reading: the rules added after pilot 1 remove the bad groups pilot 1's review found, but the
local 14B teacher rarely proposes a group that passes all of them on Spider's small databases.
Each rule removes a real defect, so loosening them brings the defects back. Nothing goes to
training.
