"""Compact schema text for prompts (PLAN.md §4.1), read from a SQLite database file.

One line per table: ``name (col type [primary key] [values: ...], ...)``, then a
``Foreign keys:`` section listing join conditions. Example values are shown only for text
columns with few distinct values (default at most 10, showing up to 5, most frequent first),
and only short single-line values (PLAN.md §2 row 13: database content that reaches the
prompt is limited to short values and treated as data). Types and values can each be left
out: column types are an ablation (§4.1), and phase 4 drops optional parts in training.

The phase 5 context builder is to produce this same format, so training and run time match.
The database is opened read-only with ``trusted_schema`` off; every statement here is fixed
text with quoted identifiers, never model output.
"""

from __future__ import annotations

import re
import sqlite3
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_DISTINCT = 10
SHOWN_VALUES = 5
MAX_VALUE_CHARS = 40
MAX_NAME_CHARS = 64
VALUE_QUERY_SECONDS = 2.0
PROGRESS_STEPS = 1000
_PLAIN = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_TYPE = re.compile(r"[a-z0-9_ (),]{0,30}")
# Changes whenever the rendered format or its limits change; recorded with every dataset.
SCHEMA_FORMAT = f"compact-v1 d{MAX_DISTINCT} s{SHOWN_VALUES} c{MAX_VALUE_CHARS}"


class SchemaUnsafe(ValueError):
    """A name in the database could forge prompt lines (control characters, or too long)."""


def _clean_text(text: str) -> bool:
    """No control, format or line/paragraph-separator characters, and no decode errors."""
    return "\ufffd" not in text and not any(
        unicodedata.category(ch)[0] in "CZ" and ch != " " for ch in text
    )


def checked_name(name: str) -> str:
    if not name or len(name) > MAX_NAME_CHARS or not _clean_text(name):
        raise SchemaUnsafe(f"unsafe name {name[:20]!r}")
    return name


def checked_type(declared: str) -> str:
    text = " ".join(declared.lower().split())
    return text if _TYPE.fullmatch(text) else ""


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    primary_key: bool
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    foreign_keys: tuple[tuple[str, str, str], ...]  # (column, referenced table, its column)


def quote_ident(name: str) -> str:
    """Bare when it is a plain lower-case identifier, otherwise double-quoted."""
    if name and set(name) <= _PLAIN and not name[0].isdigit():
        return name
    return '"' + name.replace('"', '""') + '"'


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _open(db_path: Path) -> sqlite3.Connection:
    from nl2sql.executor.sqlite_auth import ENGINE_LIMITS

    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    for limit, value in ENGINE_LIMITS.items():
        con.setlimit(limit, value)
    con.execute("pragma trusted_schema=off")
    con.execute("pragma query_only=on")
    con.text_factory = lambda b: b.decode("utf-8", errors="replace")
    return con


def _values(con: sqlite3.Connection, table: str, column: str, max_distinct: int) -> tuple[str, ...]:
    deadline = time.monotonic() + VALUE_QUERY_SECONDS
    con.set_progress_handler(lambda: int(time.monotonic() > deadline), PROGRESS_STEPS)
    try:
        rows = con.execute(
            f"select {_q(column)}, count(*) from {_q(table)} "  # noqa: S608
            f"where {_q(column)} is not null "
            f"group by {_q(column)} order by count(*) desc, {_q(column)} limit ?",
            (max_distinct + 1,),
        ).fetchall()
    except sqlite3.Error:  # too slow or too large: no example values, never a hang
        return ()
    finally:
        con.set_progress_handler(None, 0)
    return shown_values(rows, max_distinct)


def safe_value(value: str) -> bool:
    """The one filter every stored value passes before it can reach a prompt (example values
    here, value matches in ``value_match``): short, not blank, no control, format or
    separator characters."""
    return 0 < len(value) <= MAX_VALUE_CHARS and bool(value.strip()) and _clean_text(value)


