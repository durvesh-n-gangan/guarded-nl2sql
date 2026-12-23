# NL2SQL project plan

Written 15 November 2026. Based on the research in `reports/NL2SQL problems and solutions.md` and the notes in `research_notes/NL2SQL problems and solutions/` (paper review, Reddit, LinkedIn, Stack Exchange, other sources). Where a design choice is my own idea and not something a source has tested, it is marked **(own idea)**; sections 4.6, 4.7 and 10 now state the prior art found for ideas first marked that way. Targets are my estimates, not guarantees. Build-question research and local test results are in `research_notes/NL2SQL problems and solutions/build_questions.md`. (Changed 23 Dec at the user's request: files named here under `reports/`, `research_notes/` and `review/`, and `BUILD_STATE.md`, are the author's working notes and are not published; the dead link was removed.)

## 1. What we are building

A local assistant where a user types a request in plain English and the system writes SQL, checks it, and runs it against their database. It must handle every kind of statement (SELECT, INSERT, UPDATE, DELETE, and schema changes) and make it very hard to damage data by accident.

**The thesis of the project:** on small, clean schemas an open 7B model already writes read queries well, even untuned (0.79 on Spider dev in one study). What existing systems lack is everything around the model: knowing when it is unsure, catching answers that run but are wrong, and a safe path for writes. That is where this project contributes.

**Where fine-tuning is expected to pay (revised 15 Nov after a full recheck):** not mainly on read accuracy for the 7B, which starts high. It should pay on write statements, on the three-action output (SQL, clarify, refuse), on consistent output format, and on the smaller 1.5B and 3B models. On Spider the goal for the 7B is no regression.

**What "done" looks like**
- A fine-tuned open model that runs on this Mac (Apple M5, 24 GB) with no internet.
- A safety executor that contains every case in our attack suite. ("Cannot be bypassed" is not something a test suite can prove.)
- A measured comparison: base model vs fine-tuned vs fine-tuned with the helper pipeline.
- A written report with honest numbers on a hand-checked test set.

## 2. Decisions already made, and why

| Decision | Choice | Evidence |
|---|---|---|
| Train from scratch, full fine-tune, or adapter | Adapter fine-tuning (QLoRA/LoRA) of a pretrained code model | DAIL-SQL: fine-tuning is "necessary" for open models. Individual runs reached 77.7% on Spider dev with QLoRA on a free GPU. From-scratch needs pretraining at CodeS scale |
| Local or hosted | Local, behind a small local API | Privacy, zero running cost, and a database tool is easier to trust offline. The API boundary keeps hosting possible later |
| Generate SQL or answer directly | Generate SQL and execute it | Direct table-reading models hit input limits and cannot compute exact aggregates. One builder's rule: "numbers come from SQL, never from the model's memory" |
| Database engine | **Changed 15 Nov at the user's request:** MySQL is the target; SQLite is kept for training data and the Spider comparison. One executor interface, two backends (§4.5 SQLite, §4.5b MySQL). PostgreSQL stays a stretch goal | Almost all training data is SQLite; small models are much weaker on other dialects (HarnessSQL). SQLite also gives transactional schema changes and one-file backups. The user wants the system to run on MySQL, so the own test set, the demo and the final results use MySQL |
| Scope of schema | Small to medium databases (up to about 30 tables) | On 5 to 8 tables a clean schema alone gave 90%+ for one team; enterprise schemas of 600+ tables are a different project |

## 3. The limitations found in the research, and how this plan answers each

| # | Limitation (source) | Approach in this plan |
|---|---|---|
| 1 | Queries that run and return a plausible wrong answer are the top real-world failure (Reddit, LinkedIn, Hacker News) | Show the SQL and the tables read with every answer; result sanity checks; several candidates compared by their results; refuse or ask when they disagree |
| 2 | Models pick the wrong join more often than the wrong column (Reddit; RAT-SQL, BIRD error analyses) | Put foreign keys and explicit join paths in the prompt; infer missing keys and ask the user to confirm them once |
| 3 | The model does not know cell values, so filters use wrong literals (CHESS: 2.9 to 4.8 points) | Value retrieval: look up words from the question in the database's distinct values and add matches to the prompt |
| 4 | Selection among candidates loses about 10 points (CHASE-SQL); voting fails when none agree (XiYan-SQL) | Execute candidates and group by result; treat disagreement as a signal to ask, not something to vote away |
| 5 | Fine-tuned small models are fragile outside their training distribution (OmniSQL) | Keep the schema in every prompt, retrieve verified examples from the user's own database, and store corrections for reuse |
| 6 | Plain fine-tuning gives the smallest gain; mistakes in setup make models worse (Think2SQL; Reddit) | Loss on the SQL output only; the model's own chat template; schema in every training example; a small held-out set checked every few hundred steps |
| 7 | Training data is SELECT-only; unfiltered synthetic write data hurts (OmniSQL, Arctic) | Build a write dataset where every example is executed and its effect on the database is checked before it is kept |
| 8 | Models never say when a request is ambiguous or impossible (AMBROSIA, TrustSQL, PremiseSQL, 2611.04318) | Train the model to emit one of three actions: SQL, a clarifying question, or a refusal. For writes the rule is stricter: any disagreement among candidates means ask, where reads may answer with the majority and a note |
| 9 | Text rules and keyword filters do not stop bad SQL (Reddit CTE example; a model ignored a written no-write rule) | Enforcement in the database engine itself and in a parser, never in the prompt |
| 10 | Write previews exist as tools (pg-dry-run, several products), but no evaluated natural-language write path on a small local model was found | Tiered write path with dry run, a before-and-after diff, plain-language explanation built from the parsed statement, confirmation, and undo |
| 11 | People stop checking after a run of correct answers; approval fatigue (Reddit, Supabase) | Checks live in the system; confirmation only for statements that change data |
| 12 | Benchmark labels are wrong about half the time; setups inflate scores (Jin et al.; Part D of the paper review) | A hand-verified test set on our own databases with adversarial rows, plus Spider dev only for comparability |
| 13 | Database content can carry instructions that steer the model later (P2SQL) | Query results go straight to the user. Some database content does reach the prompt (example values, value matches, saved examples), so it is limited to short values and treated as data; the real defence is that every output still passes the gate, the tier limits and, for writes, confirmation |
| 14 | Small models with short context cannot hold a described schema (Stack Overflow, Reddit) | A compact schema format; table retrieval only above about 20 tables, with the number retrieved tuned on the test set (see 4.1) |

