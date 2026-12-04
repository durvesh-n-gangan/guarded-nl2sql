"""GGUF export and the local Ollama model for the round-3 7B (slice 9.7, approved 5 Dec).

    uv run python scripts/export_gguf.py            # every step not done yet, then the record

Steps, each skipped when its output is already complete (a step's output is written under a
temporary name and renamed when done, or gets a .sha256 sidecar file when it finishes):
1. merge: kaggle-7b-r3's chosen adapter (step 436) merged into the full-precision Hugging Face
   base, one weight file at a time (nl2sql.train.gguf.merge_weights), into merged/;
2. convert: llama.cpp's convert_hf_to_gguf.py (commit pinned in BUILD_STATE, separate venv
   models/tools/gguf-venv, run from a scratch folder) to a bf16 GGUF;
3. quantize: llama-quantize to Q4_K_M (served) and Q8_0 (the quantisation check's reference);
4. serve folders gguf-<quant>/: model.gguf (a hard link) beside the merged model's config and
   tokenizer files, which scripts/score_heldout.py loads for the exported runs; the Ollama
   Modelfile (explicit chat template, PLAN §6) beside the Q4_K_M model;
5. ollama create nl2sql-7b-r3 (local; the model's blob must be the Q4_K_M file's sha256);
6. template check: for the first 20 Spider dev prompts, Ollama's prompt token count must equal
   the tokenizer chat template's (model unloaded between requests, so nothing is cached).
Record: runs/export/kaggle-7b-r3-step436.json and a copy beside the files (every input and
output sha256, tool versions, the code commit). Nothing is uploaded or published.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from score_heldout import (  # fmt: skip
    ADAPTERS,
    EXPORT_ROOT,
    EXPORTS,
    LLAMA_SERVER,
    REPO,
    base_files,
    checkpoints,
    export_folder,
    inside,
    llama_version,
    sha256,
)
from score_spider import ROOT, SPIDER, chosen_step

from nl2sql.evaluation.manifest import git_state
from nl2sql.train.gguf import QUANTS, export_commands, lora_pairs, merge_weights, modelfile
from nl2sql.train.spider_eval import load_spider_dev

SOURCE = "kaggle-7b-r3"
NAME = "nl2sql-7b-r3"
TOOLS = REPO / "models" / "tools"
VENV_PYTHON = TOOLS / "gguf-venv" / "bin" / "python"
CONVERT = TOOLS / "llama.cpp" / "convert_hf_to_gguf.py"
QUANTIZE = Path("/opt/homebrew/bin/llama-quantize")
OLLAMA = "http://127.0.0.1:11434"
RECORDS = REPO / "runs" / "export"
COPIED = ("config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json",
          "vocab.json", "merges.txt", "model.safetensors.index.json", "LICENSE")  # fmt: skip
SERVED = ("config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json",
          "vocab.json", "merges.txt")  # fmt: skip
CHECK_PROMPTS = 20
NUM_CTX = 8192


def tool(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
    """A fixed program with fixed or code-built arguments (never model output or user text)."""
    return subprocess.run(cmd, check=True, text=True, stdin=subprocess.DEVNULL, **kw)  # noqa: S603


def hf_base() -> tuple[Path, str]:
    manifest = json.loads((ADAPTERS / SOURCE / "run_manifest.json").read_text())
    name, revision = manifest["config"]["model_id"].split("/")[1], manifest["base_revision"]
    path = inside(REPO / "models" / "hf" / f"{name}@{revision[:12]}", REPO / "models" / "hf")
    if not (path / "model.safetensors.index.json").exists():
        raise SystemExit(f"full-precision base {path} is missing")
    return path, revision


def tensors(path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """A safetensors file's tensors and its metadata, as plain typed dicts."""
    import mlx.core as mx

    found = mx.load(str(path), return_metadata=True)
    if not (isinstance(found, tuple) and isinstance(found[0], dict)):
        raise SystemExit(f"{path}: not a safetensors file of named tensors")
    return dict(found[0]), {str(k): str(v) for k, v in dict(found[1]).items()}


