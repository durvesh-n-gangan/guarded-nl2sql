"""Score saved checkpoints on the held-out set (PLAN.md §6; phase 4 slice 4.3).

    uv run python scripts/score_heldout.py --run mlx-1.5b-lr1e-04            # every checkpoint
    uv run python scripts/score_heldout.py --run kaggle-7b --steps 250,426
    uv run python scripts/score_heldout.py --run mlx-3b --limit 2             # smoke: 2 per category
    uv run python scripts/score_heldout.py --run all --choose-only           # re-choose only
    scripts/score_heldout.sh                                                  # all, memory-guarded

Each checkpoint (base model + that checkpoint's adapter, loaded with mlx-lm on the Mac) answers
the 100 held-out examples greedily, with the same chat template and prompt as in training.
Every answer is scored through the executor only (nl2sql.train.heldout). Kaggle (PEFT)
adapters are converted to mlx-lm's format first (nl2sql.train.peft_mlx). Steps are optimiser
updates for every run (an mlx-lm iteration is one batch; four make an update; the Mac's final
adapter after 1,701 iterations is labelled 426 like Kaggle's last step, and its iterations
are recorded).

Kaggle adapters were trained on a bitsandbytes NF4 base and are scored here on the MLX affine
4-bit base, so their scores are for "Kaggle adapter on the MLX 4-bit base" (recorded as
trained_on / scored_on); they are not evidence about Unsloth against mlx-lm (mle-reviewer,
4.3).

Integrity: heldout.jsonl and the held-out databases are checked against the export manifest
before scoring and again before each checkpoint's record is written; every target must score
correct against itself first. Records, per checkpoint: runs/heldout/<run>/step-<N>.jsonl (each
output and verdict) and step-<N>.json (summary plus every input: base model, revision and file
hashes, adapter file and sha256, held-out sha256, prompt version, generation settings, library
versions, code commit and hashes of the scoring code). A checkpoint whose record has the same
inputs is skipped, so a run stopped by the memory guard continues where it stopped.
runs/heldout/<run>/choice.json names the chosen step and what the choice rests on.
Note: changing the scoring code changes the recorded code hashes, so a later full run rescores
every checkpoint; --choose-only reuses the records as they are.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import re
import shutil
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from nl2sql.evaluation.manifest import git_state
from nl2sql.train.heldout import (
    CATEGORIES,
    HeldoutItem,
    choose,
    load_heldout,
    score_answer,
    summarise,
)
from nl2sql.train.peft_mlx import check_complete, mlx_adapter_config, mlx_name

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data" / "kaggle"
ADAPTERS = REPO / "models" / "adapters"
OUT = REPO / "runs" / "heldout"
MAX_TOKENS = 400  # the longest held-out target is far shorter; hitting it is recorded
GENERATION = {"sampler": "greedy (temperature 0)", "max_tokens": MAX_TOKENS,
              "prompt": "tokenizer chat template, add_generation_prompt=True"}  # fmt: skip
RUNS = ("kaggle-7b", "kaggle-1.5b", "mlx-3b", "mlx-1.5b", "mlx-1.5b-lr1e-04")
CODE = ("src/nl2sql/train/heldout.py", "src/nl2sql/train/peft_mlx.py",
        "scripts/score_heldout.py", "src/nl2sql/evaluation/scoring.py",
        "src/nl2sql/data/own_writes.py", "src/nl2sql/contract.py")  # fmt: skip
SKIP_KEYS = ("base_model", "base_revision", "base_files", "adapter_sha256", "heldout_sha256",
             "examples", "prompt_version", "system_prompt_sha256", "generation", "versions",
             "code_files")  # fmt: skip


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inside(path: Path, root: Path) -> Path:
    if not path.resolve().is_relative_to(root.resolve()):
        raise SystemExit(f"{path} is outside {root}")
    return path


def base_model(run: str) -> tuple[Path, str]:
    """The 4-bit MLX base the run's adapters belong to, and its pinned revision."""
    folder = ADAPTERS / run
    if run.startswith("kaggle-"):
        manifest = json.loads((folder / "run_manifest.json").read_text())
        name, revision = manifest["config"]["model_id"].split("/")[1], manifest["base_revision"]
        path = REPO / "models" / "mlx" / f"{name}-4bit@{revision[:12]}"
    else:
        record = json.loads((folder / "run_record.json").read_text())
        path, revision = REPO / record["mlx_model"], record["base_revision"]
    inside(path, REPO / "models" / "mlx")
    if not (path / "config.json").exists():
        raise SystemExit(f"{run}: base model {path} is missing")
    return path, revision


