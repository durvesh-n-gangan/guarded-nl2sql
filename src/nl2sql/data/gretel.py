"""Gretel synthetic_text_to_sql writes -> write examples (PLAN.md §5; phase 3 slice 3.2).

For each DML or DDL row:
1. Build the row's database from its ``sql_context`` (CREATE TABLE / INDEX / VIEW and INSERT
   only; see ``build_context_db``) into ``built/gretel/<split>-<id>.sqlite``.
2. Normalise the statement (nl2sql.data.sqlnorm) and pass it through the gate; it must be a
   write (insert, update, delete or schema change).
3. Run it on a scratch copy through the executor (``run_on_scratch_copy``) and keep it only if
   the database changed (PLAN.md §5 "the key quality step"). Gretel has many UPDATE and
   DELETE rows whose WHERE matches nothing in their own context rows.
4. Keep it only if every value the statement uses is stated in the question
   (``values_grounded``). Gretel often asks "Insert the records of new athletes" and answers
   with invented names; training on that teaches the model to make values up. 0 and 1 are
   exempt (flags, "empty").

The context SQL is third-party text, not model output, but it is still executed only on a
fresh file under an authorizer that allows nothing except creating tables, indexes and views
on the main database, inserting rows and allow-listed functions.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql import gate
from nl2sql.data.records import Dropped, Example
from nl2sql.data.spider import gate_schema, names_of
from nl2sql.data.sqlnorm import NormaliseError, normalise
from nl2sql.executor.db_state import DbState, snapshot
from nl2sql.executor.sqlite_auth import ALLOWED_FUNCTIONS, ENGINE_LIMITS
from nl2sql.executor.sqlite_scratch import ScratchRefused, run_on_scratch_copy
from nl2sql.executor.tiers import assign_tier

WRITE_TASKS = frozenset({"data manipulation", "data definition"})
S = sqlite3
_CONTEXT_ACTIONS = frozenset(
    {S.SQLITE_CREATE_TABLE, S.SQLITE_CREATE_INDEX, S.SQLITE_CREATE_VIEW, S.SQLITE_INSERT,
     S.SQLITE_UPDATE, S.SQLITE_READ, S.SQLITE_SELECT, S.SQLITE_REINDEX}
)  # fmt: skip  # UPDATE only reaches sqlite_master (CREATE writes it); rows are never updated
_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+")
_FREE_NUMBERS = frozenset({0.0, 1.0})


CONTEXT_SECONDS = 5.0
CONTEXT_MAX_BYTES = 10_000_000
_ROW_ID = re.compile(r"\d{1,12}")
_SPLIT = re.compile(r"[a-z]{1,10}")
# Expression nodes sqlglot models as functions but SQLite runs as operators or casts.
_HARMLESS_NODES = (exp.Cast, exp.TryCast, exp.Paren, exp.Distinct, exp.Case, exp.If)


class ContextRefused(ValueError):
    """The row's context could not be built safely."""


def _context_statements(context: str) -> list[str]:
    try:
        statements = [s for s in sqlglot.parse(context) if s is not None]
    except SqlglotError as exc:
        raise ContextRefused(f"does not parse: {exc}") from exc
    out: list[str] = []
    for statement in statements:
        if isinstance(statement, exp.Create):
            kind = str(statement.args.get("kind") or "").upper()
            props = statement.args.get("properties")
            temporary = props is not None and any(
                isinstance(p, exp.TemporaryProperty) for p in props.expressions
            )
            as_select = kind == "TABLE" and statement.expression is not None  # CREATE TABLE AS
            if kind not in ("TABLE", "INDEX", "VIEW") or temporary or as_select:
                raise ContextRefused(f"statement not allowed in a context: CREATE {kind}")
        elif isinstance(statement, exp.Insert):
            if statement.args.get("alternative") or statement.args.get("conflict"):
                raise ContextRefused("INSERT OR / ON CONFLICT not allowed in a context")
        else:
            raise ContextRefused(f"statement not allowed in a context: {statement.key}")
        for func in statement.find_all(exp.Func):  # views, DEFAULTs, CHECKs, generated columns
            name = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
            if name not in ALLOWED_FUNCTIONS and not isinstance(func, _HARMLESS_NODES):
                raise ContextRefused(f"function not allowed in a context: {name[:30]}")
        try:
            text = statement.sql(dialect="sqlite")
            again = sqlglot.parse(text, read="sqlite")
        except SqlglotError as exc:
            raise ContextRefused(f"cannot write for SQLite: {exc}") from exc
        # Second layer: the regenerated text must still be one CREATE or INSERT.
        if len(again) != 1 or not isinstance(again[0], exp.Create | exp.Insert):
            raise ContextRefused("regenerated statement changed kind")
        out.append(text)
    if not out:
        raise ContextRefused("empty context")
    return out