def merge(base: Path, weights: Path, out: Path) -> dict[str, Any]:
    import mlx.core as mx

    done_dir = out / "merged"
    source = {"adapter_sha256": sha256(weights),
              "base_index_sha256": sha256(base / "model.safetensors.index.json")}  # fmt: skip
    if done_dir.exists():
        if json.loads((done_dir / "merge_source.json").read_text()) != source:
            raise SystemExit(f"{done_dir} was merged from another adapter or base; move it aside")
        return {"skipped": True}
    partial = out / "merged.partial"
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    peft = json.loads((weights.parent / "adapter_config.json").read_text())
    adapter, _ = tensors(weights)
    pairs, scale = lora_pairs(peft, adapter)
    index = json.loads((base / "model.safetensors.index.json").read_text())
    used: set[str] = set()
    for shard in sorted(set(index["weight_map"].values())):
        loaded, meta = tensors(inside(base / shard, base))
        merged, done = merge_weights(loaded, adapter, pairs, scale)
        if done & used:
            raise SystemExit(f"weights merged twice: {sorted(done & used)[:3]}")
        used |= done
        mx.save_safetensors(str(partial / shard), merged, metadata=meta)
        del loaded, merged
        mx.clear_cache()
        print(f"merged {shard}: {len(done)} adapted weights", flush=True)
    if used != set(pairs):
        raise SystemExit(f"{len(set(pairs) - used)} adapter pairs found no base weight")
    for name in COPIED:
        shutil.copyfile(base / name, partial / name)
    (partial / "merge_source.json").write_text(json.dumps(source, indent=2))
    partial.rename(done_dir)
    return {"skipped": False, "scale": scale, "pairs": len(pairs)}


