"""Confirmation text for a write (PLAN.md §4.7; phase 6 slice 6.3).

The sentence the user approves is built by code from two things only: the parsed statement
(its target table, its WHERE condition, and for a schema change the whole statement, rendered
by sqlglot from the parse with every comment removed, so the model cannot add prose) and the
dry run's row changes (always rolled back). For example: "This will change price from 10 to 12
in 3 rows of products where category = 'tea'."

Everything taken from the database or the statement is bounded and filtered before it is
shown: values ("'York'", "NULL", "12.5") to ``MAX_VALUE_CHARS``, names to ``MAX_NAME_CHARS``,
conditions and statements to ``MAX_CONDITION_CHARS``, each with no control, format or
separator character; anything else is shown only by its length, so stored data or a crafted
name cannot add a line or a clause. The condition is attached only to the statement's own
target table; rows changed in other tables (foreign-key cascades, approved triggers) get their
own clause, and a cascade or trigger that also touched the target is said so. A column that
changed in only some of the updated rows says in how many. A MySQL dry run carries rows
without column names, so ``from_mysql`` takes them from the caller and checks their number.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql.consensus import WriteEffect
from nl2sql.data.schema_text import MAX_NAME_CHARS, MAX_VALUE_CHARS, _clean_text
from nl2sql.executor.mysql_exec import MySQLDryRun
from nl2sql.executor.sqlite_write import DryRunResult

MAX_CONDITION_CHARS = 200
MAX_INSERT_EXAMPLES = 2
MAX_INSERT_COLUMNS = 6
OPS = ("U", "I", "D")


@dataclass(frozen=True)
class Change:
    table: str
    op: str  # "I", "U" or "D"
    columns: tuple[str, ...]
    old: tuple[str, ...] | None
    new: tuple[str, ...] | None


def from_sqlite(result: DryRunResult) -> tuple[Change, ...]:
    return tuple(Change(c.table, c.op, c.columns, c.old, c.new) for c in result.changes)


def from_mysql(result: MySQLDryRun, columns: Mapping[str, tuple[str, ...]]) -> tuple[Change, ...]:
    out = []
    for c in result.changes:
        names = columns.get(c.table)
        width = len(c.old if c.old is not None else c.new or ())
        if names is None or len(names) != width:
            raise ValueError(f"no column names of the right number for a changed table ({width})")
        out.append(Change(c.table, c.op, names, c.old, c.new))
    return tuple(out)


def _shown(text: str, limit: int, what: str) -> str:
    if len(text) <= limit and text.strip() and _clean_text(text):
        return text
    return f"(a {what} of {len(text)} characters)"


def _value(literal: str) -> str:
    return _shown(literal, MAX_VALUE_CHARS, "value")


def _name(name: str) -> str:
    return _shown(name, MAX_NAME_CHARS, "name")


def _rows(n: int) -> str:
    return "1 row" if n == 1 else f"{n} rows"


def _parse(sql: str, dialect: str) -> exp.Expr | None:
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return None
    for node in tree.walk():  # comments are the model's own words: never shown
        node.comments = None
    return tree


def _render(node: exp.Expr, dialect: str) -> str | None:
    text = node.sql(dialect=dialect, comments=False)
    if len(text) > MAX_CONDITION_CHARS or not _clean_text(text):
        return None
    return text


def _target_and_condition(sql: str, dialect: str) -> tuple[str | None, str | None]:
    tree = _parse(sql, dialect)
    if tree is None:
        return None, None
    head = tree.this
    table = head if isinstance(head, exp.Table) else None
    if table is None and isinstance(head, exp.Expr):
        table = head.find(exp.Table)
    if table is None:
        table = tree.find(exp.Table)
    target = table.name if table is not None else None
    where = tree.args.get("where")
    if where is None:
        return target, None
    text = _render(where.this, dialect)
    if text is None:
        rendered = where.this.sql(dialect=dialect, comments=False)
        text = f"(a condition of {len(rendered)} characters; see the full statement)"
    return target, text


def _updates(changes: Sequence[Change]) -> str:
    phrases = []
    for j, column in enumerate(changes[0].columns):
        pairs = [(c.old[j], c.new[j]) for c in changes if c.old and c.new and c.old[j] != c.new[j]]
        if not pairs:
            continue
        olds, news = {o for o, _ in pairs}, {n for _, n in pairs}
        if len(set(pairs)) == 1:
            phrase = f"{_name(column)} from {_value(pairs[0][0])} to {_value(pairs[0][1])}"
        elif len(news) == 1:
            phrase = f"{_name(column)} to {_value(pairs[0][1])} (from {len(olds)} different values)"
        else:
            old, new = pairs[0]
            phrase = (f"{_name(column)} ({len(set(pairs))} different changes, e.g. "
                      f"{_value(old)} to {_value(new)})")  # fmt: skip
        if len(pairs) < len(changes):
            phrase += f" in {len(pairs)} of them"
        phrases.append(phrase)
    return ", ".join(phrases)


def _inserts(changes: Sequence[Change]) -> str:
    shown = []
    for c in changes[:MAX_INSERT_EXAMPLES]:
        cells = [
            f"{_name(col)} = {_value(v)}" for col, v in zip(c.columns, c.new or (), strict=True)
        ]
        more = ", ..." if len(cells) > MAX_INSERT_COLUMNS else ""
        shown.append("(" + ", ".join(cells[:MAX_INSERT_COLUMNS]) + more + ")")
    rest = len(changes) - len(shown)
    if rest:
        return ", ".join(shown) + f" and {rest} more"
    return " and ".join(shown)


def _table_clause(table: str, changes: Sequence[Change]) -> str:
    if unknown := {c.op for c in changes} - set(OPS):
        raise ValueError(f"unknown change kind {sorted(unknown)}")
    name = _name(table)
    parts = []
    updates = [c for c in changes if c.op == "U"]
    inserts = [c for c in changes if c.op == "I"]
    deletes = [c for c in changes if c.op == "D"]
    if updates:
        what = _updates(updates)
        parts.append(f"change {what} in {_rows(len(updates))} of {name}" if what else
                     f"match {_rows(len(updates))} of {name} without changing a value")  # fmt: skip
    if inserts:
        parts.append(f"add {_rows(len(inserts))} to {name}: {_inserts(inserts)}")
    if deletes:
        parts.append(f"delete {_rows(len(deletes))} from {name}")
    return " and ".join(parts)


def confirmation_text(
    sql: str,
    changes: Sequence[Change],
    *,
    schema_changes: Sequence[str] = (),
    rows_lost: Mapping[str, int] | None = None,
    rows_created: Mapping[str, int] | None = None,
    indirect: Collection[str] = (),
    triggers: Collection[str] = (),
    dialect: str = "sqlite",
) -> str:
    """One sentence for the user to approve, from the statement and its dry run.
    ``indirect``: tables the dry run says cascades reached; ``triggers``: approved triggers
    on the changed tables (they may or may not fire)."""
    tables: dict[str, list[Change]] = {}
    for c in changes:
        tables.setdefault(c.table, []).append(c)
    target, condition = _target_and_condition(sql, dialect)
    clauses: list[str] = []
    if schema_changes:
        lost, created = rows_lost or {}, rows_created or {}
        described = []
        for change in schema_changes:
            name = change.split(" ")[1] if change.startswith("table ") else ""
            extra = f" ({_rows(lost[name])} lost)" if lost.get(name) else ""
            extra += f" ({_rows(created[name])} created)" if created.get(name) else ""
            described.append(_shown(change, MAX_CONDITION_CHARS, "change") + extra)
        tree = _parse(sql, dialect)
        statement = _render(tree, dialect) if tree is not None else None
        shown = f" (statement: {statement})" if statement else ""
        clauses.append("make these schema changes: " + "; ".join(described) + shown)
        others = [_table_clause(t, cs) for t, cs in tables.items()]
    elif not changes:
        return "This will change no rows."
    else:
        by_lower = {t.lower(): t for t in tables}
        main = by_lower.get(target.lower()) if target else None
        if target is None:  # the statement did not parse: each changed table plainly
            return "This will " + "; ".join(_table_clause(t, cs) for t, cs in tables.items()) + "."
        if main is None:
            clauses.append(f"change no rows of {_name(target)}"
                           + (f" where {condition}" if condition else ""))  # fmt: skip
        else:
            reached = main.lower() in {t.lower() for t in indirect}
            touched = " (some of them through foreign-key cascades)" if reached else ""
            clauses.append(_table_clause(main, tables[main])
                           + (f" where {condition}" if condition else "") + touched)  # fmt: skip
        others = [_table_clause(t, cs) for t, cs in tables.items() if t != main]
    if others:
        clauses.append("and, through foreign keys or triggers, " + "; ".join(others))
    text = "This will " + "; ".join(clauses) + "."
    if triggers:
        names = ", ".join(_name(t) for t in sorted(triggers))
        text += f" Approved triggers on these tables: {names}."
    return text


def _schema_key(tree: exp.Expr) -> str:
    """The statement as write consensus compares schema changes (slice 9.2): the new index's
    name and IF [NOT] EXISTS do not tell two statements apart; tables and columns do. A
    dropped index keeps its name, since dropping another index is another change."""
    t = tree.copy()
    for node in list(t.find_all(exp.Create, exp.Drop)):
        if node.args.get("exists"):
            node.set("exists", False)
        if (isinstance(node, exp.Create) and str(node.args.get("kind", "")).upper() == "INDEX"
                and isinstance(node.this, exp.Index) and node.this.args.get("this")):  # fmt: skip
            node.this.set("this", exp.to_identifier("_index"))
    return t.sql(dialect="sqlite", comments=False)


def effect_of(sql: str, result: DryRunResult) -> WriteEffect:
    """A SQLite dry run as write consensus compares it (slice 6.2): the exact rows changed
    (values as the executor's exact "type:HEX" forms, so 1 and 1.0 or 'a' and 'A' differ),
    schema changes and rows lost or created; and the sentence the user would approve. The
    dry run describes schema changes coarsely ("table t changed"), so a schema change also
    keys on its statement as rendered from the parse, without the index name and IF [NOT]
    EXISTS (slice 9.2): two schema statements that differ otherwise never share a group
    (fail-closed: they ask)."""
    rows = sorted(
        repr((c.table, c.op, c.old_exact or c.old, c.new_exact or c.new)) for c in result.changes
    )
    tree = _parse(sql, "sqlite")
    rendered = tree.sql(dialect="sqlite", comments=False) if tree is not None else sql
    statement = _shown(rendered, MAX_CONDITION_CHARS, "statement")
    key = (
        tuple(rows),
        tuple(sorted(result.schema_changes)),
        tuple(sorted(result.rows_lost.items())),
        tuple(sorted(result.rows_created.items())),
        (_schema_key(tree) if tree is not None else sql) if result.schema_changes else None,
    )
    nothing = not (rows or result.schema_changes or result.rows_lost or result.rows_created)
    sentence = confirmation_text(
        sql, from_sqlite(result), schema_changes=result.schema_changes,
        rows_lost=result.rows_lost, rows_created=result.rows_created,
        indirect=result.cascade_tables, triggers=result.triggers,
    )  # fmt: skip
    return WriteEffect(key, sentence, statement, changes_nothing=nothing)
