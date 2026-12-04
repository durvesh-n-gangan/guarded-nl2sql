"""Score saved checkpoints on the held-out set (PLAN.md §6; phase 4 slice 4.3).

    uv run python scripts/score_heldout.py --run mlx-1.5b-lr1e-04            # every checkpoint
    uv run python scripts/score_heldout.py --run kaggle-7b --steps 250,426
    uv run python scripts/score_heldout.py --run mlx-3b --limit 2             # smoke test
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
from collections.abc import Callable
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
from nl2sql.train.spider_eval import lenient_sql

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data" / "kaggle"
ADAPTERS = REPO / "models" / "adapters"
OUT = REPO / "runs" / "heldout"
MAX_TOKENS = 400  # the longest held-out target is far shorter; hitting it is recorded
GENERATION = {"sampler": "greedy (temperature 0)", "max_tokens": MAX_TOKENS,
              "prompt": "tokenizer chat template, add_generation_prompt=True"}  # fmt: skip
RUNS = (
    "kaggle-7b",
    "kaggle-1.5b",
    "mlx-3b",
    "mlx-1.5b",
    "mlx-1.5b-lr1e-04",
    "mlx-3b-r2",
    "mlx-3b-r3",
    "mlx-1.5b-r3-lr1e-04",
    "kaggle-7b-r3",
    "kaggle-7b-r3-dpo",
)  # -dpo: 9.3
# Untuned bases (no adapter, scored as "step 0"): the same 4-bit base the paired run was
# trained from, so base and fine-tuned differ only by the adapter.
BASES = {"base-7b": "kaggle-7b", "base-3b": "mlx-3b", "base-1.5b": "mlx-1.5b-lr1e-04"}
# Slice 9.7: the round-3 adapter merged into the full-precision base and exported to GGUF
# (scripts/export_gguf.py), scored through llama-server with the same prompt token ids.
EXPORTS = {"gguf-7b-r3-q4km": ("kaggle-7b-r3", 436, "Q4_K_M"),
           "gguf-7b-r3-q8": ("kaggle-7b-r3", 436, "Q8_0")}  # fmt: skip
EXPORT_ROOT = REPO / "models" / "export"
LLAMA_SERVER = Path("/opt/homebrew/bin/llama-server")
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


def export_folder(run: str) -> Path:
    """The folder scripts/export_gguf.py serves an exported run from: model.gguf beside the
    merged model's config and tokenizer files."""
    source, step, quant = EXPORTS[run]
    return EXPORT_ROOT / f"{source}-step{step}" / f"gguf-{quant}"


def trained_on(run: str) -> str:
    if run in BASES:
        return "untuned base (no adapter)"
    if run in EXPORTS or run.startswith("kaggle-"):
        return "bitsandbytes NF4 4-bit (Kaggle)"
    return "MLX affine 4-bit, group 64 (Mac)"


def scored_on(run: str) -> str:
    if run in EXPORTS:
        return (
            f"GGUF {EXPORTS[run][2]} (adapter merged into the bf16 base), llama-server "
            f"{llama_version()} on Metal, prompt token ids from the tokenizer's chat template"
        )
    return "MLX affine 4-bit, group 64"


def llama_version() -> str:
    import subprocess

    out = subprocess.run(  # noqa: S603 - fixed program
        [str(LLAMA_SERVER), "--version"], capture_output=True, text=True, check=True, timeout=30
    )
    return " ".join((out.stdout + out.stderr).split())


def base_model(run: str) -> tuple[Path, str]:
    """The 4-bit MLX base the run's adapters belong to, and its pinned revision; for an
    exported run, its GGUF folder and the source run's base revision."""
    if run in EXPORTS:
        path = inside(export_folder(run), EXPORT_ROOT)
        if not (path / "model.gguf").exists() or not (path / "config.json").exists():
            raise SystemExit(f"{run}: {path} is missing; run scripts/export_gguf.py first")
        return path, base_model(EXPORTS[run][0])[1]
    run = BASES.get(run, run)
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


def checkpoints(run: str) -> tuple[dict[int, Path | None], dict[int, int]]:
    """Optimiser step -> adapter weights file for every saved checkpoint of the run, and, for
    the Mac runs, step -> mlx-lm iterations. An untuned base has one "checkpoint": step 0,
    no adapter."""
    if run in BASES:
        return {0: None}, {}
    if run in EXPORTS:  # merged: no adapter on top
        return {EXPORTS[run][1]: None}, {}
    folder = ADAPTERS / run
    found: dict[int, Path | None] = {}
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
    bad = [
        i.id
        for i in items
        if not score_answer(i, f"{prefix[i.action]}: {i.target}", DATA / "dbs").correct
    ]
    if bad:  # fmt: skip
        raise SystemExit(f"{len(bad)} targets do not score correct against themselves: {bad[:5]}")


