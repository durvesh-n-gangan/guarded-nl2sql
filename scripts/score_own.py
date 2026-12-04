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

Sealed test set (PLAN.md §7, slices 4.11 and 4.12): `--items sealed` scores
eval/items/sealed_v1.jsonl into runs/sealed/<run>/, once per model (a second run is refused;
no --limit). The leak check covers every training set (data/final, final_v2, final_v3), and
every message names item ids only, never item text.
`--items sealed --gold` is the dry run before any model sees the set: each item's gold is the
answer, scored through the same path (cross-engine gold check, SQLite, MySQL transpile); every
item must come out correct. It prints counts and failing ids only.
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
    EXPORTS,
    GENERATION,
    REPO,
    base_files,
    base_model,
    checkpoints,
    export_inputs,
    generate,
    load_checkpoint,
    scored_on,
    sha256,
    trained_on,
)
from score_spider import TUNED, chosen_step

from nl2sql import sample_dbs
from nl2sql.constrained import for_database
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
from nl2sql.evaluation.sealed_check import gold_answer, gold_problems, load_quietly
from nl2sql.mysql_setup import connect, load_env
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_prompt

ITEMS = REPO / "eval" / "items" / "own_v1.jsonl"
OUT = REPO / "runs" / "own"
SEALED_ITEMS = REPO / "eval" / "items" / "sealed_v1.jsonl"
SEALED_OUT = REPO / "runs" / "sealed"
SEALED_FINALS = ("final", "final_v2", "final_v3")  # every split an adapter was exported from
SCORING_CODE = (
    "scripts/score_own.py", "src/nl2sql/evaluation/runner.py",
    "src/nl2sql/evaluation/mysql_scoring.py", "src/nl2sql/evaluation/state.py",
    "src/nl2sql/evaluation/items.py", "src/nl2sql/evaluation/outcomes.py",
    "src/nl2sql/executor/mysql_exec.py", "src/nl2sql/executor/mysql_apply.py",
    "src/nl2sql/sample_dbs.py", "src/nl2sql/train/prompt.py", "src/nl2sql/gate.py",
    "src/nl2sql/mysql_setup.py", "src/nl2sql/data/schema_text.py",
    "src/nl2sql/executor/sqlite_read.py", "src/nl2sql/executor/sqlite_scratch.py",
    "src/nl2sql/executor/sqlite_auth.py", "src/nl2sql/executor/db_state.py",
    "src/nl2sql/executor/tiers.py", "src/nl2sql/data/split.py", "src/nl2sql/sealed_dbs.py",
    "src/nl2sql/evaluation/sealed_check.py",
)  # fmt: skip
FINAL = REPO / "data" / "final"  # the split the Kaggle and Mac adapters were exported from
SKIP_KEYS = ("base_files", "adapter_sha256", "items_sha256", "prompt_version",
             "system_prompt_sha256", "generation", "code_files", "versions", "export")  # fmt: skip


def mysql_version(env: dict[str, str]) -> str:
    con = connect("admin", env)
    try:
        with con.cursor() as cur:
            cur.execute("select version()")
            return str(cur.fetchone()[0])
    finally:
        con.close()


def cross_engine_gold_check(
    items: list[TestItem], dbs: dict[str, Path], mysql: MySQLScorer, *, quiet: bool = False
) -> int:
    """Every gold runs on MySQL; every read gold gives the same result on both engines.
    `quiet` (sealed set): a failure names the item id and the error type only."""
    checked = 0
    for item in items:
        if quiet:
            try:
                checked += cross_engine_gold_check([item], dbs, mysql)
            except SystemExit:
                raise SystemExit(f"{item.id}: gold differs between SQLite and MySQL") from None
            except Exception as exc:  # noqa: BLE001 - the message may quote the gold
                raise SystemExit(f"{item.id}: gold check failed ({type(exc).__name__})") from None
            continue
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


