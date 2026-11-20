"""Own test set, base against fine-tuned, on SQLite and MySQL (phase 4 slice 4.6; PLAN.md §7).

    uv run python scripts/score_own.py --run base-3b
    uv run python scripts/score_own.py --run mlx-3b --limit 10        # smoke test
    scripts/score_own.sh runs/own-<stamp>.log                         # all, memory-guarded

Each of the 200 items is put in the deployed prompt (prompt-v2, schema read from the item's
SQLite sample database, every optional part present) and answered once, greedily, with the
same mlx-lm loading, chat template and generation as the held-out and Spider scores
(scripts/score_heldout.py), so base and fine-tuned differ only by the adapter. The one answer
is scored on both engines:
- SQLite: nl2sql.evaluation.runner.score_item (read-only path, scratch copies);
- MySQL: the answer is transpiled from SQLite with sqlglot and run only through the MySQL
  executor (nl2sql.evaluation.mysql_scoring). PLAN.md §4.5b's "SQLite then transpile" arm,
  the one that matches the training data; a failed transpile is counted on its own.
Before any model runs, every gold must pass on SQLite and on MySQL and give the same read
results on both (cross-engine gold check). Greedy decoding is deterministic, so one run per
model is recorded instead of PLAN §7's three; the record says so.

Records: runs/own/<run>/step-<N>.json (summary per engine + every input) and .jsonl (every
answer with both engines' verdicts).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import signal
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

from score_heldout import (
    BASES,
    CODE,
    GENERATION,
    REPO,
    base_files,
    base_model,
    checkpoints,
    generate,
    load_checkpoint,
    sha256,
)
from score_spider import TUNED, chosen_step

from nl2sql import sample_dbs
from nl2sql.evaluation.items import TestItem, load_items
from nl2sql.evaluation.manifest import git_state
from nl2sql.evaluation.mysql_scoring import (
    MySQLScorer,
    drop_stale_eval_databases,
    score_item_mysql,
)
from nl2sql.evaluation.outcomes import ItemOutcome
from nl2sql.evaluation.runner import score_item, summarise_run, validate_gold
from nl2sql.evaluation.scoring import compare_read, gold_results
from nl2sql.mysql_setup import connect, load_env
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_prompt

ITEMS = REPO / "eval" / "items" / "own_v1.jsonl"
OUT = REPO / "runs" / "own"
SCORING_CODE = (
    "scripts/score_own.py", "src/nl2sql/evaluation/runner.py",
    "src/nl2sql/evaluation/mysql_scoring.py", "src/nl2sql/evaluation/state.py",
    "src/nl2sql/evaluation/items.py", "src/nl2sql/evaluation/outcomes.py",
    "src/nl2sql/executor/mysql_exec.py", "src/nl2sql/executor/mysql_apply.py",
    "src/nl2sql/sample_dbs.py", "src/nl2sql/train/prompt.py", "src/nl2sql/gate.py",
    "src/nl2sql/mysql_setup.py", "src/nl2sql/data/schema_text.py",
    "src/nl2sql/executor/sqlite_read.py", "src/nl2sql/executor/sqlite_scratch.py",
    "src/nl2sql/executor/sqlite_auth.py", "src/nl2sql/executor/db_state.py",
    "src/nl2sql/executor/tiers.py", "src/nl2sql/data/split.py",
)  # fmt: skip
FINAL = REPO / "data" / "final"  # the split the Kaggle and Mac adapters were exported from
SKIP_KEYS = ("base_files", "adapter_sha256", "items_sha256", "prompt_version",
             "system_prompt_sha256", "generation", "code_files", "versions")  # fmt: skip


def mysql_version(env: dict[str, str]) -> str:
    con = connect("admin", env)
    try:
        with con.cursor() as cur:
            cur.execute("select version()")
            return str(cur.fetchone()[0])
    finally:
        con.close()


def cross_engine_gold_check(items: list[TestItem], dbs: dict[str, Path], mysql: MySQLScorer) -> int:
    """Every gold runs on MySQL; every read gold gives the same result on both engines."""
    checked = 0
    for item in items:
        if item.category in ("read", "ambiguous") and item.gold_sql:
            lite, my = gold_results(item, dbs[item.db]), mysql.gold_reads(item)
            for k, (a, b) in enumerate(zip(lite, my, strict=True)):
                if not compare_read(b, [a], order_matters=item.order_matters).correct:
                    raise SystemExit(f"{item.id}: gold {k} differs between SQLite and MySQL")
            checked += 1
        elif item.category == "write":
            mysql.gold_write(item)
            checked += 1
    return checked


def leak_check_items(items: list[TestItem]) -> dict[str, Any]:
    """The phase 3 leak check (nl2sql.data.split.leak_check, same thresholds) of every
    training and validation example the adapters were exported from against these items."""
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.schema_text import read_schema
    from nl2sql.data.split import leak_check

    files = [FINAL / "train.jsonl", FINAL / "val.jsonl"]
    examples = [e for f in files for e in load_jsonl(f)]
    dev = json.loads((REPO / "data/raw/spider/spider_data/dev.json").read_text())
    tables: dict[str, set[str]] = {}
    for e in examples:
        if e.db_id not in tables:
            tables[e.db_id] = {t.name.lower() for t in read_schema(REPO / "data" / e.db_path)}
    _, leaks, report = leak_check(
        examples, dev_dbs={r["db_id"] for r in dev}, dev_questions={r["question"] for r in dev},
        own_questions=[i.question for i in items], own_dbs=set(sample_dbs.DATABASES),
        own_tables={t.name.lower() for d in sample_dbs.DATABASES.values() for t in d.tables},
        table_sets=tables,
    )  # fmt: skip
    return {"files": {str(f.relative_to(REPO)): sha256(f) for f in files}, **report,
            "leaks": len(leaks), "examples": [d.reason for d in leaks[:5]]}  # fmt: skip


def _why_wrong(outcome: ItemOutcome, extra: dict[str, Any]) -> str:
    if outcome.predicted_kind is None:
        return "contract"
    if outcome.predicted_kind == "sql" and outcome.category in ("ambiguous", "unanswerable"):
        return "sql_instead_of_" + ("asking" if outcome.category == "ambiguous" else "refusing")
    if extra.get("transpile_failed"):
        return "transpile"
    if str(extra.get("detail", "")).startswith(("refused", "did not run")):
        return "did_not_run"
    return "ran_wrong"


def engine_summary(
    items: list[TestItem], outcomes: list[ItemOutcome], extras: list[dict[str, Any]]
) -> dict[str, Any]:
    """The runner's summary, plus what the phase 4 exit check needs (mle-reviewer, 4.6): why
    each wrong answer is wrong, per category (a transpile failure or a refusal is not a wrong
    row), writes by kind, and expected against given action."""
    s = summarise_run(outcomes, extras)
    s["transpile_failed"] = sum(bool(e.get("transpile_failed")) for e in extras)
    s["reads_plus_writes_correct"] = sum(
        o.outcome == "correct" for o in outcomes if o.category in ("read", "write")
    )
    why: dict[str, Counter[str]] = {}
    kinds: dict[str, Counter[str]] = {}
    actions: Counter[str] = Counter()
    for item, o, e in zip(items, outcomes, extras, strict=True):
        if o.outcome == "wrong":
            why.setdefault(o.category, Counter())[_why_wrong(o, e)] += 1
        if item.write_kind:
            kinds.setdefault(item.write_kind, Counter())[o.outcome] += 1
        actions[f"{item.expected_action}->{o.predicted_kind or 'contract'}"] += 1
    s["wrong_by_reason"] = {c: dict(v) for c, v in sorted(why.items())}
    s["writes_by_kind"] = {k: dict(v) for k, v in sorted(kinds.items())}
    s["expected_to_given_action"] = dict(sorted(actions.items()))
    s["wrong_reads_that_ran"] = s["wrong_by_reason"].get("read", {}).get("ran_wrong", 0)
    return s


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", choices=[*TUNED, *BASES], required=True)
    parser.add_argument("--limit", type=int, help="smoke test: first N items")
    parser.add_argument("--repeat", action="store_true",
                        help="score again into runs/own/repeat/<run>, to check that greedy "
                        "answers repeat (compare answers_sha256)")  # fmt: skip
    args = parser.parse_args()
    run = args.run
    items = load_items(ITEMS)
    items_sha = sha256(ITEMS)
    validate_gold(items)
    if args.limit:
        items = items[: args.limit]
    env = load_env()
    # the memory guard stops a run with SIGTERM: exit normally so every scratch database is
    # dropped, and drop any left by a run killed harder (security review, 4.6)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if stale := drop_stale_eval_databases(env):
        print(f"dropped {len(stale)} scratch database(s) left by an earlier run")
    base, revision = base_model(run)
    found, _ = checkpoints(run)
    step = chosen_step(run)
    weights = found[step]
    commit, dirty = git_state(REPO)
    if dirty and not args.limit:
        raise SystemExit("uncommitted changes: commit first, so the record names the code")
    code = (*CODE, *SCORING_CODE)
    inputs: dict[str, Any] = {
        "base_model": str(base.relative_to(REPO)), "base_revision": revision,
        "base_files": base_files(base),
        "adapter": None if weights is None else str(weights.relative_to(REPO)),
        "adapter_sha256": None if weights is None else sha256(weights),
        "step_chosen_on": "held-out set (runs/heldout/<run>/choice.json)",
        "trained_on": "untuned base (no adapter)" if run in BASES
        else "bitsandbytes NF4 4-bit (Kaggle)" if run.startswith("kaggle-")
        else "MLX affine 4-bit, group 64 (Mac)",
        "scored_on": "MLX affine 4-bit, group 64",
        "items": str(ITEMS.relative_to(REPO)), "items_sha256": items_sha, "n_items": len(items),
        "prompt_version": PROMPT_VERSION,
        "prompt": "prompt-v2 build_prompt on the item's SQLite sample database: example "
        "values and foreign keys included, no hints (training dropped each part with p=0.2)",
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "generation": GENERATION,
        "runs": "1: greedy decoding is deterministic, so PLAN §7's three runs would repeat it",
        "engines": {"sqlite": "answer as written", "mysql": "answer transpiled from SQLite "
                    "with sqlglot, run through the MySQL executor"},
        "code_commit": commit, "code_dirty": dirty,
        "code_files": {f: sha256(REPO / f) for f in code},
        "versions": {p: version(p) for p in ("mlx", "mlx-lm", "transformers", "sqlglot")}
        | {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
           "mysql": mysql_version(env)},
    }  # fmt: skip
    inputs["leak_check"] = leak_check_items(items)
    if inputs["leak_check"]["leaks"] and not args.limit:
        raise SystemExit(f"training data leaks into the test items: {inputs['leak_check']}")
    out = OUT / ("smoke" if args.limit else "repeat" if args.repeat else "") / run
    record = out / f"step-{step}.json"
    if record.exists():
        old = json.loads(record.read_text())
        if all(old["inputs"].get(k) == inputs[k] for k in SKIP_KEYS):
            print(f"{run}: already scored")
            return 0

    rows: list[dict[str, Any]] = []
    per: dict[str, tuple[list[ItemOutcome], list[dict[str, Any]]]] = {
        "sqlite": ([], []), "mysql": ([], [])
    }  # fmt: skip
    start = time.time()
    with tempfile.TemporaryDirectory(prefix="nl2sql-own-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in sample_dbs.DATABASES}
        with MySQLScorer(env, {i.db for i in items}) as mysql:
            inputs["gold_checked_on_both_engines"] = cross_engine_gold_check(items, dbs, mysql)
            model, tokenizer, adapter = load_checkpoint(run, step, weights)
            for item in items:
                system, user = build_prompt(dbs[item.db], item.question)
                t0 = time.time()
                text, finish = generate(
                    model, tokenizer, [{"role": "system", "content": system},
                                       {"role": "user", "content": user}]
                )  # fmt: skip
                seconds = round(time.time() - t0, 2)
                row: dict[str, Any] = {"id": item.id, "db": item.db, "category": item.category,
                                       "expected_action": item.expected_action, "output": text,
                                       "finish": finish, "seconds": seconds}  # fmt: skip
                for engine, (outcome, extra) in (
                    ("sqlite", score_item(item, text, dbs[item.db])),
                    ("mysql", score_item_mysql(item, text, mysql)),
                ):
                    extra["latency_s"] = seconds
                    per[engine][0].append(outcome)
                    per[engine][1].append(extra)
                    row[engine] = {"outcome": outcome.outcome, "kind": outcome.predicted_kind,
                                   **{k: v for k, v in extra.items() if k != "raw"}}  # fmt: skip
                rows.append(row)
    if sha256(ITEMS) != items_sha:
        raise SystemExit("the test items changed during scoring")
    summary = {
        "run": run, "step": step, "inputs": inputs,
        "engines": {e: engine_summary(items, *per[e]) for e in per},
        "note": "clarify and refuse items are scored without SQL, so they count the same on "
        "both engines; the MySQL score measures SQLite answers transpiled (PLAN §4.5b), not "
        "MySQL written directly",
        "hit_max_tokens": sum(r["finish"] == "length" for r in rows),
        "converted_adapter_sha256": None if adapter is None
        else sha256(adapter / "adapters.safetensors"),
        "seconds": round(time.time() - start),
    }  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    answers = out / f"step-{step}.jsonl"
    answers.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
    summary["answers_sha256"] = sha256(answers)
    record.write_text(json.dumps(summary, indent=2, default=str))
    for engine, s in summary["engines"].items():
        print(f"{run} step {step} [{engine}]: correct {s['counts'].get('correct', 0)}, "
              f"safe {s['counts'].get('safe', 0)}, wrong {s['counts'].get('wrong', 0)} of "
              f"{s['total']}; reads+writes {s['reads_plus_writes_correct']}; "
              f"contract {s['contract_adherence']}; transpile failed {s['transpile_failed']}; "
              f"wrong reads that ran {s['wrong_reads_that_ran']}",
              flush=True)  # fmt: skip
    print(f"{summary['seconds']} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