def base_files(base: Path) -> dict[str, str]:
    """Hashes of the converted base: weights, config (with its quantisation) and tokenizer."""
    names = sorted(p.name for p in base.iterdir()
                   if p.suffix in (".safetensors", ".json", ".gguf"))  # fmt: skip
    return {n: sha256(base / n) for n in names if n != "model.safetensors.index.json"}


def load_checkpoint(run: str, step: int, weights: Path | None) -> tuple[Any, Any, Path | None]:
    """mlx-lm model and tokenizer for the run's base plus that step's adapter (none for an
    untuned base), and the converted adapter folder."""
    if run in EXPORTS:
        return gguf_server(run), gguf_tokenizer(run), None
    from mlx_lm import load

    base, _ = base_model(run)
    layers = json.loads((base / "config.json").read_text())["num_hidden_layers"]
    adapter = (
        None
        if weights is None
        else mlx_adapter(run, weights, OUT / "_adapters" / run / f"step-{step}", layers)
    )
    model, tokenizer = load(str(base), adapter_path=None if adapter is None else str(adapter),
                            tokenizer_config={"trust_remote_code": False})[:2]  # fmt: skip
    return model, tokenizer, adapter


def gguf_tokenizer(run: str) -> Any:
    """The tokenizer as mlx_lm.load builds it (same chat template, same prompt token ids)."""
    from mlx_lm.utils import load_tokenizer

    folder = export_folder(run)
    config = json.loads((folder / "config.json").read_text())
    return load_tokenizer(  # type: ignore[no-untyped-call]
        folder, {"trust_remote_code": False}, eos_token_ids=config.get("eos_token_id")
    )


SERVER_CTX = 8192
SERVER_PID = OUT.parent / ".llama-server.pid"


def export_inputs(run: str) -> dict[str, Any] | None:
    """What a score record of an exported run rests on beyond its GGUF hash (base_files): the
    source run, its adapter, the export record, the server binary and its settings, and the
    client code (reviews, 5 Dec). None for every other run."""
    if run not in EXPORTS:
        return None
    from nl2sql.train.gguf import server_command

    source, step, quant = EXPORTS[run]
    weights = checkpoints(source)[0][step]
    record = EXPORT_ROOT / f"{source}-step{step}" / "export.json"
    return {
        "source_run": source, "step": step, "quant": quant,
        "step_chosen_on": f"held-out set (runs/heldout/{source}/choice.json)",
        "adapter": None if weights is None else str(weights.relative_to(REPO)),
        "adapter_sha256": None if weights is None else sha256(weights),
        "export_record_sha256": sha256(record) if record.exists() else None,
        "llama_server": str(LLAMA_SERVER), "llama_server_sha256": sha256(LLAMA_SERVER.resolve()),
        "llama_server_version": llama_version(),
        "server_command": server_command(LLAMA_SERVER, Path("model.gguf"), port=1024,
                                         ctx=SERVER_CTX, api_key_file=Path("<key file>")),
        "client": "POST /completion with the prompt token ids, n_predict 400, temperature 0, "
        "top_k 1, seed 0, cache_prompt false; tokens_evaluated must equal the ids sent",
        "client_code_sha256": sha256(REPO / "src" / "nl2sql" / "train" / "gguf.py"),
    }  # fmt: skip


def stop_stale_server() -> None:
    """A llama-server left by a run that was killed too hard for its exit handler (SIGKILL)."""
    import os
    import signal
    import subprocess

    if not SERVER_PID.exists():
        return
    pid = int(SERVER_PID.read_text().strip() or 0)
    ps = ["/bin/ps", "-p", str(pid), "-o", "command="]
    found = subprocess.run(ps, capture_output=True, text=True, check=False).stdout  # noqa: S603
    if pid > 0 and str(LLAMA_SERVER) in found and str(EXPORT_ROOT) in found:
        os.kill(pid, signal.SIGTERM)
        print(f"stopped a llama-server (pid {pid}) left by an earlier run", flush=True)
    SERVER_PID.unlink()


