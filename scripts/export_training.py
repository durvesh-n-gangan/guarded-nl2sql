"""Write the training files for Kaggle (7B) and mlx-lm on the Mac (3B, 1.5B): slice 4.1.

    uv run python scripts/export_training.py

Output in data/kaggle/ (gitignored; never committed). See nl2sql.train.export.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from nl2sql.evaluation.manifest import git_state
from nl2sql.train.export import export
from nl2sql.train.runbook import code_sha256

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
SEED = 20261119
DROP_SHARE = 0.2  # each optional prompt part is left out in about one example in five
HELDOUT = 100  # PLAN §6: checkpoints are scored on 100 held-out examples


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--round", type=int, choices=(1, 2, 3), default=1,
                        help="2: data/final_v2 -> data/kaggle_v2 (slice 4.7, PLAN §5 mix change); "
                        "3: data/final_v3 -> data/kaggle_v3 (slice 4.8, own reads)")
    args = parser.parse_args()
    src, out = {1: (DATA / "final", DATA / "kaggle"),
                2: (DATA / "final_v2", DATA / "kaggle_v2"),
                3: (DATA / "final_v3", DATA / "kaggle_v3")}[args.round]  # fmt: skip
    manifest = export(src, DATA, out, seed=SEED, drop_share=DROP_SHARE,
                      heldout_size=HELDOUT)  # fmt: skip
    # The notebooks import the project's pure-Python helpers from the uploaded folder (4.2).
    code = out / "code" / "nl2sql"
    shutil.rmtree(code, ignore_errors=True)
    shutil.copytree(REPO / "src" / "nl2sql", code, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(REPO / "notebooks" / "kaggle_train.ipynb", out / "kaggle_train.ipynb")
    notebook = out / "kaggle_train.ipynb"
    commit, dirty = git_state(REPO)
    manifest |= {"code_commit": commit, "code_dirty": dirty,
                 "code_files": len(list(code.rglob("*.py"))),
                 "code_sha256": code_sha256(code, relative_to=out),
                 "notebook_sha256": hashlib.sha256(notebook.read_bytes()).hexdigest(),
                 "created": datetime.now(UTC).isoformat(timespec="seconds"),
                 "round": args.round, "source": str(src.relative_to(REPO))}  # fmt: skip
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: manifest[k] for k in ("prompt_version", "counts", "code_dirty")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
