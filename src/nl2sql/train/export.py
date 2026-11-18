"""Training files for both trainers (Unsloth/TRL on Kaggle, mlx-lm on the Mac; slice 4.1).

From data/final, writes into ``out``:

- ``train.jsonl`` and ``valid.jsonl``: one ``{"messages": [system, user, assistant]}`` per
  line, the chat format both trainers read (mlx-lm needs exactly these two file names).
  Optional prompt parts are left out at random (``prompt.to_messages``), seeded per example.
- ``heldout.jsonl``: a fixed sample of validation examples for scoring checkpoints by
  execution (PLAN §6), with the full run-time prompt (nothing left out) and the target.
  Drawn round-robin across categories so reads, writes, clarifications and refusals are
  all present.
- ``dbs/``: the databases the held-out examples need, at their data-root relative paths.
- ``index.jsonl``: id, split, source, category and the parts left out, per example.
- ``manifest.json``: prompt version, seed, share, counts, and sha256 of inputs and outputs.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nl2sql.data.records import Example, load_jsonl
from nl2sql.data.schema_text import SCHEMA_FORMAT
from nl2sql.data.split import base_db
from nl2sql.train.prompt import PROMPT_VERSION, SYSTEM_PROMPT, to_messages


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


# Held-out mix for checkpoint selection (mle-reviewer, 19 Nov): mostly execution-scored reads
# and writes, refusals and clarifications as a guard, a capped number per source database
# and category. The validation reads come from only 5 Spider databases, so the cap limits
# domination but cannot add variety; final numbers come from the test sets, not from this.
HELDOUT_SHARES = {"read": 0.4, "write": 0.4, "refuse": 0.1, "clarify": 0.1}
MAX_PER_DB = 12  # per source database and category


def _key(seed: int, salt: str, example_id: str) -> str:
    return hashlib.sha256(f"{seed}:{salt}:{example_id}".encode()).hexdigest()


def _heldout(val: Sequence[Example], size: int, seed: int) -> list[Example]:
    """A fixed, stratified draw: category quotas first, at most ``MAX_PER_DB`` per source
    database and category, then any shortfall filled from what is left in hash order."""
    ordered = sorted(val, key=lambda e: _key(seed, "heldout", e.id))
    per_db: Counter[str] = Counter()
    chosen: list[Example] = []

    def take(pool: Sequence[Example], n: int) -> None:
        for e in pool:
            if n <= 0 or len(chosen) >= size:
                return
            slot = f"{base_db(e)}|{e.category}"
            if e in chosen or per_db[slot] >= MAX_PER_DB:
                continue
            chosen.append(e)
            per_db[slot] += 1
            n -= 1

    for category, share in HELDOUT_SHARES.items():
        take([e for e in ordered if e.category == category], round(size * share))
    take(ordered, size - len(chosen))
    return chosen


def export(
    final_dir: Path,
    data_root: Path,
    out: Path,
    *,
    seed: int,
    drop_share: float,
    heldout_size: int,
) -> dict[str, Any]:
    train = load_jsonl(final_dir / "train.jsonl")
    val = load_jsonl(final_dir / "val.jsonl")
    out.mkdir(parents=True, exist_ok=True)
    index: list[dict[str, Any]] = []
    dropped: Counter[str] = Counter()
    for split, examples, name in (("train", train, "train.jsonl"), ("valid", val, "valid.jsonl")):
        rows = []
        # Seeded shuffle: data/final is grouped by source, and a trainer that reads only the
        # first validation batches would otherwise see Spider reads alone.
        for e in sorted(examples, key=lambda e: _key(seed, "order", e.id)):
            rng = random.Random(f"{seed}:{e.id}")  # noqa: S311 - reproducible, not security
            f = to_messages(e, data_root, rng, drop_share=drop_share)
            rows.append({"messages": f.messages})
            dropped.update(f"{split}:{part}" for part in f.dropped)
            index.append({"id": e.id, "split": split, "source": e.source,
                          "category": e.category, "dropped": list(f.dropped)})  # fmt: skip
        _write_jsonl(out / name, rows)

    held = _heldout(val, heldout_size, seed)
    held_rows = []
    for e in held:
        f = to_messages(e, data_root, random.Random(0), drop_share=0.0)  # noqa: S311
        held_rows.append({"id": e.id, "db_path": e.db_path, "category": e.category,
                          "write_kind": e.write_kind, "action": e.action,
                          "messages": f.messages[:2], "target": e.target})  # fmt: skip
        dest = out / "dbs" / e.db_path
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(data_root / e.db_path, dest)
    _write_jsonl(out / "heldout.jsonl", held_rows)
    _write_jsonl(out / "index.jsonl", index)

    names = ("train.jsonl", "valid.jsonl", "heldout.jsonl", "index.jsonl")
    # Prompts depend on database contents (example values), so the databases are hashed too.
    all_dbs = sorted({e.db_path for e in [*train, *val]})
    combined = hashlib.sha256(
        "".join(f"{p}:{_sha256(data_root / p)}\n" for p in all_dbs).encode()
    ).hexdigest()
    manifest: dict[str, Any] = {
        "prompt_version": PROMPT_VERSION,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "schema_format": SCHEMA_FORMAT,
        "seed": seed,
        "drop_share": drop_share,
        "dropped": dict(sorted(dropped.items())),
        "heldout_rule": {"shares": HELDOUT_SHARES, "max_per_db": MAX_PER_DB,
                         "by_category": dict(Counter(e.category for e in held))},
        "databases": {"count": len(all_dbs), "combined_sha256": combined},
        "counts": {"train": len(train), "valid": len(val), "heldout": len(held)},
        "inputs": {"train": _sha256(final_dir / "train.jsonl"),
                   "val": _sha256(final_dir / "val.jsonl")},
        "outputs": {n: _sha256(out / n) for n in names},
        "heldout_dbs": {p: _sha256(out / "dbs" / p) for p in sorted({e.db_path for e in held})},
    }  # fmt: skip
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest
