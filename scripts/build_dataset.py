"""Build the phase 3 training data, one stage at a time (PLAN.md §5; BUILD_STATE.md phase 3).

Stages write to data/work/ (gitignored); each records its inputs (nl2sql.data.stage).
Usage: uv run python scripts/build_dataset.py <stage> [<stage> ...]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
RAW = DATA / "raw"
WORK = DATA / "work"
SPIDER = RAW / "spider" / "spider_data"


def stage_spider() -> dict[str, object]:
    from nl2sql.data.spider import convert_spider
    from nl2sql.data.stage import write_stage

    kept, dropped = convert_spider(SPIDER, DATA)
    inputs = [RAW / "spider" / "spider_data.zip", SPIDER / "train_spider.json",
              SPIDER / "train_others.json"]  # fmt: skip
    from nl2sql.executor.sqlite_read import run_read

    limits = {"max_rows": run_read.__kwdefaults__["max_rows"],  # type: ignore[index]
              "timeout_s": run_read.__kwdefaults__["timeout_s"]}  # type: ignore[index]  # fmt: skip
    return write_stage(WORK, "spider", kept, dropped, inputs, {"read_limits": limits}, DATA)


STAGES: dict[str, Callable[[], dict[str, object]]] = {"spider": stage_spider}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stages", nargs="+", choices=sorted(STAGES))
    args = parser.parse_args(argv)
    for name in args.stages:
        stats = STAGES[name]()
        summary = {k: stats[k] for k in ("stage", "kept", "dropped", "by_category", "databases")}
        print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