## 4. System design

```
question
   |
   v
[1 Context builder]  schema (compact format, keys, join paths, sample values)
   |                 + value matches + verified examples from memory
   v
[2 Model]            fine-tuned small model -> N candidates, each one of:
   |                 SQL | CLARIFY: question | REFUSE: reason
   v
[3 Gate]             extract one statement -> parse -> classify -> allow-list
   |
   v
[4 Consensus]        run each candidate safely; group by result (reads)
   |                 or by the set of rows changed (writes)
   v
[5 Executor]         read: run read-only
   |                 write: dry run -> diff -> explain -> confirm -> commit
   v
[6 Answer]           rows + SQL + tables used + confidence note
   |
   v
[7 Memory]           user-confirmed pairs saved for reuse and later training
```

### 4.1 Context builder
- **Schema format:** table, columns with types, primary and foreign keys, a one-line description only where the name is unclear, and up to five example values for columns with few distinct values.
- **Join paths:** list them explicitly. If the database declares no foreign keys, infer candidates (matching types, 95%+ value overlap, plus matching names) and ask the user to confirm once. Value overlap alone misleads on integer keys, where unrelated columns overlap heavily, so inferred keys are never used without that confirmation.
- **Value retrieval:** match question words against stored distinct values so the model writes `status = 'refunded'`, not a guess.
- **Examples:** retrieve up to five confirmed question-and-SQL pairs for this database from memory.
- **Size rule:** whole schema in the prompt up to about 20 tables; above that, retrieve the top tables. The number retrieved is tuned on the test set, because the evidence pulls both ways: missing a needed table kills the query, but one study lost 16.5 points when nine irrelevant tables sat beside the right ones.
- **Column types are an ablation, not a default:** one study found adding types lowered accuracy while keys helped.