def build_context_db(context: str, path: Path) -> Path:
    statements = _context_statements(context)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    denied: list[str] = []

    def authorizer(
        action: int, arg1: str | None, arg2: str | None, dbname: str | None, trig: str | None
    ) -> int:
        if (
            trig is None
            and dbname in ("main", None)
            and action in _CONTEXT_ACTIONS
            and (action != S.SQLITE_UPDATE or arg1 == "sqlite_master")
        ):
            return S.SQLITE_OK
        if action == S.SQLITE_FUNCTION and (arg2 or "").lower() in ALLOWED_FUNCTIONS:
            return S.SQLITE_OK
        denied.append(f"operation {action} ({arg1!r}, {arg2!r}, {dbname!r})")
        return S.SQLITE_DENY

    con = sqlite3.connect(path, isolation_level=None)
    try:
        for limit, value in ENGINE_LIMITS.items():
            con.setlimit(limit, value)
        con.execute("pragma trusted_schema=off")
        page_size = int(con.execute("pragma page_size").fetchone()[0])
        con.execute(f"pragma max_page_count={CONTEXT_MAX_BYTES // page_size}")
        deadline = time.monotonic() + CONTEXT_SECONDS
        con.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        con.execute("begin")
        con.set_authorizer(authorizer)
        try:
            for statement in statements:
                con.execute(statement)
        except sqlite3.Error as exc:
            con.set_authorizer(None)
            if con.in_transaction:  # an interrupted statement may have ended it already
                con.execute("rollback")
            detail = f"does not run: {exc}; {'; '.join(denied)[:200]}".strip()
            raise ContextRefused(detail) from exc
        con.set_authorizer(None)
        con.set_progress_handler(None, 0)
        con.execute("commit")
    finally:
        con.close()
    return path


def _question_numbers(question: str) -> set[float]:
    numbers: set[float] = set()
    for found in _NUMBER.findall(question):
        token = found.rstrip(",")  # "singer 5, Ana" ends the number at the comma (17 Nov)
        if "," in token and not _THOUSANDS.fullmatch(token.split(".")[0]):
            continue  # "1,2,3" is a list, not one thousand-separated number
        value = float(token.replace(",", ""))
        numbers |= {value, value / 100, 1 + value / 100, 1 - value / 100}  # 10% -> 0.1, 1.1
    return numbers


def _in_insert_values(node: exp.Expr) -> bool:
    return node.find_ancestor(exp.Values) is not None


def values_grounded(question: str, sql: str) -> bool:
    """Every string and number the statement uses appears in the question.

    Strings match as whole words (case folded); LIKE patterns are matched on their text
    without the ``%`` and ``_`` wildcards. Numbers match by value, also as a percentage
    ("10%" grounds 0.1, 1.1 and 0.9). 0 and 1 are exempt (flags, "empty"), except inside an
    INSERT's VALUES, where a free 1 would teach the model to invent ids."""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return False
    text = question.lower()
    numbers = _question_numbers(question)
    for literal in root.find_all(exp.Literal):
        value = str(literal.this)
        if literal.is_string:
            if isinstance(literal.parent, exp.Like):
                value = value.strip("%_")
            core = value.strip().lower()
            if core and not re.search(r"(?<!\w)" + re.escape(core) + r"(?!\w)", text):
                return False
        else:
            try:
                number = float(value)
            except ValueError:
                return False
            free = number in _FREE_NUMBERS and not _in_insert_values(literal)
            if not free and number not in numbers:
                return False
    return True


def changed_parts(before: DbState, after: DbState) -> list[str]:
    parts = ["schema"] if before.schema != after.schema else []
    for table in sorted(set(before.tables) | set(after.tables)):
        if before.columns.get(table) != after.columns.get(table) or before.tables.get(
            table
        ) != after.tables.get(table):
            parts.append(table)
    return parts


def convert_row(
    row: Mapping[str, Any], split: str, data_root: Path, built_root: Path
) -> Example | Dropped:
    example_id = f"gretel-{split}-{row['id']}"
    question = " ".join(str(row["sql_prompt"]).split())
    sql = str(row["sql"])

    def drop(reason: str) -> Dropped:
        return Dropped(example_id, example_id, question, sql, reason)

    if row["sql_task_type"] not in WRITE_TASKS:
        return drop(f"task type {row['sql_task_type']}")
    if not _ROW_ID.fullmatch(str(row["id"])) or not _SPLIT.fullmatch(split):
        return drop("bad id")  # ids become file names; dataset text is not trusted
    db = built_root / "gretel" / f"{split}-{row['id']}.sqlite"
    try:
        build_context_db(str(row["sql_context"]), db)
    except ContextRefused as exc:
        db.unlink(missing_ok=True)
        return drop(f"context: {exc}")
    result = _check(row, example_id, question, sql, db, data_root, drop)
    if isinstance(result, Dropped):
        db.unlink(missing_ok=True)  # only kept examples keep their database file
    return result


def _check(
    row: Mapping[str, Any],
    example_id: str,
    question: str,
    sql: str,
    db: Path,
    data_root: Path,
    drop: Callable[[str], Dropped],
) -> Example | Dropped:
    try:
        try:
            target = normalise(sql, names_of(db))
        except NormaliseError as exc:
            return drop(f"normalise: {exc}")
        try:
            decision = gate.check(target, gate_schema(db))
        except gate.GateRejected as exc:
            return drop(f"gate: {exc.reason}")
        if decision.kind == "read":
            return drop("not a write")
        try:
            after = run_on_scratch_copy(db, target)
        except ScratchRefused as exc:
            return drop(f"does not run: {exc}")
        changed = changed_parts(snapshot(db), after)
        if not changed:
            return drop("no change")
        if not values_grounded(question, target):
            return drop("values not in question")
        return Example(
            id=example_id,
            source="gretel",
            db_id=example_id,
            db_path=db.resolve().relative_to(data_root.resolve()).as_posix(),
            question=question,
            category="write",
            action="sql",
            target=target,
            write_kind=decision.kind,
            used_tables=tuple(sorted(decision.tables_read | decision.tables_written)),
            meta={
                "original_sql": sql,
                "tier": assign_tier(decision).name,
                "changed": changed,
                "has_where": decision.has_where,
                "names_table": any(
                    re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", question.lower())
                    for t in decision.tables_written
                ),
                "domain": row.get("domain"),
                "task": row["sql_task_type"],
            },
        )
    finally:
        names_of.cache_clear()
        gate_schema.cache_clear()
