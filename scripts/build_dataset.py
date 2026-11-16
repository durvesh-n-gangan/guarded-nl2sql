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


GRETEL = RAW / "gretel"
GRETEL_FILES = {"train": "synthetic_text_to_sql_train.snappy.parquet",
                "test": "synthetic_text_to_sql_test.snappy.parquet"}  # fmt: skip


def stage_gretel() -> dict[str, object]:
    import pyarrow.parquet as pq

    from nl2sql.data.gretel import WRITE_TASKS, convert_row
    from nl2sql.data.records import Dropped, Example
    from nl2sql.data.stage import write_stage

    kept: list[Example] = []
    dropped: list[Dropped] = []
    rows_total = reads_skipped = 0
    for split, name in GRETEL_FILES.items():
        for row in pq.read_table(GRETEL / name).to_pylist():
            rows_total += 1
            if row["sql_task_type"] not in WRITE_TASKS:
                reads_skipped += 1  # reads come from Spider (PLAN.md §5); not drops
                continue
            result = convert_row(row, split, DATA, DATA / "built")
            if isinstance(result, Example):
                kept.append(result)
            else:
                dropped.append(result)
    inputs = [GRETEL / n for n in GRETEL_FILES.values()]
    extra = {
        "rows_total": rows_total,
        "reads_skipped": reads_skipped,
        "names_table": sum(bool(e.meta["names_table"]) for e in kept),
        "no_where_update_or_delete": sum(
            e.write_kind in ("update", "delete") and not e.meta["has_where"] for e in kept
        ),
    }
    return write_stage(WORK, "gretel", kept, dropped, inputs, extra, DATA)


def stage_dedupe() -> dict[str, object]:
    """Spider reads first, then Gretel writes: the first of a duplicate group is kept."""
    from nl2sql.data.dedupe import dedupe
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage

    sources = [WORK / "spider.jsonl", WORK / "gretel.jsonl"]
    examples = [e for path in sources for e in load_jsonl(path)]
    kept, dropped, extra = dedupe(examples)
    return write_stage(WORK, "dedupe", kept, dropped, sources, extra, DATA)


STAGES: dict[str, Callable[[], dict[str, object]]] = {
    "spider": stage_spider,
    "gretel": stage_gretel,
    "dedupe": stage_dedupe,
}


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
