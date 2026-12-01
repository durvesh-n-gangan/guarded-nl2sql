"""Candidates for consensus (phase 6 slice 6.1; PLAN.md §4.6): N answers per request.

    uv run python scripts/sample_candidates.py --items own              # 200 development items
    uv run python scripts/sample_candidates.py --items spider           # 1,034 Spider dev
    uv run python scripts/sample_candidates.py --items own --limit 3    # smoke test
    ITEMS=spider scripts/sample_candidates.sh runs/candidates-<stamp>.log   # memory-guarded

Candidate 0 is the greedy answer, as in every earlier score, so it must equal the recorded
greedy answer (scripts/consensus_report.py checks); candidates 1..N-1 are sampled at
temperature ``TEMP`` with nucleus ``TOP_P``, each with its own seed derived from the item id,
so a rerun gives the same candidates. Prompts are the deployed prompt-v2 as trained (`full`),
built exactly as scripts/score_own.py and scripts/score_spider.py build them. Generation only:
nothing is run or scored here. A stopped run resumes where it stopped (rows are appended one
item at a time, and a run with other inputs is refused). The sealed set is never sampled.

Records: runs/candidates/<items>/<run>/step-<N>.jsonl (one row per item: id, outputs, finish
reasons, seeds, seconds) and step-<N>.json (inputs).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import tempfile
import time
from importlib.metadata import version
from pathlib import Path
from typing import Any

from score_heldout import MAX_TOKENS, REPO, base_files, base_model, checkpoints, sha256
from score_heldout import load_checkpoint as load_model
from score_spider import ROOT, SPIDER, TUNED, chosen_step

from nl2sql import sample_dbs
from nl2sql.evaluation.items import load_items
from nl2sql.evaluation.manifest import git_state
from nl2sql.evaluation.sealed_check import load_quietly
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_prompt
from nl2sql.train.spider_eval import load_spider_dev

OUT = REPO / "runs" / "candidates"
OWN_ITEMS = REPO / "eval" / "items" / "own_v1.jsonl"
SEALED_ITEMS = REPO / "eval" / "items" / "sealed_v1.jsonl"
N = 5
TEMP = 0.7
TOP_P = 0.95
SAMPLING = {"candidates": N, "candidate_0": "greedy (temperature 0)",
            "others": f"temperature {TEMP}, top_p {TOP_P}, seed from sha256(id:k)",
            "max_tokens": MAX_TOKENS,
            "prompt": "tokenizer chat template, add_generation_prompt=True"}  # fmt: skip
CODE = ("scripts/sample_candidates.py", "scripts/score_heldout.py", "src/nl2sql/train/prompt.py",
        "src/nl2sql/train/spider_eval.py", "src/nl2sql/data/schema_text.py",
        "src/nl2sql/data/context.py")  # fmt: skip


def seed(item_id: str, k: int, seed_run: int = 0) -> int:
    """Seed of candidate ``k``; seed run 0 is the phase 6 formula, later runs differ."""
    text = f"{item_id}:{k}" if seed_run == 0 else f"{item_id}:{k}:{seed_run}"
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big")


def prompts(items: str, tmp: Path) -> tuple[list[tuple[str, list[dict[str, str]]]], str]:
    """(id, messages) per request, and the sha256 of the items file."""
    if items == "sealed":  # messages name ids and counts only, never item text
        loaded, error = load_quietly(SEALED_ITEMS)
        if loaded is None:
            raise SystemExit(f"sealed items: load failed at {error}")
        dbs = {n: sample_dbs.build_sqlite(n, tmp / f"{n}.db") for n in {i.db for i in loaded}}
        out = []
        for item in loaded:
            system, user = build_prompt(dbs[item.db], item.question)
            out.append((item.id, [{"role": "system", "content": system},
                                  {"role": "user", "content": user}]))  # fmt: skip
        return out, sha256(SEALED_ITEMS)
    if items == "own":
        own = load_items(OWN_ITEMS)
        dbs = {n: sample_dbs.build_sqlite(n, tmp / f"{n}.db") for n in {i.db for i in own}}
        out = []
        for item in own:
            system, user = build_prompt(dbs[item.db], item.question)
            out.append((item.id, [{"role": "system", "content": system},
                                  {"role": "user", "content": user}]))  # fmt: skip
        return out, sha256(OWN_ITEMS)
    dev = ROOT / SPIDER / "dev.json"
    spider = load_spider_dev(dev, ROOT, f"{SPIDER}/database")
    return [(i.id, list(i.messages)) for i in spider], sha256(dev)


def answer(model: Any, tokenizer: Any, messages: list[dict[str, str]], temp: float,
           top_p: float, item_seed: int | None) -> tuple[str, str | None]:  # fmt: skip
    import mlx.core as mx
    from mlx_lm import stream_generate
    from mlx_lm.sample_utils import make_sampler

    prompt = tokenizer.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=True, return_dict=False
    )
    if item_seed is not None:
        mx.random.seed(item_seed)
    sampler = make_sampler(temp=temp, top_p=top_p) if temp > 0 else make_sampler(temp=0.0)
    text, finish = "", None
    for response in stream_generate(model, tokenizer, prompt, max_tokens=MAX_TOKENS,
                                    sampler=sampler):  # fmt: skip
        text += response.text
        finish = response.finish_reason
    return text, finish


def _resume(rows_path: Path) -> set[str]:
    """Ids already sampled. A last line cut off by a kill is dropped from the file, so the
    next row starts on a line of its own."""
    text = rows_path.read_text()
    lines = text.split("\n")
    good: list[str] = []
    for n, line in enumerate(lines):
        if not line:
            continue
        try:
            json.loads(line)
        except json.JSONDecodeError:
            if n != len(lines) - 1:
                raise SystemExit(f"{rows_path}: damaged row {n + 1}") from None
            break
        good.append(line)
    rows_path.write_text("".join(f"{line}\n" for line in good))
    return {json.loads(line)["id"] for line in good}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", choices=["own", "spider", "sealed"], required=True)
    parser.add_argument(
        "--seed-run",
        type=int,
        default=0,
        help="0: the phase 6 seeds; 1, 2: further runs (PLAN §7 three runs)",
    )
    parser.add_argument("--run", choices=TUNED, default="kaggle-7b-r3")
    parser.add_argument("--limit", type=int, help="smoke test: first N requests")
    args = parser.parse_args()
    commit, dirty = git_state(REPO)
    if dirty and not args.limit:
        raise SystemExit("uncommitted changes: commit first, so the record names the code")
    run, step = args.run, chosen_step(args.run)
    base, revision = base_model(run)
    weights = checkpoints(run)[0][step]
    with tempfile.TemporaryDirectory(prefix="nl2sql-cand-") as tmp:
        requests, items_sha = prompts(args.items, Path(tmp))
    if args.limit:
        requests = requests[: args.limit]
    inputs: dict[str, Any] = {
        "items": args.items, "items_sha256": items_sha, "n_requests": len(requests),
        "prompts_sha256": hashlib.sha256(
            json.dumps([m for _, m in requests], sort_keys=True).encode()).hexdigest(),
        "base_model": str(base.relative_to(REPO)), "base_revision": revision,
        "base_files": base_files(base),
        "adapter": None if weights is None else str(weights.relative_to(REPO)),
        "adapter_sha256": None if weights is None else sha256(weights),
        "prompt_version": PROMPT_VERSION, "context": "full (prompt-v2 as trained)",
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "sampling": SAMPLING, "seed_run": args.seed_run, "code_commit": commit,
        "code_dirty": dirty,
        "code_files": {f: sha256(REPO / f) for f in CODE},
        "versions": {p: version(p) for p in ("mlx", "mlx-lm", "transformers")}
        | {"python": platform.python_version()},
    }  # fmt: skip
    if args.items == "sealed" and args.limit:
        raise SystemExit("the sealed set is sampled whole: no --limit")
    runs_dir = args.items if args.seed_run == 0 else f"{args.items}/seed-{args.seed_run}"
    out = OUT / ("smoke" if args.limit else "") / runs_dir / run
    out.mkdir(parents=True, exist_ok=True)
    record, rows_path = out / f"step-{step}.json", out / f"step-{step}.jsonl"
    done: set[str] = set()
    sessions = [{"code_commit": commit, "started": time.strftime("%Y-%m-%d %H:%M:%S")}]
    if record.exists():
        old = json.loads(record.read_text())
        same = ("code_commit", "code_dirty", "seed_run")
        if any(old["inputs"].get(k) != v for k, v in inputs.items() if k not in same) or (
            old["inputs"].get("seed_run", 0) != args.seed_run
        ):
            raise SystemExit(f"{record}: written with other inputs; move it away to resample")
        if old.get("complete"):
            print(f"{args.items} {run}: already sampled")
            return 0
        inputs, sessions = old["inputs"], [*old.get("sessions", []), *sessions]
        done = _resume(rows_path)
    else:
        rows_path.write_text("")
    record.write_text(json.dumps({"run": run, "step": step, "inputs": inputs,
                                  "sessions": sessions, "complete": False}, indent=2))  # fmt: skip
    model, tokenizer, _ = load_model(run, step, weights)
    start = time.time()
    with rows_path.open("a") as rows:
        for item_id, messages in requests:
            if item_id in done:
                continue
            t0 = time.time()
            seeds = [None] + [seed(item_id, k, args.seed_run) for k in range(1, N)]
            outs = [answer(model, tokenizer, messages, 0.0 if k == 0 else TEMP,
                           1.0 if k == 0 else TOP_P, s)
                    for k, s in enumerate(seeds)]  # fmt: skip
            rows.write(json.dumps({"id": item_id, "outputs": [o for o, _ in outs],
                                   "finish": [f for _, f in outs], "seeds": seeds,
                                   "seconds": round(time.time() - t0, 2)}) + "\n")  # fmt: skip
            rows.flush()
            os.fsync(rows.fileno())
    lines = rows_path.read_text().splitlines()
    got = [json.loads(line) for line in lines]
    ids = [r["id"] for r in got]
    if sorted(ids) != sorted(i for i, _ in requests) or any(len(r["outputs"]) != N for r in got):
        raise SystemExit(f"{rows_path}: rows do not match the requests one to one")
    record.write_text(json.dumps({"run": run, "step": step, "inputs": inputs,
                                  "sessions": sessions, "complete": True,
                                  "rows_sha256": sha256(rows_path),
                                  "seconds_this_session": round(time.time() - start)},
                                 indent=2))  # fmt: skip
    print(f"{args.items} {run} step {step}: {len(lines)} requests x {N} candidates")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
