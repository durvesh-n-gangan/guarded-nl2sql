"""A full snapshot of a SQLite database's state: structural schema and every table's rows.

Used to compare the effect of two write statements (PLAN.md §7 "Writes") and, in phase 2,
to cross-check a dry run's recorded changes. Rows are kept as raw values; callers normalise.

The schema is structural, not the CREATE text (slice 1.3 review), so equivalent statements
compare equal: ``ADD COLUMN y TEXT`` and ``add column y text`` give the same schema, and an
index is described by its table, columns, uniqueness and condition, not its name.
- table: name and, per column in order, (name, declared type upper-cased, not null,
  default, primary-key position, hidden), plus its foreign keys;
- index: (table, key columns with sort order and collation, unique, origin, partial
  condition), with no name;
- view and trigger: name and SQL with whitespace and case folded.

The snapshot reads under a read-only authorizer with ``query_only`` on, so a table created
by an untrusted statement is only ever read here.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Row = tuple[object, ...]
SchemaEntry = tuple[object, ...]

_SNAPSHOT_PRAGMAS = frozenset(
    {"table_xinfo", "index_list", "index_xinfo", "foreign_key_list", "query_only"}
)


@dataclass(frozen=True)
class DbState:
    schema: tuple[SchemaEntry, ...]  # structural, sorted
    columns: dict[str, tuple[str, ...]]
    tables: dict[str, Counter[Row]]


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _fold(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip().lower()


def _snapshot_authorizer(
    action: int, arg1: str | None, arg2: str | None, dbname: str | None, trig: str | None
) -> int:
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in ("coalesce", "like"):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _SNAPSHOT_PRAGMAS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _index_entry(con: sqlite3.Connection, table: str, row: tuple[Any, ...]) -> SchemaEntry:
    _, name, unique, origin, partial = row
    keys = tuple(
        (str(r[2]), int(r[3]), str(r[4]))
        for r in con.execute(f"pragma main.index_xinfo({_q(str(name))})").fetchall()
        if r[5]  # key columns only
    )
    condition = ""
    if partial:
        sql = con.execute(
            "select sql from main.sqlite_master where type = 'index' and name = ?", (name,)
        ).fetchone()[0]
        condition = _fold(str(sql)).split(" where ", 1)[-1]
    return ("index", table, keys, int(unique), str(origin), condition)


def snapshot_connection(
    con: sqlite3.Connection, *, authorizer_after: Callable[..., int] | None = None
) -> DbState:
    """Snapshot ``con``'s main database. The caller's authorizer is replaced while reading
    and ``authorizer_after`` (or none) is installed afterwards."""
    con.set_authorizer(_snapshot_authorizer)
    con.execute("pragma query_only=on")
    try:
        objects = con.execute(
            "select type, name, tbl_name, coalesce(sql, '') from main.sqlite_master "
            "where name not like 'sqlite_%' or type = 'index'"
        ).fetchall()
        schema: list[SchemaEntry] = []
        columns: dict[str, tuple[str, ...]] = {}
        tables: dict[str, Counter[Row]] = {}
        for kind, name, _tbl, sql in objects:
            kind, name = str(kind), str(name)
            if kind in ("view", "trigger"):
                schema.append((kind, name, _fold(str(sql))))
            if kind != "table" or name.startswith("sqlite_"):
                continue
            info = con.execute(f"pragma main.table_xinfo({_q(name)})").fetchall()
            cols = tuple(
                (str(r[1]), str(r[2]).upper(), int(r[3]), r[4], int(r[5]), int(r[6])) for r in info
            )
            fks = tuple(
                sorted(
                    tuple(r[2:]) for r in con.execute(f"pragma main.foreign_key_list({_q(name)})")
                )
            )
            schema.append(("table", name, cols, fks))
            for index in con.execute(f"pragma main.index_list({_q(name)})").fetchall():
                schema.append(_index_entry(con, name, tuple(index)))
            columns[name] = tuple(str(r[1]) for r in info)
            rows = con.execute(f"select * from main.{_q(name)}").fetchall()  # noqa: S608
            tables[name] = Counter(tuple(r) for r in rows)
    finally:
        con.execute("pragma query_only=off")
        con.set_authorizer(authorizer_after)
    return DbState(schema=tuple(sorted(schema, key=repr)), columns=columns, tables=tables)


def snapshot(db_path: Path) -> DbState:
    """Read the state of the database file at ``db_path`` without changing it."""
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("pragma trusted_schema=off")
        return snapshot_connection(con)
    finally:
        con.close()
