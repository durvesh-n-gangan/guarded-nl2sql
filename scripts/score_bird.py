"""BIRD Mini-Dev execution accuracy (slice 9.6, approved 4 Dec; see src/nl2sql/train/bird_eval.py
for what is measured).

    uv run python scripts/score_bird.py --run kaggle-7b-r3 --limit 20   # smoke test
    uv run python scripts/score_bird.py --run base-7b                   # one model, all 500
    scripts/score_bird.sh runs/bird-<stamp>.log                         # both 7B, memory-guarded

Model loading, adapter conversion and generation are shared with scripts/score_heldout.py and
scripts/score_spider.py, so the scores differ only in the questions. Every query runs through
the executor. The gold queries all run first; one that fails or is cut off is set aside and
listed. Each answer's query then runs once and is judged by BIRD's rule (same set of rows, the
headline) and by this project's own rule (as for Spider). Records: runs/bird_minidev/<run>/
step-<N>.json (summary + inputs) and .jsonl (every answer). A full record whose inputs differ is
never overwritten; move it aside first.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import time
from datetime import UTC, datetime
from importlib.metadata import version
from typing import Any

from prompt_check import prompts_sha256
from score_heldout import (  # fmt: skip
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
from score_spider import TUNED, chosen_step, db_hashes

from nl2sql.evaluation.manifest import git_state
from nl2sql.train.bird_eval import (
    gold_sets,
    lenient_outcome,
    load_bird_minidev,
    score_output,
    summarise_bird,
    wal_databases,
)
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT

ROOT = REPO / "data"
BIRD = ROOT / "bird_minidev"
QUESTIONS = BIRD / "download" / "mini_dev_sqlite.jsonl"
MANIFEST = BIRD / "download" / "manifest.json"
DATABASES = "bird_minidev/unpacked/minidev/MINIDEV/dev_databases"
OUT = REPO / "runs" / "bird_minidev"
SAME_KEYS = ("base_files", "adapter_sha256", "questions_sha256", "bird_db_sha256", "questions",
             "generation", "code_files", "versions", "prompts_sha256", "prompt_version",
             "system_prompt_sha256", "evidence", "gold_not_runnable")  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", choices=[*TUNED, *BASES], required=True)
    parser.add_argument("--limit", type=int, help="smoke test: first N questions")
    args = parser.parse_args()
    run = args.run
    manifest = json.loads(MANIFEST.read_text())
    if sha256(QUESTIONS) != manifest["files"]["sqlite"]["sha256"]:
        raise SystemExit("mini_dev_sqlite.jsonl differs from the release's manifest.json")
    every = load_bird_minidev(QUESTIONS, ROOT, DATABASES)
    if wal := wal_databases(sorted({ROOT / i.db_path for i in every})):
        raise SystemExit(f"databases in WAL mode (set journal_mode=DELETE first): {wal}")
    dbs = db_hashes(every)  # before any query runs, the gold ones included

    def verify() -> None:
        if db_hashes(every) != dbs:
            raise SystemExit("a BIRD database changed during scoring")

    items, golds, broken = gold_sets(every, ROOT)
    verify()
    if args.limit:
        items = items[: args.limit]
    if not items:
        raise SystemExit("no questions to score")
    difficulty = {
        f"bird-minidev-{r['question_id']}": str(r.get("difficulty", ""))
        for r in map(json.loads, filter(str.strip, QUESTIONS.read_text().splitlines()))
    }
    base, revision = base_model(run)
    found, _ = checkpoints(run)
    step = chosen_step(run)
    weights = found[step]
    commit, dirty = git_state(REPO)
    code = (*CODE, "src/nl2sql/train/bird_eval.py", "src/nl2sql/train/spider_eval.py",
            "scripts/score_bird.py", "scripts/score_spider.py", "src/nl2sql/train/prompt.py",
            "src/nl2sql/data/schema_text.py", "src/nl2sql/data/context.py",
            "src/nl2sql/evaluation/scoring.py")  # fmt: skip
    inputs: dict[str, Any] = {
        "base_model": str(base.relative_to(REPO)), "base_revision": revision,
        "base_files": base_files(base),
        "adapter": None if weights is None else str(weights.relative_to(REPO)),
        "adapter_sha256": None if weights is None else sha256(weights),
        "step_chosen_on": "held-out set (runs/heldout/<run>/choice.json)",
        "release": manifest.get("release"), "release_revision": manifest.get("revision"),
        "questions_sha256": sha256(QUESTIONS), "bird_db_sha256": dbs,
        "questions": len(items), "all_questions": len(every),
        "prompts_sha256": prompts_sha256(every),
        "trained_on": "untuned base (no adapter)" if run in BASES
        else "bitsandbytes NF4 4-bit (Kaggle)" if run.startswith("kaggle-")
        else "MLX affine 4-bit, group 64 (Mac)",
        "scored_on": "MLX affine 4-bit, group 64",
        "evidence": "BIRD's evidence text in prompt-v2's Hints slot",
        "gold_not_runnable": broken, "prompt_version": PROMPT_VERSION,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "generation": GENERATION, "code_commit": commit, "code_dirty": dirty,
        "code_files": {f: sha256(REPO / f) for f in code},
        "versions": {p: version(p) for p in ("mlx", "mlx-lm", "transformers")}
        | {"python": platform.python_version()},
        "measure": "execution accuracy through this project's executor (not BIRD's official "
        "evaluator); headline: BIRD's rule, the same set of rows",
    }  # fmt: skip
    out = OUT / run if not args.limit else OUT / "smoke" / run
    record = out / f"step-{step}.json"
    if record.exists():
        old = json.loads(record.read_text())
        if all(old.get("inputs", {}).get(k) == inputs[k] for k in SAME_KEYS):
            print(f"{run}: already scored")
            return 0
        if not args.limit:
            raise SystemExit(f"{record}: scored with other inputs; not overwritten")
    model, tokenizer, adapter = load_checkpoint(run, step, weights)
    rows, start = [], time.time()
    for item in items:
        t0 = time.time()
        text, finish = generate(model, tokenizer, list(item.messages))
        gold = golds[item.id]
        bird, project = score_output(item, text, ROOT, gold)
        row = {"id": item.id, "difficulty": difficulty[item.id], "output": text,
               "finish": finish, "bird_outcome": bird, "project_outcome": project,
               "seconds": round(time.time() - t0, 2)}  # fmt: skip
        if (lenient := lenient_outcome(item, text, ROOT, gold)) is not None:
            row["lenient_outcome"] = lenient
        rows.append(row)
    verify()  # before the record exists: a score never stands on changed data
    summary = summarise_bird(rows)
    out.mkdir(parents=True, exist_ok=True)
    answers = out / f"step-{step}.jsonl"
    answers.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s = {"run": run, "step": step, **summary,
         "of": f"{summary['bird']['correct']} of {len(rows)} runnable questions "
         f"({len(every)} in Mini-Dev)",
         "hit_max_tokens": sum(r["finish"] == "length" for r in rows),
         "converted_adapter_sha256": None if adapter is None
         else sha256(adapter / "adapters.safetensors"),
         "seconds": round(time.time() - start), "dbs_verified": True,
         "answers_sha256": sha256(answers),
         "finished": datetime.now(UTC).isoformat(timespec="seconds"), "inputs": inputs}  # fmt: skip
    record.write_text(json.dumps(s, indent=2))
    print(f"{run} step {step}: BIRD rule {s['bird']['correct']}/{len(rows)} = "
          f"{s['bird']['execution_accuracy']}% (lenient {s['bird']['lenient_execution_accuracy']}%)"
          f"; project rule {s['project_rule']['execution_accuracy']}%; gold set aside "
          f"{len(broken)}; {s['seconds']} s", flush=True)  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