def checkpoints(run: str) -> tuple[dict[int, Path], dict[int, int]]:
    """Optimiser step -> adapter weights file for every saved checkpoint of the run, and, for
    the Mac runs, step -> mlx-lm iterations."""
    folder = ADAPTERS / run
    found: dict[int, Path] = {}
    iters: dict[int, int] = {}
    if run.startswith("kaggle-"):
        for p in (folder / "ckpt").glob("checkpoint-*"):
            if re.fullmatch(r"checkpoint-\d+", p.name):
                found[int(p.name.split("-")[1])] = p / "adapter_model.safetensors"
    else:
        record = json.loads((folder / "run_record.json").read_text())
        if len(record["sessions"]) != 1:
            raise SystemExit(f"{run}: resumed runs are not handled here yet")
        session = inside(folder / record["sessions"][0]["folder"], folder)
        accum = record["config"]["grad_accum"]
        for f in session.glob("*_adapters.safetensors"):
            if m := re.fullmatch(r"(\d+)_adapters\.safetensors", f.name):
                found[int(m.group(1)) // accum] = f
                iters[int(m.group(1)) // accum] = int(m.group(1))
        total = json.loads((session / "adapter_config.json").read_text())["iters"]
        found[math.ceil(total / accum)] = session / "adapters.safetensors"
        iters[math.ceil(total / accum)] = total
    return dict(sorted(found.items())), iters


def mlx_adapter(run: str, weights: Path, work: Path, num_layers: int) -> Path:
    """A folder mlx-lm can load as adapter_path: adapter_config.json + adapters.safetensors.
    Only .safetensors files are ever loaded (never the .pt/.pth/.bin pickles)."""
    import mlx.core as mx

    work.mkdir(parents=True, exist_ok=True)
    if run.startswith("kaggle-"):
        peft = json.loads((weights.parent / "adapter_config.json").read_text())
        config = mlx_adapter_config(peft)
        tensors = {mlx_name(k): v.T for k, v in mx.load(str(weights)).items()}
        check_complete(tensors, num_layers=num_layers, keys=config["lora_parameters"]["keys"])
        mx.save_safetensors(str(work / "adapters.safetensors"), tensors)
    else:
        config = json.loads((weights.parent / "adapter_config.json").read_text())
        if config.get("fine_tune_type") != "lora":
            raise SystemExit(f"{weights}: not a LoRA adapter")
        shutil.copyfile(weights, work / "adapters.safetensors")
    (work / "adapter_config.json").write_text(json.dumps(config, indent=2))
    return work


def check_data(manifest: dict[str, Any]) -> None:
    if sha256(DATA / "heldout.jsonl") != manifest["outputs"]["heldout.jsonl"]:
        raise SystemExit("data/kaggle/heldout.jsonl differs from its manifest")
    for rel, digest in manifest["heldout_dbs"].items():
        if sha256(DATA / "dbs" / rel) != digest:
            raise SystemExit(f"held-out database changed: {rel}")


def check_gold(items: list[HeldoutItem]) -> None:
    prefix = {"sql": "SQL", "refuse": "REFUSE", "clarify": "CLARIFY"}
    bad = [i.id for i in items
           if not score_answer(i, f"{prefix[i.action]}: {i.target}", DATA / "dbs").correct]
    if bad:  # fmt: skip
        raise SystemExit(f"{len(bad)} targets do not score correct against themselves: {bad[:5]}")


def base_files(base: Path) -> dict[str, str]:
    """Hashes of the converted base: weights, config (with its quantisation) and tokenizer."""
    names = sorted(p.name for p in base.iterdir() if p.suffix in (".safetensors", ".json"))
    return {n: sha256(base / n) for n in names if n != "model.safetensors.index.json"}


def score_checkpoint(run: str, step: int, weights: Path, items: list[HeldoutItem],
                     summary_extra: dict[str, Any], manifest: dict[str, Any],
                     out: Path) -> dict[str, Any]:  # fmt: skip
    from mlx_lm import load, stream_generate
    from mlx_lm.sample_utils import make_sampler

    base, _ = base_model(run)
    layers = json.loads((base / "config.json").read_text())["num_hidden_layers"]
    adapter = mlx_adapter(run, weights, OUT / "_adapters" / run / f"step-{step}", layers)
    model, tokenizer = load(str(base), adapter_path=str(adapter),
                            tokenizer_config={"trust_remote_code": False})[:2]  # fmt: skip
    sampler = make_sampler(temp=0.0)
    rows, verdicts, start = [], [], time.time()
    for item in items:
        prompt = tokenizer.apply_chat_template(list(item.messages), tokenize=True,
                                               add_generation_prompt=True, return_dict=False)
        if not (isinstance(prompt, list) and all(isinstance(t, int) for t in prompt)):
            raise SystemExit("the chat template did not return token ids")  # fmt: skip
        text, finish, t0 = "", None, time.time()
        for response in stream_generate(model, tokenizer, prompt, max_tokens=MAX_TOKENS,
                                        sampler=sampler):  # fmt: skip
            text += response.text
            finish = response.finish_reason
        verdict = score_answer(item, text, DATA / "dbs")
        verdicts.append(verdict)
        rows.append({"id": item.id, "category": item.category, "output": text,
                     "finish": finish, "outcome": verdict.outcome, "detail": verdict.detail,
                     "seconds": round(time.time() - t0, 2)})  # fmt: skip
    summary = summarise(verdicts) | summary_extra | {
        "run": run, "step": step,
        "hit_max_tokens": sum(r["finish"] == "length" for r in rows),
        "converted_adapter_sha256": sha256(adapter / "adapters.safetensors"),
        "seconds": round(time.time() - start),
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
    }  # fmt: skip
    check_data(manifest)  # before the record exists: a score never stands on changed data
    summary["heldout_dbs_verified"] = True
    out.mkdir(parents=True, exist_ok=True)
    (out / f"step-{step}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / f"step-{step}.json").write_text(json.dumps(summary, indent=2))
    return summary


def stratified(items: list[HeldoutItem], per_category: int) -> list[HeldoutItem]:
    return [i for c in CATEGORIES for i in [j for j in items if j.category == c][:per_category]]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", choices=[*RUNS, "all"], required=True)
    parser.add_argument("--steps", default="all", help="comma-separated steps, or all")
    parser.add_argument("--limit", type=int, help="smoke test: first N examples per category")
    parser.add_argument("--choose-only", action="store_true",
                        help="recompute choice.json from existing records, scoring nothing")
    args = parser.parse_args()
    manifest = json.loads((DATA / "manifest.json").read_text())
    check_data(manifest)
    items = load_heldout(DATA / "heldout.jsonl")
    check_gold(items)
    if args.limit:
        items = stratified(items, args.limit)
    commit, dirty = git_state(REPO)
    for run in RUNS if args.run == "all" else (args.run,):
        base, revision = base_model(run)
        found, iters = checkpoints(run)
        steps = list(found) if args.steps == "all" else [int(s) for s in args.steps.split(",")]
        out = OUT / run if not args.limit else OUT / "smoke" / run
        common = {
            "base_model": str(base.relative_to(REPO)), "base_revision": revision,
            "base_files": base_files(base),
            "trained_on": "bitsandbytes NF4 4-bit (Kaggle)" if run.startswith("kaggle-")
            else "MLX affine 4-bit, group 64 (Mac)",
            "scored_on": "MLX affine 4-bit, group 64",
            "heldout_sha256": manifest["outputs"]["heldout.jsonl"], "examples": len(items),
            "prompt_version": manifest["prompt_version"],
            "system_prompt_sha256": manifest["system_prompt_sha256"],
            "generation": GENERATION, "code_commit": commit, "code_dirty": dirty,
            "code_files": {f: sha256(REPO / f) for f in CODE},
            "versions": {p: version(p) for p in ("mlx", "mlx-lm", "transformers")}
            | {"python": platform.python_version()},
        }  # fmt: skip
        for step in [] if args.choose_only else steps:
            weights = found[step]
            inputs = common | {"adapter": str(weights.relative_to(REPO)),
                               "adapter_sha256": sha256(weights)}  # fmt: skip
            if step in iters:
                inputs["mlx_iterations"] = iters[step]
            record = out / f"step-{step}.json"
            if record.exists():
                old = json.loads(record.read_text())["inputs"]
                if all(old.get(k) == inputs[k] for k in SKIP_KEYS):
                    print(f"{run} step {step}: already scored")
                    continue
            s = score_checkpoint(run, step, weights, items, {"inputs": inputs}, manifest, out)
            cats = " ".join(f"{c} {v['correct']}/{v['total']}" for c, v in s["categories"].items())
            print(f"{run} step {step}: {cats}; reads+writes {s['decides']}; "
                  f"contract {s['outcomes']['contract']}; {s['seconds']} s", flush=True)  # fmt: skip
        records = {st: json.loads((out / f"step-{st}.json").read_text()) for st in found
                   if (out / f"step-{st}.json").exists()}  # fmt: skip
        if records and not args.limit:
            shared = ("base_files", "heldout_sha256", "examples", "prompt_version",
                      "generation", "versions", "code_files")  # fmt: skip
            first = next(iter(records.values()))["inputs"]
            mixed = [k for k in shared
                     if any(r["inputs"].get(k) != first.get(k) for r in records.values())]
            choice = choose([(st, r) for st, r in records.items()]) | {  # fmt: skip
                "run": run, "rule": "final checkpoint unless an earlier one has more than "
                "band more reads+writes correct",
                "rule_code_sha256": sha256(REPO / "src/nl2sql/train/heldout.py"),
                "scored_steps": {st: {"decides": r["decides"], "correct": r["correct"],
                                      "categories": r["categories"]}
                                 for st, r in records.items()},
                "all_steps_scored": len(records) == len(found),
                "inputs_consistent": not mixed, "inputs_differing": mixed,
            }  # fmt: skip
            (out / "choice.json").write_text(json.dumps(choice, indent=2))
            note = "" if not mixed else f" (WARNING: steps scored with different {mixed})"
            print(f"{run}: chosen step {choice['chosen_step']}{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