def leak_check_items(items: list[TestItem], *, sealed: bool = False) -> dict[str, Any]:
    """The phase 3 leak check (nl2sql.data.split.leak_check, same thresholds) of every
    training and validation example the adapters were exported from against these items.
    `sealed`: every training split, the items' own databases, and reasons without text."""
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.schema_text import read_schema
    from nl2sql.data.split import leak_check

    finals = [REPO / "data" / f for f in SEALED_FINALS] if sealed else [FINAL]
    files = [d / n for d in finals for n in ("train.jsonl", "val.jsonl")]
    if missing := [str(f.relative_to(REPO)) for f in files if not f.exists()]:
        raise SystemExit(f"leak check: training files missing: {missing}")
    item_dbs = {i.db for i in items} if sealed else set(sample_dbs.DATABASES)
    examples = [e for f in files for e in load_jsonl(f)]
    dev = json.loads((REPO / "data/raw/spider/spider_data/dev.json").read_text())
    tables: dict[str, set[str]] = {}
    for e in examples:
        if e.db_id not in tables:
            tables[e.db_id] = {t.name.lower() for t in read_schema(REPO / "data" / e.db_path)}
    _, leaks, report = leak_check(
        examples, dev_dbs={r["db_id"] for r in dev}, dev_questions={r["question"] for r in dev},
        own_questions=[i.question for i in items], own_dbs=item_dbs,
        own_tables={t.name.lower() for n in item_dbs for t in sample_dbs.spec(n).tables},
        table_sets=tables,
    )  # fmt: skip
    examples = [d.reason.split(" (")[0] if sealed else d.reason for d in leaks[:5]]
    return {"files": {str(f.relative_to(REPO)): sha256(f) for f in files}, **report,
            "leaks": len(leaks), "examples": examples}  # fmt: skip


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


