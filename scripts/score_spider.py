"""Spider dev execution accuracy for the untuned bases and the chosen fine-tuned checkpoints
(phase 4, public comparison; see src/nl2sql/train/spider_eval.py for what is measured).

    uv run python scripts/score_spider.py --run base-3b            # one model, all 1,034
    uv run python scripts/score_spider.py --run mlx-3b --limit 20  # smoke test
    uv run python scripts/score_spider.py --run kaggle-7b-r3 --context schema  # phase 5 ablation
    scripts/score_spider.sh runs/spider-<stamp>.log                # all, memory-guarded

Generation, model loading and adapter conversion are shared with scripts/score_heldout.py, so
the two scores differ only in the questions. Every query runs through the executor. Records:
runs/spider_dev/<run>/step-<N>.json (summary + inputs) and .jsonl (every answer); a context
other than ``full`` (src/nl2sql/data/context.py) writes to runs/spider_dev/<run>/context-<name>/.
``full`` is the deployed prompt-v2, so the phase 4 records are the ``full`` rows.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
from importlib.metadata import version
from typing import Any

from prompt_check import prompts_sha256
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
    score_checkpoint,
    scored_on,
    sha256,
    trained_on,
)

from nl2sql.data.context import CONFIGS, config_named
from nl2sql.evaluation.manifest import git_state
from nl2sql.train.heldout import HeldoutItem, score_answer
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT
from nl2sql.train.spider_eval import lenient_sql, load_spider_dev, split_runnable

ROOT = REPO / "data"
SPIDER = "raw/spider/spider_data"
OUT = REPO / "runs" / "spider_dev"
TUNED = (
    "kaggle-7b",
    "mlx-3b",
    "mlx-1.5b-lr1e-04",
    "kaggle-1.5b",
    "mlx-3b-r2",
    "mlx-3b-r3",
    "mlx-1.5b-r3-lr1e-04",
    "kaggle-7b-r3",
    "kaggle-7b-r3-dpo",
)  # mlx-1.5b (2e-4) is broken; -dpo: slice 9.3
SKIP_KEYS = ("base_files", "adapter_sha256", "dev_json_sha256", "spider_db_sha256",
             "questions", "generation", "code_files", "versions", "context",
             "prompts_sha256", "export")  # fmt: skip


def db_hashes(items: list[HeldoutItem]) -> dict[str, str]:
    """Every file in each database's folder, so a -wal, -shm or -journal file appearing, or
    any change to the database, is caught (security review, 19 Nov)."""
    folders = sorted({(ROOT / i.db_path).parent for i in items})
    return {str(f.relative_to(ROOT) / x.name): sha256(x)
            for f in folders for x in sorted(f.iterdir()) if x.is_file()}  # fmt: skip


def chosen_step(run: str) -> int:
    """0 for an untuned base; otherwise the step chosen on the held-out set (slice 4.3)."""
    if run in BASES:
        return 0
    if run in EXPORTS:  # the source run's chosen step, merged into the export
        return EXPORTS[run][1]
    choice = json.loads((REPO / "runs" / "heldout" / run / "choice.json").read_text())
    return int(choice["chosen_step"])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", choices=[*TUNED, *BASES, *EXPORTS], required=True)
    parser.add_argument("--limit", type=int, help="smoke test: first N questions")
    parser.add_argument("--context", choices=list(CONFIGS), default="full",
                        help="prompt context configuration (phase 5 ablations)")  # fmt: skip
    parser.add_argument(
        "--constrained",
        action="store_true",
        help="schema-constrained decoding (slice 9.4), into constrained/",
    )
    args = parser.parse_args()
    run = args.run
    dev = ROOT / SPIDER / "dev.json"
    context = config_named(args.context)
    every = load_spider_dev(dev, ROOT, f"{SPIDER}/database", context=args.context)
    dbs = db_hashes(every)  # before any query runs, the gold ones included

    def verify() -> None:
        if db_hashes(every) != dbs:
            raise SystemExit("a Spider dev database changed during scoring")

    items, broken = split_runnable(every, ROOT)
    verify()
    if args.limit:
        items = items[: args.limit]
    base, revision = base_model(run)
    found, _ = checkpoints(run)
    step = chosen_step(run)
    weights = found[step]
    commit, dirty = git_state(REPO)
    code = (*CODE, "src/nl2sql/train/spider_eval.py", "scripts/score_spider.py",
            "src/nl2sql/train/prompt.py", "src/nl2sql/data/schema_text.py",
            "src/nl2sql/data/context.py", "src/nl2sql/data/value_match.py",
            "src/nl2sql/data/fk_infer.py", "src/nl2sql/data/example_memory.py",
            "src/nl2sql/data/key_store.py")  # fmt: skip
    inputs: dict[str, Any] = {
        "base_model": str(base.relative_to(REPO)), "base_revision": revision,
        "base_files": base_files(base),
        "adapter": None if weights is None else str(weights.relative_to(REPO)),
        "adapter_sha256": None if weights is None else sha256(weights),
        "step_chosen_on": "held-out set (runs/heldout/<run>/choice.json)",
        "dev_json_sha256": sha256(dev), "spider_db_sha256": dbs, "questions": len(items),
        "prompts_sha256": prompts_sha256(every),
        "dev_questions": len(every), "context": context.as_record(),
        "trained_on": trained_on(run), "scored_on": scored_on(run),
        "export": export_inputs(run),  # None except for exported GGUF runs (slice 9.7)
        "gold_not_runnable": broken, "prompt_version": PROMPT_VERSION,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "generation": GENERATION, "code_commit": commit, "code_dirty": dirty,
        "code_files": {f: sha256(REPO / f) for f in code},
        "versions": {p: version(p) for p in ("mlx", "mlx-lm", "transformers")}
        | {"python": platform.python_version()},
        "measure": "execution accuracy through this project's executor (not the official "
        "Spider evaluator)",
    }  # fmt: skip
    out = OUT / run if not args.limit else OUT / "smoke" / run
    if args.context != "full":
        out = out / f"context-{args.context}"
    if args.constrained:
        out = out / "constrained"
        inputs["decoding"] = "schema-constrained (nl2sql.constrained, slice 9.4)"
        inputs["code_files"]["src/nl2sql/constrained.py"] = sha256(
            REPO / "src" / "nl2sql" / "constrained.py"
        )
    record = out / f"step-{step}.json"
    if record.exists():
        old = json.loads(record.read_text())
        if "context" not in old["inputs"] and not args.limit:
            raise SystemExit(f"{record}: a phase 4 record (the full context); not overwritten")
        if "lenient" in old and all(old["inputs"].get(k) == inputs[k] for k in SKIP_KEYS):
            print(f"{run}: already scored")
            return 0
    constraint_for = None
    if args.constrained:
        from nl2sql.constrained import for_database

        def constraint_for(item: Any) -> Any:
            return for_database(ROOT / item.db_path)

    s = score_checkpoint(run, step, weights, items, {"inputs": inputs}, {}, out, ROOT, verify,
                         constraint_for)  # fmt: skip
    answers = out / f"step-{step}.jsonl"
    rows = [json.loads(line) for line in answers.read_text().splitlines()]
    by_id = {i.id: i for i in items}
    lenient_correct = unrecovered = 0
    for row in rows:
        if row["outcome"] == "correct":
            lenient_correct += 1
        elif row["outcome"] == "contract" and (fixed := lenient_sql(row["output"])):
            v = score_answer(by_id[row["id"]], fixed, ROOT)
            row["lenient_outcome"] = v.outcome
            lenient_correct += v.correct
        elif row["outcome"] == "contract":
            unrecovered += 1
    verify()
    answers.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s["answers_sha256"] = sha256(answers)
    s["execution_accuracy"] = round(100 * s["correct"] / s["total"], 1)
    s["of"] = f"{s['correct']} of {s['total']} runnable dev questions ({len(every)} in dev)"
    s["lenient"] = {"correct": lenient_correct, "total": len(rows),
                    "execution_accuracy": round(100 * lenient_correct / len(rows), 1),
                    "contract_answers_not_recovered": unrecovered,
                    "rule": "answers outside the contract re-read by spider_eval.lenient_sql "
                    "(bare or fenced SELECT/WITH), still run through the executor"}  # fmt: skip
    record.write_text(json.dumps(s, indent=2))
    print(f"{run} step {step}: {s['correct']}/{s['total']} = {s['execution_accuracy']}% "
          f"(lenient {s['lenient']['execution_accuracy']}%); "
          f"contract {s['outcomes']['contract']}; {s['seconds']} s", flush=True)  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