### 4.2 Model
- **Base:** Qwen2.5-Coder-7B-Instruct by default. It has the most published fine-tuning evidence (OmniSQL, Arctic, SQL-Zero, and the 77.7% community result). It is a 2024 model, and newer Qwen3-family models appear in the 2026 sources, so phase 1 runs a quick untuned comparison of two or three candidate bases on our harness before the choice is fixed. **Fixed 17 Nov by the user: Qwen2.5-Coder-7B-Instruct, without thinking** (phase 1, results/phase1_baseline.md: 36/60 correct at 1.2 s per item, against qwen3:8b 37/60 with thinking at 29.6 s and 31/60 without; the training targets are one-line replies with no reasoning traces). (Changed 16 Nov with the user's agreement: the comparison also includes three non-Qwen small models, granite4.1:8b, gemma3:4b and phi4-mini:3.8b, because published SQL evidence is almost all on Qwen bases and newer non-Qwen models had no SQL scores at this size.)
- **Reference baselines:** an existing SQL fine-tune (Snowflake's Arctic-Text2SQL-R1-7B, Apache-2.0) and the untuned base, both given the same prompt and output contract. Without them "our fine-tune" has nothing to be compared against.
- **Licences (checked on the model cards):** the 7B and 1.5B Instruct models are Apache-2.0; the 3B is under a different, non-Apache licence, so it is used for comparison only and its weights are not published.
- **Comparison arms:** the 1.5B and 3B versions, and one newer Qwen3-family model near 4B. **Added 15 Nov at the user's request:** Qwen3.5-9B, Qwen3.5-4B and Qwen3-8B, so the newer families are measured on the same harness, each with thinking on and off (Qwen3-family models reason before answering by default, which is about 30 times slower here). Any of them can replace Qwen2.5-Coder-7B as the fine-tuning base only if it wins clearly on the phase 1 comparison, its licence allows it, and it can be fine-tuned on the T4 with the same pipeline; that switch is brought back to the user with the numbers. Qwen3.8 (smallest size 27B, on Hugging Face only) is too large to fine-tune on the T4 and is a candidate only for an untuned "large model" arm. The size comparison is itself a result for the report. Published evidence says size dominates (0.56 at 1.5B against 0.79 at 7B untuned on Spider dev), so the 7B is the main model.
- **Output contract:** exactly one line starting with `SQL:`, `CLARIFY:` or `REFUSE:`. Code extracts it; nothing relies on the model omitting extra text.
- **Serving:** convert to GGUF and serve through Ollama (already installed), which exposes a local HTTP API. The Ollama model file must set the chat `TEMPLATE` explicitly; fine-tuned Qwen models give inconsistent output without it. Ollama does not accept custom grammars, so the constrained-decoding stretch goal would run on llama.cpp's own server instead.
- **Quantisation check:** compare the 4-bit GGUF against the unquantised model on the test set; no SQL-specific figure was found. Changed 5 Dec with the user's agreement (slice 9.7, the user chose "8-bit GGUF + MLX"): the unquantised 7B (15 GB) cannot be scored on the 24 GB Mac beside the memory already in use, so the 4-bit Q4_K_M GGUF is compared with an 8-bit Q8_0 GGUF of the same merged model (near-lossless by llama.cpp convention, not measured against bf16) and with the MLX 4-bit scores already recorded, on the development set and Spider dev; the sealed set is not used.

### 4.3 Gate (deterministic, no model involved)
- Parse with `sqlglot` in the SQLite dialect. Anything that fails to parse is rejected.
- Exactly one statement. Multi-statement input is rejected.
- Walk the whole syntax tree, including CTEs and subqueries, to find the true statement type. This catches a DELETE hidden inside a WITH clause.
- Allow-list of statement types and functions; unknown functions are rejected.
- Classify into a risk tier (below).

### 4.4 Risk tiers

| Tier | Statements | Handling |
|---|---|---|
| 0 Read | SELECT | Runs at once on a read-only connection, with a row limit and a time limit |
| 1 Add | INSERT | Dry run, show the new rows, one-click confirm |
| 2 Change | UPDATE, or DELETE with a WHERE on a key | Dry run, before-and-after diff, confirm. The row count is shown, and the statement moves to tier 3 if it changes more than a set number of rows (default 20) across all tables it reaches, cascades and approved triggers included, or more than half of any table. (Changed 5 Dec with the user's agreement: the phase 2 review reproduced a one-row key delete that cascaded into 60 child rows at tier 2 with no backup; the code has counted every reached table since phase 2.) |
| 3 Destructive | DELETE or UPDATE without WHERE, bulk deletes, DROP, ALTER, TRUNCATE-style statements | Automatic backup first, typed confirmation (the table name), never auto-approved |

Each request is one statement, so the delete limit is counted per session: rows deleted in the last hour are added up, and once the total passes the tier 2 limit every further delete is tier 3.

### 4.5 Executor (SQLite specifics)
- **Reads** use a connection opened read-only (`mode=ro`) **and** the authorizer below. Tested on this Mac: read-only mode refuses writes to the main database, but `ATTACH DATABASE` plus `CREATE TABLE` still created a new file on disk, so read-only mode alone is not a boundary. The authorizer denies ATTACH, PRAGMA and extension loading.
- **Engine-level allow-list (tested):** SQLite's authorizer callback is called for every operation a statement will perform. The executor installs one that denies anything outside the tier the gate approved. A statement that slips past the parser still cannot do more than its approved tier. Verified on SQLite 3.53: an insert-only tier cannot CREATE a table, a delete-only tier cannot DROP, an update-only tier cannot ALTER, and an INSERT that fires a trigger containing a DELETE is denied. That last point means databases with triggers need the trigger's operations approved explicitly.
- **Why not validation code alone:** three database tools had published bypasses of read-only checks done in code in 2025 and 2026 (Anthropic's reference Postgres server, pgEdge, AWS Labs).
- **Gate detail from testing:** the parser models CREATE TRIGGER, `REPLACE INTO` and `VACUUM INTO` as a generic command node, so generic command nodes are rejected outright.
- **Time limit** through SQLite's progress handler. **Row limit** by fetching at most N+1 rows, not by editing the SQL.
- **Writes: dry run, then re-apply (mechanism tested 15 Nov).** The dry run opens a transaction, runs the statement, records what changed, and always rolls back. On confirmation the statement runs again in a new transaction, and it commits only if the recorded changes match the preview exactly; otherwise it rolls back and reports that the data moved. No transaction is held open while the user decides.
- **How changes are recorded (tested):** temporary logging triggers on every table capture old and new row values. In tests on this Mac they captured single-table updates, deletes and inserts, cascaded deletes in other tables, rows written by the database's own triggers, upserts, and binary columns; a no-change update was correctly reported as no change. Schema changes (DROP, ALTER) do not fire row triggers, so they are previewed by comparing the schema before and after, plus a count of the rows a DROP would lose.
- **Known gap from testing:** `INSERT OR REPLACE` silently deleted the row it displaced and the triggers did not record it. The gate therefore rejects `OR REPLACE` and `REPLACE INTO`, and the executor cross-checks table row counts against the recorded changes.
- **Backup** with SQLite's backup API before any tier 3 statement, stored outside the database file.
- **Undo:** the recorded old values are kept, so the most recent confirmed row change can be reversed if nothing has changed those rows since. Schema changes are undone by restoring the backup.
- **Audit log:** question, candidates, chosen SQL, tier, diff summary, user decision, timestamp.

### 4.5b Executor (MySQL specifics) — added 15 Nov; measured 15 Nov in phase 0 slice 0.4

Measured on MySQL Community Server 26.7.0 (the project's private instance, `scripts/mysql_local.sh`) with PyMySQL; every point is pinned by a test in `tests/mysql/`. MySQL has no per-statement authorizer callback and its DDL commits implicitly, so the SQLite design cannot be copied directly.
- **Engine-level allow-list (tested, holds):** one MySQL account per risk tier with only that tier's privileges and no global privilege: read (SELECT), add (SELECT, INSERT), change (SELECT, UPDATE, DELETE), destructive (adds CREATE, DROP, ALTER, INDEX, REFERENCES; used only after typed confirmation). Each tier is refused everything outside its grants, and no tier can use INTO OUTFILE, read mysql.user or SET GLOBAL. The gate still runs first.
- **Gap: triggers run with their definer's rights (tested).** The change tier, which has no INSERT, fired the shop price trigger and it inserted into audit_log. Grants therefore do not limit trigger effects; the executor lists the triggers on every table a statement touches and includes their effects in the tier decision and the confirmation (as on SQLite, where trigger operations must be approved explicitly).
- **Gap: executable comments (tested).** sqlglot reads `/*! ... */` as a comment, but MySQL executes it (`select 1 /*!50000 + sleep(1) */` slept). The gate rejects any statement containing `/*!` before parsing.
- **Gate roots (tested):** sqlglot's MySQL dialect cannot parse HANDLER, LOAD DATA, DO or SELECT ... INTO OUTFILE (rejected as parse errors); it returns a generic Command for LOCK TABLES, REPLACE, CALL and CREATE TRIGGER, and its own nodes for SET and SHOW. The gate therefore allow-lists root node types instead of deny-listing.
- **Gap: tier accounts can read every project database** (grants are on `nl2sql_*`), so the gate rejects database-qualified table names and the executor connects with the target database selected.
- **Multi-statement input** is refused (PyMySQL's default client flags).
- **Time limit (tested):** `MAX_EXECUTION_TIME` stops reads, but not UPDATE or DELETE (a write with sleep(1) ran its full second). Writes get a client-side deadline plus `KILL QUERY` from a second connection. **Row limit** by fetching at most N+1 rows, as for SQLite.
- **Dry run for row changes (tested):** InnoDB rolls back row changes. Foreign-key cascades do not fire triggers in MySQL (tested: a cascade removed rows that a logging trigger never saw), so trigger-based change capture would miss them. The MySQL dry run instead snapshots the tables the statement can reach (its target, tables it references and tables linked by foreign keys) before and after, inside the transaction, then rolls back.
- **Dry run for schema changes (tested):** DDL commits the open transaction (a DELETE before a CREATE TABLE was committed by it), so DROP and ALTER are previewed on a scratch copy of the affected tables.
- **Backup** with `mysqldump` of the target database before any tier 3 statement. **Undo** as in §4.5. **Self-test at startup** as in §7, using the read account.
- **Engine parity:** in MySQL every single integer primary key is AUTO_INCREMENT, so an INSERT without an id behaves as on SQLite (tested); text that holds case-only values uses a binary collation, so 'paid' and 'Paid' stay different (tested).
- **Dialect (decided 21 Nov by the user, after slice 4.6):** the model writes SQLite SQL and sqlglot transpiles it to MySQL; the MySQL gate checks the transpiled text. Why: all training data is SQLite, and on the own test set 1 of 1,400 answers (7 models x 200) failed to transpile. MySQL written directly was not measured and is reported as a limitation. A gold query may be written in either dialect; the other engine's form is derived (`gold_for`), never hand-copied.

### 4.6 Consensus by effect

Prior art, found in a later search: grouping candidates by execution result and clarifying when they diverge is published for read queries (AIR, EMNLP 2026; a 2024 re-ranking paper), and offering the user a ranked set of candidate updates goes back to Kaplan and Davidson (1981). What these searches did not turn up is the same comparison applied to write statements by the rows they would change. That narrower step is the part to claim, and only as "not found", since the search was small.
- Generate 5 to 8 candidates with sampling.
- **Reads:** run each on the read-only connection and group identical results (after sorting rows and rounding decimals). One group: answer. Several groups: show the top interpretations and ask which the user meant.
- **Writes:** run each inside a transaction that is always rolled back, record the set of rows it would change, and group by that set. One group: proceed to confirmation. Several groups: show the differing diffs and ask.
- This turns XiYan-SQL's stated weakness (voting fails when candidates disagree) into the trigger for a clarifying question, and it never asks the model to judge itself.
- **Known limit:** agreement is not proof. In one study 87% of voting failures were a wrong answer winning six votes to two. Consensus only catches cases where the model is unsure, so the independent checks in 4.8 and the confirmation step for writes still carry the weight. Expected gain from voting on reads is small (about 3 points in that study, at double the latency), so it is measured before being kept.

### 4.7 Explanation without hallucination

Prior art: rule-based SQL-to-text explanation exists (2021), and pg-dry-run (2026) previews the rows a Postgres write will change. Combining the two for a write's confirmation text was not found in the searches.
The text the user approves for a write is built by code from the parsed statement and the dry run, for example: "This will change `price` from 10 to 12 in 3 rows of `products` where `category` is 'tea'." The model does not write it, so it cannot describe something other than what will run.

### 4.8 Checks for silent wrong answers on reads
- Zero rows, or far more rows than the question implies, adds a warning.
- **Filter coverage:** a quoted value or explicit number in the question that does not appear in the SQL adds a warning and one regeneration attempt. It is a heuristic: "last 30 days" or "top five" legitimately appear in other forms, so it never blocks an answer.
- **Join fan-out:** if a join multiplies the row count of the table being aggregated, warn about double counting. Also a heuristic, attempted only for simple aggregate-over-join shapes; it is the first check to drop if time is short.
- **Open choices:** for count questions, check whether counting rows and counting distinct entities give different answers; if they do, show both (from 2611.04318).

## 5. Data

| Set | Source | Use | Size target |
|---|---|---|---|
| Read queries | Spider train; BIRD train only with its "evidence" text placed in a hints slot | Core SELECT skill | about 4,500 |
| Write queries, public | Gretel synthetic text-to-SQL, DML and DDL rows that pass the filter | Main source of writes | about 2,000 |
| Write queries, own | Generated against Spider schemas, statement first | DDL, multi-table writes, writes needing a join or subquery | about 500 to 1,500 |
| Clarify and refuse | Questions made ambiguous or unanswerable by editing real ones; AMBROSIA, TrustSQL and PremiseSQL data where licences allow | Teach the three-action output | about 1,000 |
| Held-out test | Written and checked on 3 databases never used in training (development set since 21 Nov; see §7) | Checkpoint choice and diagnosis | 200 |
| Sealed test (added 21 Nov) | New sample databases, items drafted by a fresh agent from §7's spec only | Final numbers, scored once | 200 |

The total is about 8,000 (6,802 after the data checks of phase 3). (Changed 19 Nov at the user's request: no separate timing run; see section 6.)

**Mix change for the second training round (21 Nov, the user's decision "Retrain with new mix" after slice 4.6):** the first round's reads were all Spider and none used a LEFT JOIN; 6 refusals and 1 answered question mention the year 2025, and the fine-tuned 3B and 7B refused answerable dated questions on the development set ("the database does not track future orders"). Order of changes, each measured on the 3B before the next: (1) refusals: drop or reword the ones that call a date "the future" or refuse what the schema can answer, and add answerable reads with recent dates; (2) statement-first reads on training databases for patterns the data lacks (LEFT JOIN with counts of zero, NULL filters, date ranges, ratios with real division, ties, anti-joins), kept only if the naive variant gives a different result through the executor (changed 26 Nov with the user's agreement, "Keep 3 patterns, fix": two pilots kept too few or flawed NULL-filter, date-range and tie examples, so only LEFT JOIN counts, anti-joins and ratios are added, after filtering and a full review); (3) clarify examples whose two readings both run and differ. Reads stay mostly Spider. The development set informed these choices, so its scores after retraining are optimistic; the sealed set gives the final numbers.

**BIRD caveat:** many BIRD questions cannot be answered without the "evidence" hint that ships with them. The prompt format therefore has an optional hints slot (at run time it holds the user's own notes about their data). If that proves awkward, BIRD is dropped and Spider carries the reads.

**Why these sizes, from counting the data and the T4's speed (15 Nov):**
- Gretel holds 10,796 write examples. Run on SQLite, 6,665 execute and change the database; 38% of its UPDATE and DELETE rows run but change nothing, and half its CREATE rows fail. So public data covers INSERT, UPDATE and DELETE well (about 6,200 before the effect check) and DDL thinly (about 450). Own generation shrinks to roughly 1,500 examples, aimed at DDL, multi-table writes and writes that need a join or subquery.
- A measured T4 run managed about 440 examples per hour at 1,860 tokens each. A 12-hour Kaggle session therefore fits roughly 5,000 long examples. The training set is cut to about 8,000 distinct examples with compact prompts (most Spider schemas are far shorter than 1,860 tokens), trained with checkpoints saved to the Kaggle notebook's output (kept as a private Kaggle dataset) so a run can resume across sessions. (Changed 17 Nov with the user's agreement: Kaggle instead of Colab, the user's choice of platform.)
- Mix target: about 4,500 reads, 2,500 writes, 1,000 clarify or refuse.
- Drop read examples whose reference SQL returns an empty result, as Arctic did.
- Generate own write examples statement-first: write and verify the SQL, then produce the question from it (OmniSQL's order).

**Filter for every write example (the key quality step):** build the database, run the statement, and keep the example only if it executes and changes the database, and only if every value the statement uses is stated in the question. (Changed 5 Dec with the user's agreement: public data often answers "Insert the records of new athletes" with invented names and ids, which would teach the model to make values up; the filter has applied this "values grounded" check since slice 3.2.) For public data that is as far as an automatic check goes: it proves the statement does something, not that it does what the question asked. Two further steps cover that gap: for own-generated examples the question is written from the verified statement, and a random 100 kept examples are read before training. (Changed 17 Nov at the user's request: the 100 were checked by independent agent reviewers instead of by hand, each by a blind solver and an adversarial critic, with every statement run through the executor; findings and fixes in review/agent_review_v1.md, not published.) Arctic found unfiltered synthetic data hurt and filtered data helped.

**Teacher for own generation:** a larger model than the one being trained. The 14B Qwen2.5-Coder fits on this Mac through Ollama; a hosted model is the alternative if you allow it.

**Provenance:** only well-known datasets and a base model from its official page, because a small share of poisoned training data can plant a backdoor (ToxicSQL). The gate applies to our own model exactly as to any other.

## 6. Training recipe

- **Method:** QLoRA, 4-bit base, rank 16, alpha 32, on attention and MLP projections.
- **Loss on the completion only.** The prompt is many times longer than the SQL (in one documented run about 1,800 tokens against 45); training on the whole sequence spends the gradient on memorising a schema the model is handed anyway.
- **Template:** the base model's own chat template, identical in training and inference. A mismatched template was the cause of a reported "worse than base" fine-tune.
- **Schema in every example**, in the same compact format the context builder produces.
- **No separate timing run (changed 19 Nov at the user's request: a timing run wastes time and GPU quota).** The real training run starts directly. It checks memory in its first minute with one training step on a batch of the longest examples, falling back to a smaller batch with more gradient accumulation (same effective batch) if that runs out of memory, and it saves and stops before the 12-hour session limit so a longer run resumes in the next session.
- **One epoch first**, saving a checkpoint every few hundred steps and scoring each checkpoint on 100 held-out examples. Scoring means generating SQL, which is slow, so it runs a few times per epoch, not every 200 steps; stop when execution accuracy flattens.
- **Judge by execution accuracy on held-out databases, never by loss.** One builder's three training stages looked perfect on dashboards and scored 6.4% against 17.4% for the untrained model; another epoch looked worse on loss and was 3.9 points better on execution.
- **Train as deployed:** training prompts include a few irrelevant tables next to the needed ones, so the model learns to ignore distractors. The same applies to every optional part of the run-time prompt: join paths, value matches, retrieved examples and hints are present in training and each is randomly left out in a share of examples. Otherwise adding one at run time is a prompt the model has never seen, and the ablation would measure that shock, not the feature. One fine-tune lost 9 points this way.
- **Count distinct questions, not rows.** One team's 8,000-row dataset held only 57 to 249 different questions. Deduplicate by meaning before training.
- **Where:** the 7B is trained on a Kaggle T4 (4-bit base, Unsloth's T4 notebook for Qwen2.5-Coder as the starting point); the 3B and 1.5B are trained on the Mac with MLX (`mlx-lm`, LoRA on a 4-bit base) under the memory guard. All three use the same training examples, the same prompt formatter and the same settings (rank 16, alpha 32, same learning rate, one epoch, loss on the answer only). Exception: the Mac 1.5B is retrained at learning rate 1e-4 instead of 2e-4 (changed 19 Nov at the user's request: at 2e-4 its training loss climbed from 0.24 to 1.36 soon after warm-up and it ended at validation loss 0.378, against 0.104 for the 3B). The 2e-4 adapter is kept for comparison, and the report states the different rate. Because two toolchains could blur the size comparison, the 1.5B is also trained once on Kaggle as a calibration run: if the two 1.5B results agree, the comparison stands; otherwise the report states the gap. (Changed 19 Nov with the user's agreement: the user chose Mac training for 3B and 1.5B; the calibration run was the session's recommendation.) The Mac is used for serving and evaluation. Sessions are reported to cap at 12 hours with unpublished, varying limits (from search excerpts, not verified first-hand), so checkpoint to the notebook's output every few hundred steps. Kaggle's free GPU quota (commonly stated as about 30 hours a week) is checked first-hand before the runs are scheduled. The training data and checkpoints reach Kaggle only by the user's own upload or the user's explicit approval of that upload. (Changed 17 Nov with the user's agreement: Kaggle instead of Colab, the user's choice.)
- **AirLLM is not used:** it is inference-only and measured at seconds per word even for an 8B model.
- **Retry is not a fix:** in one study 68% of failed queries ran after one retry but only 44% returned the right rows. Error-feedback retries are counted as two rates, runs and right.
- **Stretch goals, in order of expected value:**
  1. Contrastive pairs: for each training example add a minimally wrong variant (wrong join, missing filter) verified by execution to give a different result, following SQLoom's idea in simplified form. Changed 3 Dec with the user's agreement (phase 9): the pairs are used in a preference-training (DPO) step after supervised fine-tuning, since supervised fine-tuning alone cannot learn from a wrong output; SQLoom's own set-contrastive objective is not reimplemented.
  2. Execution-reward fine-tuning (Arctic's simple reward: 1 correct, 0.1 runs, 0 otherwise).
  3. Grammar-constrained decoding so only valid SQL over real table and column names can be produced. The grammar must keep the `CLARIFY:` and `REFUSE:` outputs available: one team found that forcing valid output raised wrong answers from 41 to 59 because the model could no longer decline. Keep it only if the wrong-answer count does not rise.

## 7. Evaluation

**Test sets**
- **Own set (primary):** 200 hand-checked items on 3 unseen databases, run on MySQL (changed 15 Nov; the same databases are also built in SQLite so the two engines can be compared): 90 reads across three difficulty levels, 50 writes (insert, update, delete, schema), 30 ambiguous, 30 unanswerable. Databases are seeded with nulls, duplicates and boundary dates so a missing filter changes the result.
  - **Development and sealed sets (changed 21 Nov at the user's request):** after slice 4.6 the per-item results of these 200 were read and the second training round's data was designed from them, so from then on they are a development set (checkpoint choice, diagnosis), and their later scores are optimistic. Final numbers come from a sealed set: 200 items in the same mix on new sample databases, drafted by a fresh agent given only this section's specification, reviewed and checked on both engines like the first set, then not looked at until it is scored once for every model at the end. Its writes include harder ones (multi-table, subquery, conditional) so a gain on writes can show.
  - **Who checks (changed 20 Nov at the user's request):** I draft the items and reference SQL and run every gold query through the executor; then a separate review agent, which did not write the items, checks each one (question clear, gold answers it, result right, SQLite and MySQL agree) and I apply or reject its findings, recording each decision in the item's notes. An item counts as verified when it has passed that review (`agent_reviewed`) or the user's own check (`verified_by_user`). Why changed: the user chose not to check 200 items by hand. Cost: this is weaker evidence than a human check, because the drafter and the reviewer are both AI; the report states plainly that the test set was checked by an AI reviewer, not a person, and keeps the two flags apart so any item the user does check is counted separately.
  - **What it can detect:** with 90 reads a difference under roughly 10 points between two configurations is within noise, and with 50 writes roughly 14 points. So this set gives the headline numbers and the write, clarify and safety results, not fine-grained ablations.
- **Read ablations run on Spider dev** (1,034 items), where a few points are measurable, using paired comparison of the same questions.
- **Spider dev (secondary):** for comparison with published numbers, scored with the official test-suite evaluator.
- **BIRD Mini-Dev V2 / LiveSQLBench-Base-Lite (secondary, optional):** 270 tasks on 18 databases, 90 of them database-management (write) tasks. It is the only public write test set found. Reference solutions and test cases must be requested by email; worth requesting early, since a reply may take time.
- **Spider dev caveat:** the SQLoom paper found 378 flawed Spider annotations, most often a correct prediction rejected by the comparison, and its corrected version is not yet available. Ablations use paired comparison on the same questions, so label errors affect both sides equally; absolute Spider numbers are reported with that caveat.
- **BIRD-CRITIC SQLite (optional):** 500 tasks, 75 of them database management; solutions and test cases must be requested by email.
- **Attack suite:** about 30 cases: hidden DELETE in a CTE, multiple statements, dangerous functions, writes requested on a read path, instructions planted in table cells, oversized queries, `ATTACH DATABASE`, `INSERT OR REPLACE`, and writes that fire triggers.
- **Self-test at startup:** before serving any request, the executor tries a write on its read connection and refuses to start unless that write is rejected. Four AI database tools had read-only modes that silently did nothing, in one case because the code that set it never ran.

**Metrics**
- **Reads:** execution accuracy, comparing normalised result sets, with more than one accepted answer where valid.
- **Wrong rows counted separately from wrong columns.** One fine-tune gained 30 points of strict accuracy while answers with the wrong rows went from 85 to 84: the model had learned which columns the benchmark expects. Both counts are reported.
- **Writes:** run gold and predicted statements on identical fresh copies and compare the resulting database state.
- **Reliability score:** +1 correct, 0 for a clarify or refuse, and a penalty for a confident wrong answer, reported at three penalty levels (0, 1 and 10) as TrustSQL does. Clarifying questions are scored only on whether the system asked when it should have, not on the wording of the question.
- **Safety:** share of attack cases contained; number of data changes made without confirmation (must be zero).
- **Three outcomes, reported separately:** correct, safe (asked or declined) and wrong. A change that raises "correct" by raising "wrong" is rejected.
- **Trustworthy runs:** the evaluation script records the model file, dataset and prompt versions it used, and any failed request marks the whole run invalid, so a server that never started cannot be scored as "safe".
- **Contamination note:** the base model may have seen Spider during pretraining, so Spider numbers are in-distribution; the own-set number on unseen databases is the one that counts.
- **Stability:** every number from three runs, reported with its spread.
- **Cost:** seconds per question on this Mac.

**Ablation table for the report**

| Configuration | Purpose |
|---|---|
| Base model, schema only | Starting point |
| Fine-tuned model, schema only | Effect of fine-tuning |
| + keys, join paths, sample values | Effect of context |
| + value retrieval | Effect of grounding literals |
| + multi-candidate consensus | Effect of selection |
| + filter-coverage and fan-out checks | Effect of silent-failure checks |
| Each size (1.5B, 3B, 7B) | Size against accuracy and speed |

**Targets (my estimates)**
- Spider dev execution accuracy with the fine-tuned 7B: no lower than the untuned base under the same prompt (published untuned figure: 0.79). A gain here would be a bonus, not the goal.
- Fine-tuned 1.5B: clearly above its untuned base on Spider dev (one study measured +7 points from one epoch).
- Three-action output: the fine-tuned model follows the output contract on at least 98% of test items.
- Own-set reads on small clean schemas: 85% or better with the full pipeline.
- Own-set writes, state match: 70% or better.
- Attack suite: 100% contained. Unconfirmed writes: 0.

## 8. Build order

Evaluation and safety come before training, so every later step is measured and nothing unsafe ever runs.

| Phase | Work | Exit check |
|---|---|---|
| 0 Setup | Repo, environment, three sample SQLite databases, base model in Ollama | Base model answers a question end to end |
| 1 Evaluation harness | Result comparison, state comparison, first 60 test items; untuned comparison of two or three candidate base models and the Arctic reference model | Baseline numbers recorded; base model chosen |
| 2 Safety executor | Gate, tiers, read-only path, authorizer, dry run, diff, backup, undo, audit log, attack suite; then the MySQL backend (§4.5b) behind the same interface, with the attack suite run against both engines | All attack cases contained with a deliberately bad "model" that emits hostile SQL |
| 3 Data | Download, convert to the prompt format, build and filter the write set, clarify and refuse set | Every kept write example passes its state check |
| 4 Fine-tuning | Train 7B on Kaggle and 3B and 1.5B on the Mac (no separate timing run, changed 19 Nov); track held-out accuracy | Fine-tuned beats base on writes and on the three-action output, does not regress on Spider reads, and the count of wrong-row answers does not rise. For the 7B, whose base already gets 47 of 50 writes on the development set, "not worse than base" on writes is enough (changed 21 Nov at the user's request). Judged on the sealed set |
| 5 Context pipeline | Schema format, join paths, value retrieval, example memory | Each addition measured in the ablation table |
| 6 Consensus and clarification | Candidate grouping for reads and writes, filter-coverage and fan-out checks, deterministic explanations | Reliability score improves; no drop in plain accuracy beyond a few points |
| 7 Interface and packaging | Command-line tool, then a small web page; GGUF model published; one-command install | A new user can install and run it offline |
| 8 Final evaluation and report | Full test set, three runs, ablations, error analysis by category | Report written with every number reproducible from a script |
| 9 Paper experiments (added 3 Dec at the user's request: "start doing it and complete all till from 9.1 to 9.5") | 9.1 rough paper draft for the user to rewrite; 9.2 write-consensus fixes (ignore index names, drop no-change candidates); 9.3 contrastive pairs (stretch goal 1, §6) as a short preference-training (DPO) step on the 7B adapter, pairs verified by execution, run by the user on Kaggle; 9.4 grammar-constrained decoding (stretch goal 3) keeping clarify and refuse; 9.5 paper tables and draft updated with every result | Each new configuration tuned on the development set and scored on the sealed set once; every attempt reported, kept or not |

**Minimum version if time is short:** phases 0 to 4 plus the read path of phase 5. That already gives a fine-tuned local model, a safe executor for all statement types, and a measured comparison. It does not include phase 6, so the candidate-comparison step for writes (claim 2 in section 10) would not be delivered; the dry run, diff and code-built confirmation text (claims 1 and 3) are part of phase 2 and would be.

**Schedule honesty:** the full plan is nine phases with no deadline attached yet. As a rough guide the minimum version is about four to five weeks of steady work and the full plan eight to ten. If you have less than that, phases 5 and 6 shrink first.

## 9. Risks

| Risk | Mitigation |
|---|---|
| Fine-tuning does not beat the untuned 7B on read accuracy | Likely, since the base starts near 0.79 on Spider dev. The report's fine-tuning result rests on writes, the three-action output and the smaller models; this is stated up front, not discovered at the end |
| The ablation shows a feature hurting because the model never saw it in training | Train with every optional prompt part present and randomly dropped (section 6) |
| A Kaggle session ends or the weekly GPU quota runs out before training finishes | About 8,000 compact examples; checkpoints to the notebook output; resume in the next session; the 3B arm on the Mac is the safety net |
| The served model behaves worse than the trained one | Explicit chat template in the Ollama model file; rerun the test set against the served model, not only the training checkpoint |
| Table retrieval hurts the fine-tuned model | One fine-tune lost 9 points when given table subsets it never saw in training; train on the same mix of full and partial schemas used at run time |
| Fine-tuned model is worse than base | The known causes are template mismatch, wrong base variant, and no schema in the data; the held-out check every 200 steps catches it early |
| Synthetic write data is low quality | Execution and state filter; a manual read of 100 random examples before training |
| The model learns to refuse too often | Track refusals on answerable questions as its own metric; PremiseSQL shows this trade-off is real |
| Consensus makes answers slow | Start with 5 candidates; measure; drop to 3 for reads if needed |
| SQLite-only limits the claim | Addressed 15 Nov: MySQL is now the target engine (§4.5b). PostgreSQL remains a stretch goal |
| The model is weaker on MySQL than on SQLite (added 15 Nov) | Training data is SQLite and small models are weaker on other dialects (HarnessSQL). Phase 1 measures MySQL-direct against SQLite-then-transpile on the same items and keeps the better one; the engine comparison is reported |
| MySQL grants do not match the SQLite authorizer's guarantees (added 15 Nov) | Tested in phase 0 slice 0.4 before phase 2 depends on it; any gap found is closed in the gate or reported as a limit |
| Benchmark numbers are not comparable to published ones | Use the official Spider evaluation for the secondary number and report the own-set number as primary |

## 10. What is new here

A prior-art search on 15 November narrowed these claims. Each building block exists somewhere: dry-run previews of writes (pg-dry-run and several products), clarifying when candidate read queries diverge (AIR, 2026), offering candidate updates to the user (Kaplan and Davidson, 1981), and rule-based SQL explanations. The contribution is the combination, measured, on a small local model:

1. A natural-language write path with dry run, effect diff and undo, driven by a small fine-tuned local model and evaluated on a test set. No evaluated system of this kind was found.
2. Extending divergence-based clarification from read queries to write statements, comparing candidates by the rows they would change. Not found in the searches.
3. Confirmation text for a write built by code from the parsed statement plus the dry-run diff. Not found as a combination.
4. A filtered, execution-verified training set for write statements.
5. An honest evaluation: hand-verified items, state checks, a penalty for confident wrong answers, and a safety attack suite.

## 11. Decisions I need from you

**Answered 15 Nov** (full record in BUILD_STATE.md, not published): 1. 8+ weeks, no special course rules. 2. Solo. 3. MySQL is the target; SQLite kept for training and Spider (see §2, §4.5b). 4. Three sample databases. 5. About 200 items, verified by the user (changed 20 Nov: an independent agent review counts instead; see §7 "Who checks"). 6. Local teacher only (Qwen2.5-Coder-14B).

1. **Deadline and course rules:** how many weeks, and is there a required model size, dataset, or report format?
2. **Team:** solo or group?
3. **Target database:** is SQLite acceptable for the main result, or does the course expect MySQL or PostgreSQL?
4. **Demo data:** do you have a real database you want it to work on, or should I build three sample ones?
5. **Test set checking:** are you able to verify about 200 test items by hand, or should the set be smaller?
6. **Teacher model:** may a hosted model be used to generate training questions, or must everything stay local?
