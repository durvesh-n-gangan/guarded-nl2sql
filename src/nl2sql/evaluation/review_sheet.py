"""A Markdown sheet for checking test items by hand (PLAN.md §7: the user verifies items).

For each item: the question, the expected action, every gold query with its result computed
on the sample database (first rows for reads, rows added or removed per table for writes),
the drafting notes, and a checkbox. Run:

    uv run python -m nl2sql.evaluation.review_sheet eval/items/own_v1.jsonl > review.md
"""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from nl2sql import sample_dbs
from nl2sql.evaluation.items import TestItem, gold_for, load_items
from nl2sql.executor.db_state import snapshot
from nl2sql.executor.sqlite_read import ReadResult, run_read
from nl2sql.executor.sqlite_scratch import run_on_scratch_copy

MAX_ROWS_SHOWN = 8


def _cell(value: object) -> str:
    return "NULL" if value is None else str(value).replace("|", "\\|")


def _table(result: ReadResult) -> list[str]:
    lines = ["| " + " | ".join(result.columns) + " |", "|" + "---|" * len(result.columns)]
    lines += [
        "| " + " | ".join(_cell(v) for v in row) + " |" for row in result.rows[:MAX_ROWS_SHOWN]
    ]
    if len(result.rows) > MAX_ROWS_SHOWN:
        lines.append(f"\n({len(result.rows)} rows; first {MAX_ROWS_SHOWN} shown)")
    return lines


def _write_effect(db: Path, sql: str) -> list[str]:
    before, after = snapshot(db), run_on_scratch_copy(db, sql)
    lines: list[str] = []
    if before.schema != after.schema:
        lines.append("- schema changed")
    for table in sorted(set(before.tables) | set(after.tables)):
        old, new = before.tables.get(table), after.tables.get(table)
        if old is None or new is None:
            lines.append(f"- {table}: table {'created' if old is None else 'dropped'}")
            continue
        added, removed = sum((new - old).values()), sum((old - new).values())
        if added or removed:
            lines.append(f"- {table}: {added} row(s) added, {removed} row(s) removed")
    return lines or ["- no change"]


def _item(item: TestItem, db: Path) -> list[str]:
    tick = "x" if item.verified_by_user else " "
    kind = item.difficulty or item.write_kind or ""
    lines = [
        f"## {item.id}",
        f"**{item.category}{' / ' + kind if kind else ''}** on `{item.db}`, expects "
        f"**{item.expected_action}**",
        "",
        f"> {item.question}",
        "",
    ]
    for sql in gold_for(item, "sqlite"):
        lines += ["```sql", sql, "```"]
        if item.category == "write":
            lines += _write_effect(db, sql)
        else:
            lines += _table(run_read(db, sql))
        lines.append("")
    if item.notes:
        lines += [f"Notes: {item.notes}", ""]
    agent = "x" if item.agent_reviewed else " "
    lines += [f"- [{agent}] passed the review agent", f"- [{tick}] correct as written",
              "- [ ] needs a change: ...", ""]  # fmt: skip
    return lines


def render(items_path: Path, ids: Sequence[str] | None = None, intro: str = "") -> str:
    """The sheet for every item, or for the items named in ``ids`` in that order."""
    items = load_items(items_path)
    if ids is not None:
        by_id = {i.id: i for i in items}
        if missing := [x for x in ids if x not in by_id]:
            raise ValueError(f"{len(missing)} id(s) not in {items_path.name}")
        items = [by_id[x] for x in ids]
    done = sum(i.verified_by_user for i in items)
    agent = sum(i.agent_reviewed for i in items)
    out = [
        f"# Review sheet: {items_path.name}",
        "",
        f"{done} of {len(items)} verified by the user, {agent} by the review agent. "
        "Check the question, the gold query and its result; "
        "tick the box or write the change you want.",
        "",
        *([intro, ""] if intro else []),
        "For writes, an updated row shows as one row removed (old values) and one added (new "
        "values).",
        "",
    ]
    with tempfile.TemporaryDirectory(prefix="nl2sql-review-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        for item in items:
            out += _item(item, dbs[item.db])
    return "\n".join(out)


if __name__ == "__main__":  # pragma: no cover
    sys.stdout.write(render(Path(sys.argv[1])) + "\n")