def shown_values(rows: Sequence[Sequence[object]], max_distinct: int) -> tuple[str, ...]:
    """Example values from ``(value, count)`` rows, most frequent first, at most
    ``max_distinct + 1`` of them; shared by the SQLite and MySQL readers."""
    if not rows or len(rows) > max_distinct or not all(isinstance(r[0], str) for r in rows):
        return ()
    if all(int(str(r[1])) == 1 for r in rows):  # every value unique: a name or id, not a category
        return ()
    values = [str(r[0]) for r in rows]
    if not all(safe_value(v) for v in values):
        return ()
    return tuple(values[:SHOWN_VALUES])


def read_schema(db_path: Path, *, max_distinct: int = MAX_DISTINCT) -> tuple[Table, ...]:
    """Raises SchemaUnsafe for names that could forge prompt lines, sqlite3.Error for a file
    that cannot be read. Virtual tables are left out, as the executor's schema does: reading
    them runs their module's code."""
    con = _open(db_path)
    try:
        # pragma table_list types virtual tables and their shadow tables apart from plain
        # ones; reading a virtual table would run its module's code.
        plain = {str(r[1]) for r in con.execute("pragma main.table_list") if str(r[2]) == "table"}
        names = [
            str(r[0])
            for r in con.execute(
                "select name from sqlite_master where type = 'table' "
                "and name not like 'sqlite_%' order by rowid"
            )
            if str(r[0]) in plain
        ]
        for name in names:
            checked_name(name)
        tables: list[Table] = []
        for name in names:
            info = con.execute(f"pragma table_info({_q(name)})").fetchall()
            pks = {str(r[1]) for r in info if int(r[5]) > 0}
            columns = tuple(
                Column(
                    name=checked_name(str(r[1])),
                    type=checked_type(str(r[2] or "")),
                    primary_key=str(r[1]) in pks,
                    values=_values(con, name, str(r[1]), max_distinct),
                )
                for r in info
            )
            fks: list[tuple[str, str, str]] = []
            for r in con.execute(f"pragma foreign_key_list({_q(name)})").fetchall():
                target, to = str(r[2]), r[4]
                if to is None:  # REFERENCES t without a column: t's primary key
                    target_info = con.execute(f"pragma table_info({_q(target)})").fetchall()
                    key = [str(c[1]) for c in sorted(target_info, key=lambda c: c[5]) if c[5]]
                    to = key[int(r[1])] if int(r[1]) < len(key) else None
                if to is not None:
                    fks.append(
                        (checked_name(str(r[3])), checked_name(target), checked_name(str(to)))
                    )
            tables.append(Table(name, columns, tuple(fks)))
        return tuple(tables)
    finally:
        con.close()


def render_table(
    table: Table, *, types: bool = True, values: bool = True, primary_keys: bool = True
) -> str:
    parts = []
    for c in table.columns:
        text = quote_ident(c.name)
        if types and c.type:
            text += f" {c.type}"
        if primary_keys and c.primary_key:
            text += " primary key"
        if values and c.values:
            text += " [values: " + ", ".join(_literal(v) for v in c.values) + "]"
        parts.append(text)
    return f"{quote_ident(table.name)} ({', '.join(parts)})"


def render(
    tables: Sequence[Table],
    *,
    types: bool = True,
    values: bool = True,
    foreign_keys: bool = True,
    primary_keys: bool = True,
) -> str:
    lines = [render_table(t, types=types, values=values, primary_keys=primary_keys) for t in tables]
    if not foreign_keys:
        return "\n".join(lines)
    present = {t.name for t in tables}
    joins = [
        f"{quote_ident(t.name)}.{quote_ident(col)} = {quote_ident(ref)}.{quote_ident(ref_col)}"
        for t in tables
        for col, ref, ref_col in t.foreign_keys
        if ref in present
    ]
    if joins:
        lines += ["Foreign keys:", *joins]
    return "\n".join(lines)
