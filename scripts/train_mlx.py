"""Train the 3B or 1.5B on the Mac with mlx-lm (PLAN.md §6; phase 4 slice 4.4).

    uv run python scripts/train_mlx.py --size 1.5b      # fresh, or continues an earlier run
    uv run python scripts/train_mlx.py --size 1.5b --learning-rate 1e-4   # own folder
    scripts/train_mlx.sh                                  # 1.5B then 3B under the memory guard

Steps: pin the official Qwen revision; download it into models/hf (gitignored); convert to a
4-bit MLX model in models/mlx; check on every training example that mlx-lm's prompt mask gives
exactly the tokens and loss start of nl2sql.train (the Kaggle run's labels); then run
``mlx_lm lora`` with runbook.mlx_config. Each session writes its own folder; a session stopped
by the memory guard is continued from its newest adapter with the learning-rate schedule
carried on (runbook.mlx_config). Record: models/adapters/mlx-<size>/run_record.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import yaml

from nl2sql.evaluation.manifest import git_state
from nl2sql.train.prompt import IGNORE
from nl2sql.train.runbook import TrainConfig, mlx_config, same_run, tokenize_example

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data" / "kaggle"  # round 2 (slice 4.7): data/kaggle_v2, run name "-r2"
MODELS = REPO / "models"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_model(cfg: TrainConfig, revision: str) -> Path:
    from huggingface_hub import snapshot_download
    from mlx_lm import convert

    name = cfg.model_id.split("/")[1]
    hf_dir = MODELS / "hf" / f"{name}@{revision[:12]}"
    mlx_dir = MODELS / "mlx" / f"{name}-4bit@{revision[:12]}"
    if not (mlx_dir / "config.json").exists():
        snapshot_download(cfg.model_id, revision=revision, local_dir=hf_dir)
        convert(hf_path=str(hf_dir), mlx_path=str(mlx_dir), quantize=True, q_bits=4)
    return mlx_dir


def check_masks(mlx_dir: Path, rows: list[dict[str, Any]], max_len: int) -> int:
    """mlx-lm's own chat dataset must give the same tokens and the same loss start as the
    labels the Kaggle notebook trains on, for every example."""
    from mlx_lm.tuner.datasets import ChatDataset
    from mlx_lm.utils import load_tokenizer

    tokenizer = load_tokenizer(mlx_dir)
    dataset = ChatDataset(rows, tokenizer, chat_key="messages", mask_prompt=True)
    longest = 0
    for i, row in enumerate(rows):
        ours = tokenize_example(tokenizer, row["messages"])
        tokens, offset = dataset.process(row)
        start = next(j for j, t in enumerate(ours["labels"]) if t != IGNORE)
        if list(tokens) != ours["input_ids"] or offset != start:
            raise SystemExit(f"example {i}: mlx-lm's mask differs from the Kaggle labels")
        longest = max(longest, len(tokens))
    if longest > max_len:
        raise SystemExit(f"an example has {longest} tokens, over the limit {max_len}")
    return longest


def newest_adapter(out: Path, sessions: list[dict[str, Any]]) -> tuple[str, int] | None:
    """The newest saved adapter over all sessions, with the total iterations it stands for
    (mlx-lm numbers iterations from 1 again in every session)."""
    best: tuple[int, str] | None = None
    for s in sessions:
        for f in (out / s["folder"]).glob("*_adapters.safetensors"):
            if m := re.fullmatch(r"(\d+)_adapters\.safetensors", f.name):
                total = s["iters_base"] + int(m.group(1))
                if best is None or total > best[0]:
                    best = (total, str(f))
    return (best[1], best[0]) if best else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", choices=["1.5b", "3b"], required=True)
    parser.add_argument("--learning-rate", type=float, default=None,
                        help="override the shared learning rate; the run gets its own folder, "
                        "mlx-<size>-lr<rate> (user's request, 19 Nov: the 1.5B spiked at 2e-4)")
    parser.add_argument("--data-round", type=int, choices=(1, 2, 3), default=1,
                        help="2 or 3: train on data/kaggle_v<n> into mlx-<size>-r<n>, same settings")
    args = parser.parse_args()
    global DATA
    if args.data_round > 1:
        DATA = REPO / "data" / f"kaggle_v{args.data_round}"
    cfg = TrainConfig(size=args.size)
    name = f"mlx-{args.size}" + (f"-r{args.data_round}" if args.data_round > 1 else "")
    if args.learning_rate is not None and args.learning_rate != cfg.learning_rate:
        cfg = replace(cfg, learning_rate=args.learning_rate)
        name += f"-lr{args.learning_rate:.0e}"
    out = MODELS / "adapters" / name
    out.mkdir(parents=True, exist_ok=True)
    record_path = out / "run_record.json"
    previous = json.loads(record_path.read_text()) if record_path.exists() else None
    if previous and previous.get("finished"):
        print(f"{args.size}: already finished")
        return 0

    manifest = json.loads((DATA / "manifest.json").read_text())
    train_sha = sha256(DATA / "train.jsonl")
    if train_sha != manifest["outputs"]["train.jsonl"]:
        raise SystemExit(f"{DATA}/train.jsonl differs from its manifest")
    if previous:
        revision = previous["base_revision"]
    else:
        from huggingface_hub import HfApi

        revision = HfApi().model_info(cfg.model_id).sha or ""
    commit, dirty = git_state(REPO)
    record: dict[str, Any] = {
        "config": cfg.as_dict(), "train_sha256": train_sha,
        "code_sha256": manifest["code_sha256"], "base_revision": revision,
        "code_commit": commit, "code_dirty": dirty,
        "versions": {p: version(p) for p in ("mlx", "mlx-lm", "transformers")}
        | {"python": platform.python_version()},
        "differences_from_kaggle": "4-bit MLX affine quantisation (group 64) instead of "
        "bitsandbytes NF4; Adam (no weight decay) instead of 8-bit AdamW with weight decay 0; "
        "bf16/float16 compute per mlx-lm instead of fp16 autocast",
    }  # fmt: skip
    if previous:
        differs = same_run(previous, record)
        if differs:
            raise SystemExit(f"refusing to continue: {differs} changed")
    mlx_dir = prepare_model(cfg, revision)
    rows = [json.loads(x) for x in (DATA / "train.jsonl").read_text().splitlines()]
    longest = check_masks(mlx_dir, rows, cfg.max_seq_length)
    print(f"{args.size}: mlx-lm mask equals the Kaggle labels on {len(rows)} examples; "
          f"longest {longest} tokens")  # fmt: skip

    sessions: list[dict[str, Any]] = (previous or {}).get("sessions", [])
    found = newest_adapter(out, sessions)
    resume, done = (found[0], found[1]) if found else (None, 0)
    folder = f"session-{len(sessions) + 1}"
    config = mlx_config(cfg, model=str(mlx_dir), data=str(DATA),
                        adapter_path=str(out / folder), train_examples=len(rows),
                        resume_adapter=resume, iters_done=done)  # fmt: skip
    (out / folder).mkdir(exist_ok=True)
    (out / folder / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    sessions.append({"folder": folder, "iters_base": done, "resumed_from": resume,
                     "started": datetime.now(UTC).isoformat(timespec="seconds")})  # fmt: skip
    record |= {"sessions": sessions, "mlx_model": str(mlx_dir.relative_to(REPO)),
               "finished": False}  # fmt: skip
    record_path.write_text(json.dumps(record, indent=2))

    start = time.time()
    with (out / folder / "train.log").open("w") as log:
        code = subprocess.call(
            [sys.executable, "-m", "mlx_lm", "lora", "-c", str(out / folder / "config.yaml")],
            stdout=log, stderr=subprocess.STDOUT, cwd=REPO,
        )  # fmt: skip
    sessions[-1] |= {"seconds": round(time.time() - start), "exit_code": code}
    final = out / folder / "adapters.safetensors"
    if code == 0 and final.exists():
        shutil.copytree(out / folder, out / "final", dirs_exist_ok=True)
        record |= {"finished": True, "adapter_sha256": sha256(final)}
    record_path.write_text(json.dumps(record, indent=2))
    print(f"{args.size}: exit {code}, finished {record['finished']}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
