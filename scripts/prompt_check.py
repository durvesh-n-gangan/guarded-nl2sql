"""Checks that a scored Spider run's prompts are the ones the current code builds (phase 5).

A report that splits a run's answers by prompt (slices 5.3, 5.4) is only right if the current
code builds the same prompts the run was scored on. scripts/score_spider.py records
``prompts_sha256`` from slice 5.4 on; for an earlier run, the prompts are rebuilt from a
temporary git worktree at the run's recorded commit and compared.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from score_heldout import REPO

from nl2sql.train.heldout import HeldoutItem

_BUILD = """
import hashlib, json, sys
from pathlib import Path
from nl2sql.train.spider_eval import load_spider_dev
root, spider, context = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
items = load_spider_dev(root / spider / "dev.json", root, f"{spider}/database", context=context)
text = json.dumps([list(i.messages) for i in items], sort_keys=True)
print(hashlib.sha256(text.encode()).hexdigest())
"""


def prompts_sha256(items: Sequence[HeldoutItem]) -> str:
    text = json.dumps([list(i.messages) for i in items], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def prompts_at(commit: str, root: Path, spider: str, context: str) -> str:
    """The prompts' sha256 as the code at ``commit`` builds them (a detached worktree; the
    data is read from ``root``, outside it)."""
    with tempfile.TemporaryDirectory() as scratch:
        tree = Path(scratch) / "tree"
        git = ["git", "-C", str(REPO)]
        subprocess.run([*git, "worktree", "add", "--detach", str(tree), commit],  # noqa: S603
                       check=True, capture_output=True)  # fmt: skip
        try:
            out = subprocess.run(  # noqa: S603 - fixed code, our own interpreter
                [sys.executable, "-c", _BUILD, str(root), spider, context],
                check=True, capture_output=True, text=True,
                env={**os.environ, "PYTHONPATH": str(tree / "src")},
            )  # fmt: skip
        finally:
            subprocess.run([*git, "worktree", "remove", "--force", str(tree)],  # noqa: S603
                           check=True, capture_output=True)  # fmt: skip
    return out.stdout.strip()


def same_prompts(record: dict[str, object], current: str, root: Path, spider: str) -> bool:
    inputs = record["inputs"]
    assert isinstance(inputs, dict)
    recorded = inputs.get("prompts_sha256")
    if recorded is None:
        context = inputs["context"]["name"]
        recorded = prompts_at(str(inputs["code_commit"]), root, spider, context)
    return recorded == current