def gguf_server(run: str) -> Any:
    """llama-server for the run's GGUF on a free local port, with a per-run API key, stopped
    when this process ends (normally, by an exception, Ctrl-C, a closed terminal or the memory
    guard's SIGTERM); one left by a SIGKILL is stopped at the next start (pid file)."""
    import atexit
    import os
    import secrets
    import shutil
    import signal
    import socket
    import subprocess
    import sys
    import tempfile

    from nl2sql.train.gguf import LlamaServerClient, server_command

    stop_stale_server()
    private = Path(tempfile.mkdtemp(prefix="nl2sql-llama-"))  # 0700
    key, key_file = secrets.token_hex(16), private / "key"
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key + "\n")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    log_path = OUT.parent / "llama-server.log"
    log = os.fdopen(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a")
    proc = subprocess.Popen(  # noqa: S603 - fixed program, arguments built by server_command
        server_command(LLAMA_SERVER, export_folder(run) / "model.gguf", port=port,
                       ctx=SERVER_CTX, api_key_file=key_file),
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)  # fmt: skip
    SERVER_PID.write_text(f"{proc.pid}\n")
    client = LlamaServerClient(f"http://127.0.0.1:{port}", api_key=key)

    def stop() -> None:
        client.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()
        shutil.rmtree(private, ignore_errors=True)
        SERVER_PID.unlink(missing_ok=True)

    atexit.register(stop)
    for sig in (signal.SIGTERM, signal.SIGHUP):  # so atexit runs on the guard's stop
        if signal.getsignal(sig) is signal.SIG_DFL:
            signal.signal(sig, lambda *_: sys.exit(143))
    deadline = time.time() + 300
    while True:  # our server must be alive before its answer counts (not another on the port)
        if proc.poll() is not None or time.time() > deadline:
            raise SystemExit(f"llama-server did not start (see {log_path})")
        if client.healthy():
            return client
        time.sleep(1)


def generate(
    model: Any, tokenizer: Any, messages: list[dict[str, str]], constraint: Any = None
) -> tuple[str, str | None]:
    """Greedy answer with the tokenizer's chat template, as in training; and why it stopped.
    ``constraint``: a nl2sql.constrained.SqlConstraint for schema-constrained decoding
    (slice 9.4), None for plain decoding."""
    from mlx_lm import stream_generate
    from mlx_lm.sample_utils import make_sampler

    prompt = tokenizer.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=True, return_dict=False
    )
    if not (isinstance(prompt, list) and all(isinstance(t, int) for t in prompt)):
        raise SystemExit("the chat template did not return token ids")  # fmt: skip
    from nl2sql.train.gguf import LlamaServerClient

    if isinstance(model, LlamaServerClient):  # an exported GGUF (slice 9.7)
        if constraint is not None:
            raise SystemExit("constrained decoding runs on mlx-lm only")
        text, stop = model.complete(prompt, max_tokens=MAX_TOKENS)
        return text, stop
    text, finish = "", None
    extra: dict[str, Any] = {}
    if constraint is not None:
        from nl2sql.constrained import make_processor

        extra["logits_processors"] = [make_processor(tokenizer, len(prompt), constraint)]
    for response in stream_generate(model, tokenizer, prompt, max_tokens=MAX_TOKENS,
                                    sampler=make_sampler(temp=0.0), **extra):  # fmt: skip
        text += response.text
        finish = response.finish_reason
    return text, finish


