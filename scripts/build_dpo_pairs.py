"""Phase 9 slice 9.3: preference pairs for a DPO step on the 7B adapter (approved 3 Dec).

    uv run python scripts/build_dpo_pairs.py      # -> data/kaggle_dpo_v1/ (gitignored)

Train pairs come from the round-3 training set (data/final_v3/train.jsonl, the data the adapter
was trained on); eval pairs from its validation split (data/final_v3/val.jsonl), whose databases
share none with training, so the eval reward accuracy is not memorised preference. Two kinds:

- near-miss reads: nl2sql.train.near_miss makes one-step changes of the gold query (both
  directions where they exist: conditions dropped or AND/OR swapped or = made <>, DISTINCT
  removed or added, aggregates and comparisons swapped, a sort flipped under LIMIT, LEFT made
  inner) and keeps those that run through the read executor and return a different result. One
  per example, the least used kind first, with drop_condition capped at 25% of these pairs so
  "longer wins" is not what the pairs teach (MLE review). Gold and near miss are rendered by the
  same code (near_miss.canonical), so they differ in meaning and not in formatting;
- retain pairs (12%): for clarify and refuse examples the trained answer is preferred over
  answering with SQL anyway (a plain read of the schema's first table, checked to run), so the
  step keeps the model's asking back and refusing (MLE review: no retain term otherwise).

Each pair is the run-time prompt (full schema, keys and example values, as the pipeline serves
it) in TRL's conversational preference format. Pairs longer than MAX_TOKENS with the base
model's own tokenizer (read locally) are dropped and counted, so nothing is truncated on the T4.
The pairs are off-policy (made by code, not sampled from the model); the manifest says so. The
folder also holds the notebook, the round-3 SFT adapter (adapter-sft/) and a manifest with
counts, sha256 of every input, output and code file, and the code commit (refused if dirty).
Upload the folder as a private Kaggle dataset (the user's step).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

from nl2sql.data.records import Example, load_jsonl
from nl2sql.evaluation.manifest import git_state
from nl2sql.executor.sqlite_read import ReadRefused, run_read
from nl2sql.train.near_miss import canonical, near_misses, pick
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_prompt

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
TRAIN = DATA / "final_v3" / "train.jsonl"
VAL = DATA / "final_v3" / "val.jsonl"
OUT = DATA / "kaggle_dpo_v1"
NOTEBOOK = REPO / "notebooks" / "kaggle_dpo.ipynb"
ADAPTER = REPO / "models" / "adapters" / "kaggle-7b-r3" / "adapter"  # the round-3 SFT adapter
ADAPTER_FILES = ("adapter_config.json", "adapter_model.safetensors")
TOKENIZER = REPO / "models" / "hf" / "Qwen2.5-Coder-7B-Instruct@c03e6d358207"
CODE = ("src/nl2sql/train/near_miss.py", "scripts/build_dpo_pairs.py", "notebooks/kaggle_dpo.ipynb")
SEED = 20261203
READ_PAIRS = 2100
RETAIN_PAIRS = 290  # about 12% of all train pairs
DROP_CONDITION_SHARE = 0.25
MAX_TOKENS = 1536  # prompt plus answer; longer pairs are dropped (T4 memory, no truncation)

Pair = dict[str, Any]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def db_of(e: Example) -> Path:
    db = (DATA / e.db_path).resolve()
    if not db.is_relative_to(DATA.resolve()):
        raise SystemExit(f"{e.id}: database outside data/")
    return db


def pair(e: Example, db: Path, kind: str, chosen: str, rejected: str) -> Pair:
    system, user = build_prompt(db, e.question, hints=e.hints)
    if system != SYSTEM_PROMPT:
        raise SystemExit("the system prompt differs from training")
    return {"id": e.id, "kind": kind,
            "prompt": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "chosen": [{"role": "assistant", "content": chosen}],
            "rejected": [{"role": "assistant", "content": rejected}]}  # fmt: skip


def read_pairs(examples: list[Example], limit: int, available: Counter[str]) -> list[Pair]:
    cap = {"drop_condition": int(limit * DROP_CONDITION_SHARE)}
    used: dict[str, int] = {}
    out = []
    for e in examples:
        if len(out) >= limit:
            break
        db = db_of(e)
        gold = canonical(db, e.target)
        kept = near_misses(db, e.target) if gold is not None else []
        available.update({k for k, _ in kept})
        chosen = pick(kept, used, cap, f"{SEED}:{e.id}")
        if chosen is None:
            continue
        used[chosen[0]] = used.get(chosen[0], 0) + 1
        out.append(pair(e, db, chosen[0], f"SQL: {gold}", f"SQL: {chosen[1]}"))
    return out


def retain_pairs(examples: list[Example], limit: int) -> list[Pair]:
    out = []
    for e in examples:
        if len(out) >= limit:
            break
        db = db_of(e)
        try:
            first = run_read(db, "SELECT name FROM sqlite_master WHERE type = 'table' "
                                 "AND name NOT LIKE 'sqlite_%' ORDER BY rowid LIMIT 1")  # fmt: skip
            table = str(first.rows[0][0])
            quoted = table.replace('"', '""')  # a name from the database's own catalogue
            sql = f'SELECT * FROM "{quoted}"'  # noqa: S608 - still run only through run_read
            run_read(db, sql)
        except (ReadRefused, IndexError):
            continue
        out.append(pair(e, db, f"retain_{e.action}", e.target_line(), f"SQL: {sql}"))
    return out


def main() -> int:
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit first: the manifest names the code that made the pairs")
    os.environ["HF_HUB_OFFLINE"] = "1"
    from transformers import AutoTokenizer

    tok = AutoTokenizer.from_pretrained(str(TOKENIZER))
    rng = random.Random(SEED)  # noqa: S311 - a reproducible order, not a secret
    sets: dict[str, list[Example]] = {"train": load_jsonl(TRAIN), "eval": load_jsonl(VAL)}
    for rows in sets.values():
        rng.shuffle(rows)
    available: dict[str, Counter[str]] = {"train": Counter(), "eval": Counter()}
    built: dict[str, list[Pair]] = {}
    for name, rows in sets.items():
        scale = 1.0 if name == "train" else 0.06
        reads = [e for e in rows if e.category == "read" and e.action == "sql"]
        asks = [e for e in rows if e.action in ("clarify", "refuse")]
        built[name] = (read_pairs(reads, int(READ_PAIRS * scale), available[name])
                       + retain_pairs(asks, int(RETAIN_PAIRS * scale)))  # fmt: skip
    too_long: dict[str, int] = {}
    for name, rows in built.items():
        keep = []
        for p in rows:
            n = max(len(tok.apply_chat_template(p["prompt"] + p[side], tokenize=True))
                    for side in ("chosen", "rejected"))  # fmt: skip
            if n <= MAX_TOKENS:
                keep.append(p)
        too_long[name] = len(rows) - len(keep)
        built[name] = keep
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    for name, file in (("train", "pairs.jsonl"), ("eval", "eval_pairs.jsonl")):
        (OUT / file).write_text("".join(json.dumps(p, ensure_ascii=False) + "\n"
                                        for p in built[name]))  # fmt: skip
    shutil.copy2(NOTEBOOK, OUT / NOTEBOOK.name)
    (OUT / "adapter-sft").mkdir()
    for name in ADAPTER_FILES:
        shutil.copy2(ADAPTER / name, OUT / "adapter-sft" / name)
    targets = {e.id: e.target_line() for e in sets["train"]}
    manifest = {
        "slice": "9.3", "seed": SEED, "prompt_version": PROMPT_VERSION,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "code_commit": commit, "code_files": {f: sha256(REPO / f) for f in CODE},
        "inputs": {"train": sha256(TRAIN), "val": sha256(VAL)},
        "max_tokens": MAX_TOKENS, "dropped_too_long": too_long,
        "drop_condition_cap_share": DROP_CONDITION_SHARE,
        "counts": {n: len(p) for n, p in built.items()},
        "kinds": {n: dict(sorted(Counter(p["kind"] for p in rows).items()))
                  for n, rows in built.items()},
        "near_misses_available_by_kind": {n: dict(sorted(c.items())) for n, c in available.items()},
        "train_chosen_differs_from_sft_target": sum(
            p["chosen"][0]["content"] != targets.get(p["id"]) for p in built["train"]
            if not p["kind"].startswith("retain")),
        "on_policy": False,
        "note": "pairs are made by code, not sampled from the model (off-policy)",
        "outputs": {n: sha256(OUT / n) for n in ("pairs.jsonl", "eval_pairs.jsonl",
                                                  NOTEBOOK.name)},
        "adapter_sha256": {n: sha256(OUT / "adapter-sft" / n) for n in ADAPTER_FILES},
    }  # fmt: skip
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    shown = ("counts", "kinds", "dropped_too_long", "train_chosen_differs_from_sft_target")
    print(json.dumps({k: manifest[k] for k in shown}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
