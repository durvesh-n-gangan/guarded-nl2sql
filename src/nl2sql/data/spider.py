"""Spider train -> read examples (PLAN.md §5 "Read queries"; phase 3 slice 3.1).

Every query runs through the executor's read path (``run_read``: gate, read-only connection,
per-tier authorizer, time limit), twice: as Spider wrote it and as normalised
(nl2sql.data.sqlnorm). An example is kept only if
- both runs succeed (the gate and engine accept it as a plain read),
- the result is not empty (Arctic dropped empty-result examples: they teach nothing about
  whether the query is right), and
- the normalised query returns exactly the same rows (in order, if the query orders them).
Each dropped question is returned with its reason, so the counts can be reported.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from functools import lru_cache
from pathlib import Path

from nl2sql import gate
from nl2sql.data.records import Dropped, Example
from nl2sql.data.schema_text import SchemaUnsafe, read_schema
from nl2sql.data.sqlnorm import NormaliseError, normalise, outer_ordered
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read

TRAIN_FILES = ("train_spider.json", "train_others.json")
_DB_ID = re.compile(r"[A-Za-z0-9_]{1,64}")


def _same(a: ReadResult, b: ReadResult, ordered: bool) -> bool:
    # SQLite names an unaliased expression column after its text, spacing included.
    if [c.replace(" ", "") for c in a.columns] != [c.replace(" ", "") for c in b.columns]:
        return False
    if ordered:
        return a.rows == b.rows
    return Counter(a.rows) == Counter(b.rows)


@lru_cache(maxsize=512)
def names_of(db_path: Path) -> frozenset[str]:
    return frozenset(
        name for t in read_schema(db_path) for name in (t.name, *(c.name for c in t.columns))
    )


@lru_cache(maxsize=512)
def gate_schema(db_path: Path) -> gate.Schema:
    tables = read_schema(db_path)
    return gate.Schema(
        tables=frozenset(t.name.lower() for t in tables),
        keys={
            t.name.lower(): tuple(c.name.lower() for c in t.columns if c.primary_key)
            for t in tables
        },
    )


def convert_one(
    example_id: str,
    db_id: str,
    question: str,
    sql: str,
    db: Path,
    rel: str,
    source_file: str = "",
    source_index: int = -1,
) -> Example | Dropped:
    def drop(reason: str) -> Dropped:
        return Dropped(example_id, db_id, question, sql, reason)

    try:
        names = names_of(db)
        schema = gate_schema(db)
    except (SchemaUnsafe, sqlite3.Error, ValueError) as exc:
        return drop(f"schema unreadable: {exc}")
    try:
        original = run_read(db, sql)
    except ReadRefused as exc:
        return drop(f"refused: {exc}")
    if not original.rows:
        return drop("empty result")
    try:
        target = normalise(sql, names)
        normalised = run_read(db, target)
        decision = gate.check(target, schema)
    except NormaliseError as exc:
        return drop(f"normalise: {exc}")
    except ReadRefused as exc:
        return drop(f"normalised query refused: {exc}")
    except gate.GateRejected as exc:  # pragma: no cover - run_read gated the same text
        return drop(f"normalised query refused: {exc.reason}")
    if original.truncated or normalised.truncated:
        return drop("truncated result: not verifiable")
    if not _same(original, normalised, ordered=outer_ordered(target)):
        return drop("normalised query returns different rows")
    return Example(
        id=example_id,
        source="spider",
        db_id=db_id,
        db_path=rel,
        question=" ".join(question.split()),
        category="read",
        action="sql",
        target=target,
        used_tables=tuple(sorted(decision.tables_read - decision.cte_names)),
        meta={
            "original_sql": sql,
            "gold_rows": len(original.rows),
            "ordered": outer_ordered(target),
            "double_quotes_left": '"' in target,
            "source_file": source_file,
            "source_index": source_index,
        },
    )


def convert_spider(
    spider_dir: Path, data_root: Path, files: tuple[str, ...] = TRAIN_FILES
) -> tuple[list[Example], list[Dropped]]:
    kept: list[Example] = []
    dropped: list[Dropped] = []
    for name in files:
        rows = json.loads((spider_dir / name).read_text(encoding="utf-8"))
        stem = Path(name).stem
        for index, row in enumerate(rows):
            example_id = f"spider-{stem}-{index:04d}"
            if not _DB_ID.fullmatch(str(row["db_id"])):
                dropped.append(
                    Dropped(example_id, str(row["db_id"])[:64], row["question"], row["query"],
                            "bad db_id")
                )  # fmt: skip
                continue
            db = spider_dir / "database" / row["db_id"] / f"{row['db_id']}.sqlite"
            if not db.is_file():
                dropped.append(
                    Dropped(example_id, row["db_id"], row["question"], row["query"],
                            "database missing")
                )  # fmt: skip
                continue
            rel = db.resolve().relative_to(data_root.resolve()).as_posix()
            result = convert_one(
                example_id, row["db_id"], row["question"], row["query"], db, rel, name, index
            )
            if isinstance(result, Example):
                kept.append(result)
            else:
                dropped.append(result)
    return kept, dropped
