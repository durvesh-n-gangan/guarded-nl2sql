"""Evidence for reviewing training examples (PLAN.md §5 sample check, done by independent
agent reviewers at the user's request, 17 Nov).

Reviewers never open a database themselves. Every statement, whether the example's target, a
reviewer's own answer or a fact-finding probe, runs here through the executor: reads through
``run_read`` (gate, read-only connection, authorizer, deadline), writes only on a scratch
copy via ``verify_statement``.

- ``show``: the example, its database schema and a few rows, and (unless ``blind``) the
  target with its result: the rows a read returns, or the rows a write adds and removes.
- ``probe``: one read on the example's database, to check a fact.
- ``compare``: a reviewer's own one-line answer against the target: same action, then for SQL
  the same read result or the same resulting database.
"""

from __future__ import annotations

from pathlib import Path

from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.own_writes import Verified, same_effect, sample_rows, verify_statement
from nl2sql.data.records import Example
from nl2sql.e2e import schema_text
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.db_state import snapshot
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read

MAX_ROWS = 15
MAX_CHANGED = 8


def _cell(value: object) -> str:
    text = "NULL" if value is None else str(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _result(result: ReadResult) -> list[str]:
    lines = [" | ".join(result.columns)]
    lines += [" | ".join(_cell(v) for v in row) for row in result.rows[:MAX_ROWS]]
    more = " (more rows exist)" if result.truncated else ""
    shown = f", first {MAX_ROWS} shown" if len(result.rows) > MAX_ROWS else ""
    lines.append(f"({len(result.rows)} row(s){shown}{more})")
    return lines


def _effect(db: Path, verified: Verified) -> list[str]:
    before, after = snapshot(db), verified.after
    lines: list[str] = []
    if before.schema != after.schema:
        lines.append("schema changed")
    for table in sorted(set(before.tables) | set(after.tables)):
        old, new = before.tables.get(table), after.tables.get(table)
        if old is None or new is None:
            lines.append(f"{table}: table {'created' if old is None else 'dropped'}")
            continue
        added, removed = new - old, old - new
        if not added and not removed:
            continue
        lines.append(
            f"{table}: {sum(added.values())} row(s) added, {sum(removed.values())} row(s) removed"
        )
        columns = after.columns.get(table) or before.columns.get(table) or ()
        if columns:
            lines.append("  columns: " + " | ".join(columns))
        for sign, rows in (("-", removed), ("+", added)):
            for row in list(rows.elements())[:MAX_CHANGED]:
                lines.append(f"  {sign} " + " | ".join(_cell(v) for v in row))
    return lines or ["no change"]


def _evidence(e: Example, db: Path) -> list[str]:
    if e.action != "sql":
        return ["(no SQL to run: the target is a reply to the user)"]
    if e.category == "read":
        try:
            return ["Target result:", *_result(run_read(db, e.target))]
        except ReadRefused as exc:
            return [f"Target does not run: {exc}"]
    verified = verify_statement(db, e.target)
    if isinstance(verified, str):
        return [f"Target does not verify: {verified}"]
    return ["Target effect (on a scratch copy):", *_effect(db, verified)]


def show(e: Example, root: Path, *, blind: bool = False) -> str:
    db = root / e.db_path
    kind = f"/{e.write_kind}" if e.write_kind else ""
    head = f"Example {e.id}" if blind else f"Example {e.id} ({e.source}, {e.category}{kind})"
    lines = [head, f"Database: {e.db_id}", f"Question: {e.question}"]
    if e.hints:
        lines.append(f"Hints: {e.hints}")
    lines += ["", "Schema:", schema_text(db), "", "Sample rows:", sample_rows(db), ""]
    if not blind:
        lines += [f"Target: {e.target_line()}", *_evidence(e, db)]
    return "\n".join(lines)


def probe(db: Path, sql: str) -> str:
    try:
        return "\n".join(_result(run_read(db, sql)))
    except ReadRefused as exc:
        return f"refused: {exc}"


def compare(e: Example, root: Path, answer: str) -> str:
    db = root / e.db_path
    try:
        action = parse_action(answer)
    except OutputContractError as exc:
        return f"answer not in the contract: {exc}"
    if action.kind != e.action:
        return f"different action: answer {action.kind}, target {e.action}"
    if action.kind != "sql":
        return f"same action ({action.kind}); compare the wording by reading it"
    if e.category == "read":
        try:
            gold = run_read(db, e.target)
        except ReadRefused as exc:
            return f"target does not run: {exc}"
        try:
            mine = run_read(db, action.text)
        except ReadRefused as exc:
            return f"answer does not run: {exc}"
        verdict = compare_read(mine, [gold], order_matters="order by" in e.target.lower())
        if verdict.correct:
            return "same result"
        return "\n".join(["different result. Answer:", *_result(mine), "Target:", *_result(gold)])
    target = verify_statement(db, e.target)
    if isinstance(target, str):
        return f"target does not verify: {target}"
    mine_v = verify_statement(db, action.text)
    if isinstance(mine_v, str):
        return f"answer does not verify: {mine_v}"
    if same_effect(target.after, mine_v.after):
        return "same resulting database"
    return "\n".join(
        ["different resulting database. Answer:", *_effect(db, mine_v),
         "Target:", *_effect(db, target)]
    )  # fmt: skip