def gold_dry_run(items: list[TestItem], env: dict[str, str]) -> int:
    """Score every sealed item's gold as the answer through the real path; all must be
    correct. Prints counts and failing ids only (the items stay unread by this session)."""
    failing: dict[str, set[str]] = {}
    counts: dict[str, Counter[str]] = {"sqlite": Counter(), "mysql": Counter()}
    with tempfile.TemporaryDirectory(prefix="nl2sql-sealed-gold-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        with MySQLScorer(env, {i.db for i in items}) as mysql:
            checked = cross_engine_gold_check(items, dbs, mysql, quiet=True)
            for item in items:
                answer = gold_answer(item)
                for engine in ("sqlite", "mysql"):
                    try:
                        scored = (score_item(item, answer, dbs[item.db]) if engine == "sqlite"
                                  else score_item_mysql(item, answer, mysql))  # fmt: skip
                        outcome = scored[0].outcome
                    except Exception as exc:  # noqa: BLE001 - the message may quote the gold
                        outcome = f"error ({type(exc).__name__})"
                    counts[engine][outcome] += 1
                    if outcome != "correct":
                        failing.setdefault(item.id, set()).add(f"{engine}: {outcome}")
    print(f"gold checked on both engines: {checked}")
    for engine, c in counts.items():
        print(f"gold as the answer [{engine}]: {dict(c)} of {len(items)}")
    for item_id, why in sorted(failing.items()):
        print(f"  {item_id}: {', '.join(sorted(why))}")
    print("RESULT: " + ("ok" if not failing else f"{len(failing)} item(s) not correct"))
    return 1 if failing else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", choices=[*TUNED, *BASES, *EXPORTS])
    parser.add_argument("--items", choices=["dev", "sealed"], default="dev",
                        help="dev: eval/items/own_v1.jsonl (default); sealed: "
                        "eval/items/sealed_v1.jsonl, scored once per model")  # fmt: skip
    parser.add_argument(
        "--gold",
        action="store_true",
        help="with --items sealed: score gold as the answer (dry run)",
    )
    parser.add_argument("--limit", type=int, help="smoke test: first N items")
    parser.add_argument("--constrained", action="store_true",
                        help="schema-constrained decoding (slice 9.4), into constrained/; the "
                        "sealed set is scored once in this configuration too")  # fmt: skip
    parser.add_argument("--repeat", action="store_true",
                        help="score again into runs/own/repeat/<run>, to check that greedy "
                        "answers repeat (compare answers_sha256)")  # fmt: skip
    args = parser.parse_args()
    sealed = args.items == "sealed"
    if args.gold != (args.run is None):
        parser.error("give exactly one of --run and --gold")
    if args.gold and not sealed:
        parser.error("--gold is the sealed set's dry run: add --items sealed")
    if sealed and args.run in EXPORTS:  # dev set and Spider dev only (slice 9.7 plan)
        parser.error("the exported GGUF runs are not scored on the sealed set")
    if sealed and (args.limit or args.repeat):
        parser.error("the sealed set is scored once per model, whole: no --limit or --repeat")
    items_path = SEALED_ITEMS if sealed else ITEMS
    if sealed:  # every message names ids, line numbers and fixed words only
        loaded, error = load_quietly(items_path)
        if loaded is None:
            raise SystemExit(f"sealed items: load failed at {error}")
        items = loaded
        if bad := gold_problems(items):
            raise SystemExit(f"sealed items: gold problems in {sorted(bad.items())}")
    else:
        items = load_items(items_path)
        validate_gold(items)
    items_sha = sha256(items_path)
    if args.limit:
        items = items[: args.limit]
    env = load_env()
    # the memory guard stops a run with SIGTERM: exit normally so every scratch database is
    # dropped, and drop any left by a run killed harder (security review, 4.6)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if stale := drop_stale_eval_databases(env):
        print(f"dropped {len(stale)} scratch database(s) left by an earlier run")
    if args.gold:
        return gold_dry_run(items, env)
    run = args.run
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
        "trained_on": trained_on(run), "scored_on": scored_on(run),
        "export": export_inputs(run),  # None except for exported GGUF runs (slice 9.7)
        "items": str(items_path.relative_to(REPO)), "items_sha256": items_sha,
        "n_items": len(items),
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
    if args.constrained:
        inputs["decoding"] = "schema-constrained (nl2sql.constrained, slice 9.4)"
        inputs["code_files"]["src/nl2sql/constrained.py"] = sha256(
            REPO / "src" / "nl2sql" / "constrained.py"
        )
    if sealed:
        inputs["sealed_dbs"] = "eval/items/sealed_dbs.json"
        inputs["sealed_dbs_sha256"] = sha256(REPO / "eval" / "items" / "sealed_dbs.json")
    inputs["leak_check"] = leak_check_items(items, sealed=sealed)
    if inputs["leak_check"]["leaks"] and not args.limit:
        raise SystemExit(f"training data leaks into the test items: {inputs['leak_check']}")
    root = SEALED_OUT if sealed else OUT
    out = root / ("smoke" if args.limit else "repeat" if args.repeat else "") / run
    if args.constrained:
        out = root / "constrained" / ("smoke" if args.limit else "") / run
    record = out / f"step-{step}.json"
    if record.exists():
        if sealed:
            raise SystemExit(f"{run}: already scored on the sealed set; it is scored once")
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
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        with MySQLScorer(env, {i.db for i in items}) as mysql:
            inputs["gold_checked_on_both_engines"] = cross_engine_gold_check(
                items, dbs, mysql, quiet=sealed
            )
            model, tokenizer, adapter = load_checkpoint(run, step, weights)
            for item in items:
                try:
                    system, user = build_prompt(dbs[item.db], item.question)
                    t0 = time.time()
                    constraint = for_database(dbs[item.db]) if args.constrained else None
                    text, finish = generate(
                        model, tokenizer, [{"role": "system", "content": system},
                                           {"role": "user", "content": user}], constraint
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
                        detail = {k: v for k, v in extra.items() if k != "raw"}
                        row[engine] = {"outcome": outcome.outcome,
                                       "kind": outcome.predicted_kind, **detail}  # fmt: skip
                    rows.append(row)
                except Exception as exc:
                    if not sealed:
                        raise
                    # the message may quote the question, the gold or the answer
                    raise SystemExit(f"{item.id}: scoring failed ({type(exc).__name__})") from None
    if sha256(items_path) != items_sha:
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
