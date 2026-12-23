# Proposed PLAN.md change: an open text-to-SQL model as a second teacher (28 Nov)

Status: PROPOSED, not applied. PLAN.md changes only with the user's agreement.
Asked for by the user, 28 Nov: "write up the PLAN change for the teacher".

## Why

- The local qwen2.5-coder:14b is a general code model. It is the only teacher today
  (PLAN §5 "Teacher for own generation"; §11 answer 6: "Local teacher only").
- Its limits showed twice: slice 4.8 needed two pilots before LEFT JOIN counts, anti-joins and
  ratios were usable, and slice 4.9 (clarify v3) failed because it rarely proposed a group that
  passed every check.
- Open models released with text-to-SQL papers are trained for exactly this task, from the
  same Qwen2.5-Coder family as our students. Arctic-Text2SQL-R1-7B reports 88.8% on Spider test
  and 68.9% on BIRD dev (research_notes/NL2SQL problems and solutions/other_sources.md, not published).
- After round 3 the weakest area left on the development set is still reads: on MySQL,
  mlx-3b-r3 got 8 of the targeted LEFT JOIN count / anti-join / ratio reads right
  (results/targeted_reads_4.8.md).

## What these models can and cannot do (model cards read 28 Nov)

| | OmniSQL-7B (seeklhy) | Arctic-Text2SQL-R1-7B (Snowflake) |
|---|---|---|
| License | Apache-2.0 | Apache-2.0 |
| Limits on training other models with its outputs | none stated | none stated |
| Base | not stated on the card (Qwen2 architecture) | Qwen2.5-Coder-7B-Instruct, trained further with GRPO |
| Training data (card) | synthetic SynSQL-2.5M (Apache-2.0) plus "training sets from Spider and BIRD" | not stated on the card; the paper's notes say it dropped empty-result BIRD and Spider training examples |
| Dialect | SQLite only, per the card | not stated |
| Prompt | its own template (SQLite DDL, question, reasoning, then SQL in a code block) | not stated |
| Weights | 15.2 GB (bf16); about 4.3 GB after 4-bit MLX conversion | 15.2 GB (bf16); same after conversion |

Neither card states writes (INSERT, UPDATE, DELETE), refusal or clarify. PLAN §2 problem 7 and
our notes record that both train on SELECT only. So these models can help with reads only.
Writes, refuse and clarify stay with the current pipeline.

Neither card says Spider dev was used for training, and both report it (or Spider test) as an
evaluation set. Spider dev scores of models trained on data from these teachers are still
reported with that caveat; the sealed set (4.11) decides.

## Proposed use (reads only)

1. **Second judge on own reads.** For each read the 14B writes (statement first, as in 4.8),
   the specialist answers the generated question on its own. The read is kept only if both SQL
   queries give the same result through the executor (`compare_read`). This adds a filter on top
   of the existing ones and replaces none. Applied to new reads and, as a check, to the 84 own
   reads already in final_v3 (dropping any that fail is decided by the user after seeing the
   count).
2. **Question-first reads for the three patterns.** The 14B writes questions that need a LEFT
   JOIN count, an anti-join or a ratio on training-side databases. The specialist writes the
   SQL. A pair is kept only if it passes the 4.8 checks (gate, `run_read`, non-empty, the naive
   variant differs) and the 14B's own SQL agrees through the executor.
3. **Not used for** writes, refuse, clarify, or anything that reads development-set or sealed
   items. The rule "never put dev items into teacher prompts" applies to it too.

## Choice of model

OmniSQL-7B first: its training data is stated, it is SQLite-only like our training data, and
its card gives a prompt template. Arctic-Text2SQL-R1-7B second, if OmniSQL fails the check below.
Either one also restores the reference baseline PLAN §3 wanted. Arctic was dropped on 15 Nov only
because Ollama's library lacks it (BUILD_STATE.md, not published, approvals row 8); with mlx-lm installed since
19 Nov that no longer blocks.

Both are 7B, the same size as our Kaggle student, so this is an exception to "a larger model than
the one being trained". The reason: a task-trained 7B beats the general 14B on this task, and for
the 1.5B and 3B students it is still larger.

## How it would run

- Download from the official Hugging Face page at a pinned revision into models/hf (gitignored),
  convert with `mlx_lm.convert` to 4-bit into models/mlx, the same path the Qwen bases took.
  Needs the user's approval: about 15.2 GB download per model.
- Served in-process with mlx-lm under the memory guard, one model in memory at a time (the 14B
  in Ollama is unloaded while the specialist runs).
- Its prompt is its own template (this is a teacher prompt, not the run-time prompt). The code
  block is parsed out, and the SQL passes the gate and runs only through the executor.

## Check before any data is generated (fixed now)

Score the specialist once, as a reference model, on the 40 held-out reads and on Spider dev,
through the executor, with its own template. Its outputs are never used for training.

- Continue only if it beats qwen2.5-coder:14b on the held-out reads, scored the same way.
- If it does not, stop and record the result. The Spider dev and held-out numbers are kept as
  the §3 reference baseline either way.

## Slice and exit check (proposed: 4.10b, before 4.11)

- Pilot: about 50 question-first reads per pattern on 20 shuffled training-side databases, plus
  the second-judge pass over the 84 existing own reads. An agent reviews 30 kept pairs with the
  4.8 rubric; bars as in 4.8.
- If the pilot passes: the full run, rebuild as final_v4 with leak check and export, retrain the
  3B on the Mac with the same settings and seed, and score it on held-out, Spider dev and the
  development set on both engines.
- Keep round 4 only if paired development-set reads on MySQL do not fall against mlx-3b-r3,
  held-out reads+writes do not fall by more than the band (2), and the targeted reads do not fall.
  Otherwise round 3 stays, and the result is recorded.
- Then 4.11 as planned. The 1.5B and the Kaggle 7B are retrained on round 4 only if the 3B
  gains.

Cost: about one day (download and conversion, reference scoring, pilot, a 3B retrain of about
2.5 hours). It delays 4.11 by that much.

## Exact PLAN.md text changes

**§5, after "Teacher for own generation: ..." add:**

> (Changed 28 Nov with the user's agreement.) For reads only, an open text-to-SQL model
> (OmniSQL-7B, Apache-2.0; Arctic-Text2SQL-R1-7B, Apache-2.0, if OmniSQL fails its check) acts
> as a second teacher. It writes the SQL for question-first reads on the three second-round
> patterns, and it answers each 14B-written read question independently; a read is kept only if
> both results agree through the executor. It is not used for writes, refuse or clarify, and
> never sees development or sealed items. It is used only if, scored as a reference model, it
> beats the 14B on the held-out reads. Why: the 14B needed two pilots for these patterns (4.8)
> and could not produce clarify v3 data (4.9); a task-trained model is stronger on reads. It is
> 7B, the same size as the Kaggle student. That is an exception to "larger than the model being
> trained", because on this task it is stronger than the 14B.

**§3 Reference baselines, append:**

> (Changed 28 Nov.) The reference model is run through mlx-lm, since Ollama lacks it; it was
> dropped on 15 Nov for that reason only.

**§11, answer 6, append:**

> (Changed 28 Nov: an open text-to-SQL model, run locally, is added as a second teacher for
> reads; see §5.)

## Approvals this needs from the user

1. The PLAN.md changes above.
2. Download of OmniSQL-7B (about 15.2 GB) from its official Hugging Face page. Arctic-Text2SQL-R1-7B
   (about 15.2 GB) only if OmniSQL fails its check.
3. Slice 4.10b before 4.11. This also settles the open Kaggle 7B question: the 7B waits until we
   know which round it trains on.