def run_step(cmd: list[str], output: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Run one tool unless its output carries a finished .sha256 sidecar; time it."""
    sidecar = output.with_name(output.name + ".sha256")
    if output.exists() and sidecar.exists():
        return {"skipped": True}
    output.unlink(missing_ok=True)
    sidecar.unlink(missing_ok=True)
    start = time.time()
    with tempfile.TemporaryDirectory(prefix="nl2sql-gguf-") as scratch:
        tool(cmd, cwd=scratch, env=env)
    sidecar.write_text(sha256(output) + "\n")
    return {"skipped": False, "seconds": round(time.time() - start)}


def serve_folders(out: Path) -> None:
    for quant in QUANTS:
        folder = out / f"gguf-{quant}"
        folder.mkdir(exist_ok=True)
        target, link = out / f"{NAME}-{quant}.gguf", folder / "model.gguf"
        if link.exists() and not os.path.samefile(target, link):
            link.unlink()  # a link to an earlier quantisation
        if not link.exists():
            os.link(target, link)
        for name in SERVED:
            shutil.copyfile(out / "merged" / name, folder / name)
    (out / "gguf-Q4_K_M" / "Modelfile").write_text(modelfile("model.gguf", num_ctx=NUM_CTX))


def ollama_create(folder: Path, digest: str) -> dict[str, Any]:
    def blob() -> str | None:
        reply = httpx.post(f"{OLLAMA}/api/show", json={"model": NAME}, timeout=60)
        if reply.status_code != 200:
            return None
        for line in reply.json().get("modelfile", "").splitlines():
            if line.startswith("FROM ") and "sha256-" in line:
                return str(line.rsplit("sha256-", 1)[1].strip())
        return None

    skipped = blob() == digest
    if not skipped:
        tool(["ollama", "create", NAME, "-f", "Modelfile"], cwd=folder)
    if (found := blob()) != digest:
        raise SystemExit(f"Ollama's {NAME} blob {found} is not the Q4_K_M file {digest}")
    return {"model": NAME, "blob_sha256": digest, "skipped": skipped}


def template_check(folder: Path) -> dict[str, Any]:
    """Ollama's prompt token count against the chat template's, on Spider dev prompts."""
    from mlx_lm.utils import load_tokenizer

    tokenizer = load_tokenizer(folder, {"trust_remote_code": False})  # type: ignore[no-untyped-call]
    items = load_spider_dev(ROOT / SPIDER / "dev.json", ROOT, f"{SPIDER}/database")
    rows = []
    for item in items[:CHECK_PROMPTS]:
        ids = tokenizer.apply_chat_template(
            list(item.messages), tokenize=True, add_generation_prompt=True, return_dict=False
        )
        reply = httpx.post(f"{OLLAMA}/api/chat", timeout=300, json={
            "model": NAME, "messages": list(item.messages), "stream": False, "keep_alive": 0,
            "options": {"temperature": 0, "top_k": 1, "seed": 0, "num_predict": 400}})  # fmt: skip
        reply.raise_for_status()
        body = reply.json()
        rows.append({"id": item.id, "template_tokens": len(ids),
                     "ollama_prompt_tokens": body.get("prompt_eval_count"),
                     "answer": body.get("message", {}).get("content")})  # fmt: skip
    same = sum(r["template_tokens"] == r["ollama_prompt_tokens"] for r in rows)
    return {"prompts": len(rows), "same_token_count": same, "rows": rows}


def tool_versions() -> dict[str, str]:
    probe = ("import importlib.metadata as m; import json; print(json.dumps({p: m.version(p) "
             "for p in ('torch', 'transformers', 'numpy', 'sentencepiece', 'safetensors', "
             "'gguf')}))")  # fmt: skip
    venv = json.loads(tool([str(VENV_PYTHON), "-I", "-c", probe], capture_output=True).stdout)
    ollama = tool(["ollama", "--version"], capture_output=True).stdout.strip()
    git = ["git", "-C", str(CONVERT.parent), "rev-parse", "HEAD"]
    convert_commit = tool(git, capture_output=True).stdout.strip()
    return {"llama.cpp": llama_version(), "convert_commit": convert_commit,
            "convert_script_sha256": sha256(CONVERT), "ollama": ollama,
            **{f"venv {k}": v for k, v in venv.items()}}  # fmt: skip


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    step = chosen_step(SOURCE)
    if {s for src, s, _ in EXPORTS.values() if src == SOURCE} != {step}:
        raise SystemExit(f"score_heldout.EXPORTS does not name {SOURCE}'s chosen step {step}")
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("uncommitted changes: commit first, so the record names the code")
    weights = checkpoints(SOURCE)[0][step]
    if weights is None:
        raise SystemExit(f"{SOURCE} step {step} has no adapter file")
    base, revision = hf_base()
    out = inside(EXPORT_ROOT / f"{SOURCE}-step{step}", EXPORT_ROOT)
    out.mkdir(parents=True, exist_ok=True)
    cmds = export_commands(venv_python=VENV_PYTHON, convert=CONVERT, quantize=QUANTIZE,
                           out=out, name=NAME)  # fmt: skip
    steps: dict[str, Any] = {"merge": merge(base, weights, out)}
    offline = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    }  # nothing from the Hub
    steps["convert"] = run_step(cmds["convert"], out / f"{NAME}-bf16.gguf", env=offline)
    for quant in QUANTS:
        steps[f"quantize-{quant}"] = run_step(cmds[f"quantize-{quant}"],
                                              out / f"{NAME}-{quant}.gguf")  # fmt: skip
    serve_folders(out)
    files = {p.name: sha256(p) for p in sorted(out.glob("*.gguf"))}
    files |= {f"merged/{p.name}": sha256(p) for p in sorted((out / "merged").iterdir())}
    for name, digest in files.items():
        sidecar = out / f"{name}.sha256"
        if sidecar.exists() and sidecar.read_text().strip() != digest:
            raise SystemExit(f"{name} changed since it was written")
    for run, (_, _, quant) in EXPORTS.items():
        if sha256(export_folder(run) / "model.gguf") != files[f"{NAME}-{quant}.gguf"]:
            raise SystemExit(f"the served {quant} file is not the quantised one")
    q4 = files[f"{NAME}-Q4_K_M.gguf"]
    steps["ollama"] = ollama_create(out / "gguf-Q4_K_M", q4)
    steps["template_check"] = template_check(out / "gguf-Q4_K_M")
    sizes = {p.name: p.stat().st_size for p in sorted(out.glob("*.gguf"))}
    record = {
        "source_run": SOURCE, "step": step, "name": NAME,
        "inputs": {"base_model": str(base.relative_to(REPO)), "base_revision": revision,
                   "base_files": base_files(base), "adapter": str(weights.relative_to(REPO)),
                   "adapter_sha256": sha256(weights),
                   "adapter_config_sha256": sha256(weights.parent / "adapter_config.json")},
        "merge": "W + (lora_alpha / r) * B @ A in float32, cast to the base dtype (bf16), one "
        "weight file at a time (nl2sql.train.gguf); mlx-lm fuse needs the whole model in memory",
        "quantisation": "llama-quantize defaults, no importance matrix (imatrix)",
        "not_measured": "the merged bf16 model itself is not scored (15 GB; does not fit beside "
        "the 18 GB in use on this 24 GB Mac); Q8_0 is the nearest reference (user, 5 Dec)",
        "template_check_measures": "prompt token counts only (Ollama does not return the ids)",
        "commands": cmds, "steps": steps, "outputs_sha256": files,
        "sizes_bytes": sizes,
        "modelfile": (out / "gguf-Q4_K_M" / "Modelfile").read_text(),
        "llama_server": str(LLAMA_SERVER), "versions": tool_versions(),
        "code_commit": commit, "code_dirty": dirty,
        "code_files": {f: sha256(REPO / f) for f in ("scripts/export_gguf.py",
                                                     "src/nl2sql/train/gguf.py",
                                                     "scripts/score_heldout.py")},
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
    }  # fmt: skip
    RECORDS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record, indent=2)
    (RECORDS / f"{SOURCE}-step{step}.json").write_text(text)
    (out / "export.json").write_text(text)
    check = steps["template_check"]
    q4_gb, q8_gb = sizes[f"{NAME}-Q4_K_M.gguf"] / 1e9, sizes[f"{NAME}-Q8_0.gguf"] / 1e9
    same, total = check["same_token_count"], check["prompts"]
    print(f"exported {NAME}: Q4_K_M {q4_gb:.2f} GB, Q8_0 {q8_gb:.2f} GB; Ollama template "
          f"check {same}/{total} prompts same token count")  # fmt: skip
    return 0 if same == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
