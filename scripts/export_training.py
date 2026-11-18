"""Write the training files for Kaggle (7B) and mlx-lm on the Mac (3B, 1.5B): slice 4.1.

    uv run python scripts/export_training.py

Output in data/kaggle/ (gitignored; never committed). See nl2sql.train.export.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from nl2sql.evaluation.manifest import git_state
from nl2sql.train.export import export

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
SEED = 20261119
DROP_SHARE = 0.2  # each optional prompt part is left out in about one example in five
HELDOUT = 100  # PLAN §6: checkpoints are scored on 100 held-out examples


def main() -> int:
    out = DATA / "kaggle"
    manifest = export(DATA / "final", DATA, out, seed=SEED, drop_share=DROP_SHARE,
                      heldout_size=HELDOUT)  # fmt: skip
    commit, dirty = git_state(REPO)
    manifest |= {"code_commit": commit, "code_dirty": dirty,
                 "created": datetime.now(UTC).isoformat(timespec="seconds")}  # fmt: skip
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: manifest[k] for k in ("prompt_version", "counts", "code_dirty")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
