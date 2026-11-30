"""Phase 6 slice 6.3: confirmation text checked against every development-set write.

    uv run python scripts/confirm_text_check.py        # -> results/confirm_text_6.3.md

For each of the 50 write items, the gold statement (SQLite form) is dry-run on a fresh copy of
its sample database (always rolled back) and nl2sql.confirm_text builds the sentence the user
would approve. The database's triggers are approved here as a user would approve them at
confirmation: a test harness only; the product shows each trigger to the user for approval.
Checks per item: the sentence is one clean line (no control or separator character); it states
the dry run's row count for every changed table and operation; when the statement has a WHERE,
the condition follows the statement's own target table; for an update with one old and one
new value, both literals appear. The counts come from the same dry run that built the
sentence, so these checks catch wording and wiring mistakes, not a wrong dry run; every
sentence is listed for reading. The MySQL path (from_mysql) is covered by its unit tests.
Exits 1 if any check fails.
"""

from __future__ import annotations

import re
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

import sqlglot
from score_heldout import REPO
from sqlglot import exp

from nl2sql import sample_dbs
from nl2sql.confirm_text import Change, confirmation_text, from_sqlite
from nl2sql.data.schema_text import _clean_text
from nl2sql.evaluation.items import gold_for, load_items
from nl2sql.evaluation.manifest import git_state
from nl2sql.executor.sqlite_write import WriteRefused, dry_run

ITEMS = REPO / "eval" / "items" / "own_v1.jsonl"
RESULT = REPO / "results" / "confirm_text_6.3.md"
VERB = {"U": "change", "I": "add", "D": "delete"}


def problems(text: str, changes: list[Change], sql: str, schema: bool) -> list[str]:
    found = []
    if not _clean_text(text):
        found.append("not one clean line")
    if schema:
        return found
    counts = Counter((c.table, c.op) for c in changes)
    for (table, op), n in counts.items():
        rows = "1 row" if n == 1 else f"{n} rows"
        pattern = {"U": rf"in {rows} of {re.escape(table)}\b",
                   "I": rf"add {rows} to {re.escape(table)}\b",
                   "D": rf"delete {rows} from {re.escape(table)}\b"}[op]  # fmt: skip
        if not re.search(pattern, text):
            found.append(f"does not say {VERB[op]} {rows} for {table}")
    tree = sqlglot.parse_one(sql, read="sqlite")
    target = tree.find(exp.Table)
    follows = target is not None and re.search(
        rf"\b{re.escape(target.name)}\b where ", text, flags=re.IGNORECASE
    )
    if tree.args.get("where") is not None and not follows:
        found.append("the condition does not follow the target table")
    updates = [c for c in changes if c.op == "U" and c.table.lower() == str(target).lower()]
    for j in range(len(updates[0].columns) if updates else 0):
        pairs = {(c.old[j], c.new[j]) for c in updates if c.old and c.new and c.old[j] != c.new[j]}
        if len(pairs) == 1:
            old, new = next(iter(pairs))
            if f"from {old} to {new}" not in text and "(a value of" not in text:
                found.append(f"old and new values of {updates[0].columns[j]} not shown")
    return found


def _triggers(db: Path) -> frozenset[str]:
    """Every trigger of the sample database, approved as a user would at confirmation."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return frozenset(str(r[0]) for r in con.execute(
            "select name from sqlite_master where type = 'trigger'"))  # fmt: skip
    finally:
        con.close()


def main() -> int:
    commit, dirty = git_state(REPO)
    writes = [i for i in load_items(ITEMS) if i.category == "write"]
    out = ["# Phase 6 slice 6.3: confirmation text on the development-set writes", "",
           "Each sentence is built by code (src/nl2sql/confirm_text.py) from the gold statement "
           "and its SQLite dry run (rolled back). Checks: one clean line; the dry run's row count "
           "for every changed table and operation; the condition after the target table; old "
           "and new literals for one-value updates. The counts come from the same dry run, so "
           "the checks catch wording and wiring mistakes, not a wrong dry run. Code commit "
           f"{commit[:7]}{' (uncommitted changes)' if dirty else ''}.", "",
           "| item | kind | sentence | checks |", "|---|---|---|---|"]  # fmt: skip
    failed = 0
    refused: list[str] = []
    with tempfile.TemporaryDirectory(prefix="nl2sql-confirm-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in writes}}
        triggers = {n: _triggers(db) for n, db in dbs.items()}
        for item in writes:
            sql = gold_for(item, "sqlite")[0]
            try:
                result = dry_run(dbs[item.db], sql, approved_triggers=triggers[item.db])
            except WriteRefused as exc:  # no preview, so no sentence: reported apart
                refused.append(f"{item.id} ({item.write_kind}): {exc}")
                continue
            changes = list(from_sqlite(result))
            text = confirmation_text(
                sql,
                changes,
                schema_changes=result.schema_changes,
                rows_lost=result.rows_lost,
                rows_created=result.rows_created,
                indirect=result.cascade_tables,
                triggers=result.triggers,
            )
            bad = problems(text, changes, sql, bool(result.schema_changes))
            failed += bool(bad)
            cell = text.replace("|", "\\|")
            out.append(f"| {item.id} | {item.write_kind} | {cell} | "
                       f"{'ok' if not bad else '; '.join(bad)} |")  # fmt: skip
    built = len(writes) - len(refused)
    out += ["", f"{built - failed} of {built} sentences pass every check."]
    if refused:
        out += ["", f"The SQLite dry run refused {len(refused)} of {len(writes)} gold writes, so "
                "no sentence could be built for them (an executor limit from phase 2, not a "
                "text failure): " + "; ".join(refused) + "."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print(f"{built - failed} of {built} pass; {len(refused)} refused by the dry run; {RESULT}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