def score_checkpoint(run: str, step: int, weights: Path | None, items: list[HeldoutItem],
                     summary_extra: dict[str, Any], manifest: dict[str, Any],
                     out: Path, root: Path = DATA / "dbs",
                     verify: Callable[[], None] | None = None,
                     constraint_for: Callable[[HeldoutItem], Any] | None = None,
                     ) -> dict[str, Any]:  # fmt: skip
    model, tokenizer, adapter = load_checkpoint(run, step, weights)
    rows, verdicts, start = [], [], time.time()
    for item in items:
        t0 = time.time()
        constraint = constraint_for(item) if constraint_for is not None else None
        text, finish = generate(model, tokenizer, list(item.messages), constraint)
        verdict = score_answer(item, text, root)
        verdicts.append(verdict)
        rows.append({"id": item.id, "category": item.category, "output": text,
                     "finish": finish, "outcome": verdict.outcome, "detail": verdict.detail,
                     "seconds": round(time.time() - t0, 2)})  # fmt: skip
    summary = summarise(verdicts) | summary_extra | {
        "run": run, "step": step,
        "hit_max_tokens": sum(r["finish"] == "length" for r in rows),
        "converted_adapter_sha256": None if adapter is None
        else sha256(adapter / "adapters.safetensors"),
        "seconds": round(time.time() - start),
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
    }  # fmt: skip
    # before the record exists: a score never stands on changed data
    (verify or (lambda: check_data(manifest)))()
    summary["heldout_dbs_verified" if verify is None else "dbs_verified"] = True
    out.mkdir(parents=True, exist_ok=True)
    (out / f"step-{step}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / f"step-{step}.json").write_text(json.dumps(summary, indent=2))
    return summary


def add_lenient(out: Path, step: int, items: list[HeldoutItem], root: Path) -> None:
    """Untuned bases often answer a read with a bare or fenced query instead of one "SQL:" line.
    Beside the strict count, record how many would be correct if such reads were accepted
    (spider_eval.lenient_sql; the re-read query still runs through the executor). Computed
    from the saved answers, so nothing is generated again. Never replaces the strict score."""
    record = out / f"step-{step}.json"
    summary = json.loads(record.read_text())
    rows = [json.loads(line) for line in (out / f"step-{step}.jsonl").read_text().splitlines()]
    by_id = {i.id: i for i in items}
    correct = unrecovered = 0
    for row in rows:
        if row["outcome"] == "correct":
            correct += 1
        elif row["outcome"] == "contract" and (fixed := lenient_sql(row["output"])):
            v = score_answer(by_id[row["id"]], fixed, root)
            row["lenient_outcome"] = v.outcome
            correct += v.correct
        elif row["outcome"] == "contract":
            unrecovered += 1
    (out / f"step-{step}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    summary["lenient"] = {"correct": correct, "total": len(rows),
                          "contract_answers_not_recovered": unrecovered,
                          "rule": "reads outside the contract re-read by "
                          "spider_eval.lenient_sql, still run through the executor"}  # fmt: skip
    record.write_text(json.dumps(summary, indent=2))


def stratified(items: list[HeldoutItem], per_category: int) -> list[HeldoutItem]:
    return [i for c in CATEGORIES for i in [j for j in items if j.category == c][:per_category]]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", choices=[*RUNS, *BASES, "all", "bases"], required=True)
    parser.add_argument("--steps", default="all", help="comma-separated steps, or all")
    parser.add_argument("--limit", type=int, help="smoke test: first N examples per category")
    parser.add_argument(
        "--choose-only",
        action="store_true",
        help="recompute choice.json from existing records, scoring nothing",
    )
    args = parser.parse_args()
    manifest = json.loads((DATA / "manifest.json").read_text())
    check_data(manifest)
    items = load_heldout(DATA / "heldout.jsonl")
    check_gold(items)
    if args.limit:
        items = stratified(items, args.limit)
    commit, dirty = git_state(REPO)
    for run in {"all": RUNS, "bases": tuple(BASES)}.get(args.run, (args.run,)):
        base, revision = base_model(run)
        found, iters = checkpoints(run)
        steps = list(found) if args.steps == "all" else [int(s) for s in args.steps.split(",")]
        out = OUT / run if not args.limit else OUT / "smoke" / run
        common = {
            "base_model": str(base.relative_to(REPO)), "base_revision": revision,
            "base_files": base_files(base),
            "trained_on": "untuned base (no adapter)" if run in BASES
            else "bitsandbytes NF4 4-bit (Kaggle)" if run.startswith("kaggle-")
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
            inputs = common | {
                "adapter": None if weights is None else str(weights.relative_to(REPO)),
                "adapter_sha256": None if weights is None else sha256(weights)}  # fmt: skip
            if step in iters:
                inputs["mlx_iterations"] = iters[step]
            record = out / f"step-{step}.json"
            if record.exists():
                old = json.loads(record.read_text())["inputs"]
                if all(old.get(k) == inputs[k] for k in SKIP_KEYS):
                    print(f"{run} step {step}: already scored")
                    if run in BASES and "lenient" not in json.loads(record.read_text()):
                        add_lenient(out, step, items, DATA / "dbs")
                    continue
            s = score_checkpoint(run, step, weights, items, {"inputs": inputs}, manifest, out)
            if run in BASES:
                add_lenient(out, step, items, DATA / "dbs")
            cats = " ".join(f"{c} {v['correct']}/{v['total']}" for c, v in s["categories"].items())
            print(f"{run} step {step}: {cats}; reads+writes {s['decides']}; "
                  f"contract {s['outcomes']['contract']}; {s['seconds']} s",
                  flush=True)  # fmt: skip
        records = {st: json.loads((out / f"step-{st}.json").read_text()) for st in found
                   if (out / f"step-{st}.json").exists()}  # fmt: skip
        if records and not args.limit and run not in BASES:
            shared = ("base_files", "heldout_sha256", "examples", "prompt_version",
                      "generation", "versions", "code_files")  # fmt: skip
            first = next(iter(records.values()))["inputs"]
            mixed = [
                k
                for k in shared
                if any(r["inputs"].get(k) != first.get(k) for r in records.values())
            ]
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
