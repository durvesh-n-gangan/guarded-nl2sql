"""Check the sealed test set (PLAN.md §7, slice 4.11) without showing its items.

    uv run python scripts/check_sealed.py                 # counts and ids only (any session)
    uv run python scripts/check_sealed.py --detail        # with messages (drafting/review agents)
    uv run python scripts/check_sealed.py --draft         # before the review (agent_reviewed
                                                           # not yet required)
    uv run python scripts/check_sealed.py probe <db> "SQL"  # agents: run one statement on a
                                                           # fresh copy of a sealed database

Checks: the file loads; the mix (90 reads, 50 writes, 30 ambiguous, 30 unanswerable; reads per
difficulty, writes per kind); every item is on a sealed database; every gold runs through the
executor, reads return rows, writes change the database, nothing depends on the clock;
overlap with the development set, Spider and the training data (data/final, final_v2,
final_v3), as counts. The cross-engine check (SQLite against MySQL) runs in
`scripts/score_own.py --items sealed --gold`.

Without --detail the output holds only counts, item ids, line numbers and fixed reason words,
so the session that trains the models can run it without reading the set. Exit 1 on any
problem.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from nl2sql import sample_dbs  # noqa: E402
from nl2sql.data.records import load_jsonl  # noqa: E402
from nl2sql.data.schema_text import read_schema  # noqa: E402
from nl2sql.data.split import SHARED_TABLES, leak_check  # noqa: E402
from nl2sql.evaluation.items import load_items  # noqa: E402
from nl2sql.evaluation.review_sheet import _table, _write_effect  # noqa: E402
from nl2sql.evaluation.runner import validate_gold  # noqa: E402
from nl2sql.evaluation.sealed_check import (  # noqa: E402
    gold_problems,
    load_quietly,
    mix_problems,
    overlap_counts,
)
from nl2sql.executor.sqlite_read import ReadRefused, run_read  # noqa: E402
from nl2sql.sealed_dbs import SEALED_DATABASES  # noqa: E402

ITEMS = REPO / "eval" / "items" / "sealed_v1.jsonl"
DEV_ITEMS = REPO / "eval" / "items" / "own_v1.jsonl"
SPIDER = REPO / "data" / "raw" / "spider" / "spider_data"
FINALS = ("final", "final_v2", "final_v3")


def probe(db: str, sql: str) -> int:
    if db not in SEALED_DATABASES:
        raise SystemExit(f"not a sealed database: {db!r} (known: {sorted(SEALED_DATABASES)})")
    with tempfile.TemporaryDirectory(prefix="nl2sql-sealed-probe-") as tmp:
        path = sample_dbs.build_sqlite(db, Path(tmp) / f"{db}.db")
        try:
            result = run_read(path, sql)
        except ReadRefused as exc:
            try:
                print("\n".join(_write_effect(path, sql)))
            except Exception as write_exc:  # noqa: BLE001 - shown to the agent as is
                print(f"refused as a read: {exc}\nrefused as a write: {write_exc}")
                return 1
            return 0
        print("\n".join(_table(result)))
        print(f"({len(result.rows)} row(s){', truncated' if result.truncated else ''})")
    return 0


def training_overlap(questions: list[str], tables: set[str]) -> dict[str, dict[str, int]]:
    """The phase 3 leak check of each training set against the sealed items, as counts."""
    out: dict[str, dict[str, int]] = {}
    for name in FINALS:
        files = [REPO / "data" / name / f for f in ("train.jsonl", "val.jsonl")]
        if missing := [str(f.relative_to(REPO)) for f in files if not f.exists()]:
            raise SystemExit(f"leak check: training files missing: {missing}")
        examples = [e for f in files for e in load_jsonl(f)]
        table_sets: dict[str, set[str]] = {}
        for e in examples:
            if e.db_id not in table_sets:
                schema = read_schema(REPO / "data" / e.db_path)
                table_sets[e.db_id] = {t.name.lower() for t in schema}
        _, _, report = leak_check(
            examples, dev_dbs=set(), dev_questions=set(), own_questions=questions,
            own_dbs=set(SEALED_DATABASES), own_tables=tables, table_sets=table_sets,
        )  # fmt: skip
        out[name] = {"checked": report["checked"], "leaks": sum(report["dropped"].values()),
                     **report["dropped"]}  # fmt: skip
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--detail", action="store_true", help="show messages (agents only)")
    parser.add_argument("--draft", action="store_true",
                        help="before the review: do not require every item agent_reviewed")
    parser.add_argument("command", nargs="?", choices=["probe"])
    parser.add_argument("args", nargs="*")
    args = parser.parse_args()
    if args.command == "probe":
        if len(args.args) != 2:
            raise SystemExit('usage: check_sealed.py probe <db> "SQL"')
        return probe(*args.args)

    print(f"sealed databases: {sorted(SEALED_DATABASES)}")
    if not ITEMS.exists():
        print(f"{ITEMS.relative_to(REPO)}: missing")
        return 1
    print(f"items sha256: {hashlib.sha256(ITEMS.read_bytes()).hexdigest()}")
    items, error = load_quietly(ITEMS)
    if items is None:
        print(f"load failed at {error}")
        if args.detail:
            try:
                load_items(ITEMS)
            except Exception as exc:  # noqa: BLE001
                print(f"  {exc}")
        return 1
    print(f"items: {len(items)}")
    failed = False

    problems = mix_problems(items, sealed_names=SEALED_DATABASES)
    print("mix: " + ("ok" if not problems else "; ".join(problems)))
    failed |= bool(problems)

    gold = gold_problems(items)
    print(f"gold problems: {len(gold)}")
    for item_id, reason in sorted(gold.items()):
        print(f"  {item_id}: {reason}")
        if args.detail:
            item = next(i for i in items if i.id == item_id)
            try:
                validate_gold([item])
            except Exception as exc:  # noqa: BLE001
                print(f"    {exc}")
    failed |= bool(gold)

    questions = [i.question for i in items]
    tables = {t.name.lower() for d in SEALED_DATABASES.values() for t in d.tables}
    dev_items = load_items(DEV_ITEMS)
    dev_tables = {t.name.lower() for d in sample_dbs.DATABASES.values() for t in d.tables}
    against_dev = overlap_counts(
        sealed_questions=questions, sealed_tables=tables, sealed_dbs=set(SEALED_DATABASES),
        other_questions=[i.question for i in dev_items], other_tables=dev_tables,
        other_dbs=set(sample_dbs.DATABASES),
    )  # fmt: skip
    print(f"overlap with the development set: {against_dev}")
    failed |= bool(against_dev["near_questions"] or against_dev["shared_database_names"])

    spider_q = [r["question"] for f in ("train_spider.json", "train_others.json", "dev.json")
                for r in json.loads((SPIDER / f).read_text())]  # fmt: skip
    spider_schemas = json.loads((SPIDER / "tables.json").read_text())
    spider_tables = {t.lower() for s in spider_schemas for t in s["table_names_original"]}
    against_spider = overlap_counts(
        sealed_questions=questions, sealed_tables=tables, sealed_dbs=set(SEALED_DATABASES),
        other_questions=spider_q, other_tables=spider_tables,
        other_dbs={s["db_id"] for s in spider_schemas},
    )  # fmt: skip
    per_db = {name: {t.name.lower() for t in d.tables} for name, d in SEALED_DATABASES.items()}
    close = sum(
        len(per_db[name] & {t.lower() for t in s["table_names_original"]}) >= SHARED_TABLES
        for name in per_db for s in spider_schemas
    )  # fmt: skip
    against_spider["spider_dbs_sharing_3_tables"] = close
    print(f"overlap with Spider (train and dev): {against_spider}")
    failed |= bool(against_spider["near_questions"] or against_spider["shared_database_names"]
                   or close)  # fmt: skip

    leaks = training_overlap(questions, tables)
    print(f"training-data leak check against the sealed items: {leaks}")
    failed |= any(v["leaks"] for v in leaks.values())

    reviewed = sum(i.agent_reviewed for i in items)
    print(f"agent_reviewed: {reviewed} of {len(items)}")
    failed |= not args.draft and reviewed < len(items)

    print("RESULT: " + ("PROBLEMS" if failed else "ok"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
