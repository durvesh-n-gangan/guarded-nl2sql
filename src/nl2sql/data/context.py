"""Context builder (PLAN.md §4.1; phase 5 slice 5.1).

Named prompt configurations for the Spider dev ablation rows of PLAN §7, all in the compact
format the models were trained on (``schema_text.render``), and a reader that gives a live
MySQL database the same ``Table`` shape as ``schema_text.read_schema`` gives a SQLite file,
so one prompt format serves both engines.

- ``full``: tables, columns with types, primary keys, example values and foreign keys. This is
  exactly prompt-v2 as trained, so earlier runs scored without a context name are ``full``.
- ``schema``: tables and columns with types only (the "schema only" ablation row).
- ``full-no-types``: ``full`` without column types (types are an ablation, §4.1).
- ``full-matches``: ``full`` plus value retrieval (slice 5.3): stored values equal to words of
  the question are shown in their column's ``[values: ...]`` list. It depends on the question,
  so callers apply ``value_match.with_matches`` before ``build_context``.
- ``full-examples``: ``full`` plus up to five confirmed question-and-SQL pairs of the same
  database (slice 5.4, ``example_memory``), passed to ``prompt_from_schema`` per question.

The MySQL reader takes names only from ``information_schema`` and checks each one as the
SQLite reader does; every statement is fixed text with quoted identifiers, never model output.
It should run on the read-tier account; it ends with a rollback, so no transaction stays open.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import pymysql  # type: ignore[import-untyped]

from nl2sql.data.schema_text import (
    MAX_DISTINCT,
    MAX_VALUE_CHARS,
    VALUE_QUERY_SECONDS,
    Column,
    Table,
    checked_name,
    checked_type,
    render,
    shown_values,
)


@dataclass(frozen=True)
class ContextConfig:
    types: bool
    keys: bool
    values: bool
    matches: bool = False  # value retrieval (slice 5.3): per question, see nl2sql.data.value_match
    examples: bool = False  # example memory (slice 5.4): per question, see example_memory

    def as_record(self) -> dict[str, Any]:
        name = next(n for n, c in CONFIGS.items() if c == self)
        record = {"name": name, "types": self.types, "keys": self.keys, "values": self.values}
        # recorded only where on, so the records of the 5.1 contexts keep their shape
        return (
            record
            | ({"matches": True} if self.matches else {})
            | ({"examples": True} if self.examples else {})
        )


CONFIGS: dict[str, ContextConfig] = {
    "full": ContextConfig(types=True, keys=True, values=True),
    "schema": ContextConfig(types=True, keys=False, values=False),
    "full-no-types": ContextConfig(types=False, keys=True, values=True),
    "full-matches": ContextConfig(types=True, keys=True, values=True, matches=True),
    "full-examples": ContextConfig(types=True, keys=True, values=True, examples=True),
}


def config_named(name: str) -> ContextConfig:
    if name not in CONFIGS:
        raise ValueError(f"unknown context {name!r}; known: {', '.join(CONFIGS)}")
    return CONFIGS[name]


def build_context(tables: Sequence[Table], config: ContextConfig) -> str:
    return render(
        tables,
        types=config.types,
        values=config.values,
        foreign_keys=config.keys,
        primary_keys=config.keys,
    )


_TEXT_TYPES = frozenset({"char", "varchar", "tinytext", "text", "mediumtext", "longtext"})
# read as text: SQLite stores these as text, so they get example values there too
_TEMPORAL_TYPES = frozenset({"date", "datetime", "timestamp", "time"})


# value reading stops after this many seconds in all, so a large schema cannot hold the
# reader for 2 s per column (security review, 30 Nov)
TOTAL_VALUE_SECONDS = 30.0
# MySQL errors that mean "this value query ran out of time": no values, the read goes on
MYSQL_TIMEOUT_ERRORS = frozenset({1317, 3024})


def mysql_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _mysql_values(
    cur: Any, database: str, table: str, column: str, max_distinct: int, *, temporal: bool = False
) -> tuple[str, ...]:
    """Grouped on exact bytes (utf8mb4_bin), as SQLite groups text, so 'a' and 'A' stay apart
    and ties sort the same way; capped by MAX_EXECUTION_TIME like the SQLite deadline. Dates
    and times are read as their text form, which is how SQLite stores them. Values are cut to
    one character over the limit on the server, so a long text is never transferred whole and
    is still rejected by ``shown_values``. The statement takes no parameters (the limit is an
    int written in), so a ``%`` in a name is never read as a placeholder."""
    ms = int(VALUE_QUERY_SECONDS * 1000)
    col = mysql_ident(column)
    text = f"convert({col}, char)" if temporal else col
    v = f"left(convert({text} using utf8mb4), {MAX_VALUE_CHARS + 1}) collate utf8mb4_bin"
    try:
        cur.execute(
            f"select /*+ MAX_EXECUTION_TIME({ms}) */ {v}, count(*) "  # noqa: S608
            f"from {mysql_ident(database)}.{mysql_ident(table)} where {col} is not null "
            f"group by 1 order by 2 desc, 1 limit {int(max_distinct) + 1}"
        )
        rows = cur.fetchall()
    except pymysql.err.OperationalError as exc:
        if exc.args and exc.args[0] in MYSQL_TIMEOUT_ERRORS:  # too slow: no example values
            return ()
        raise
    return shown_values(rows, max_distinct)


def read_schema_mysql(
    con: pymysql.connections.Connection, database: str, *, max_distinct: int = MAX_DISTINCT
) -> tuple[Table, ...]:
    """Base tables in name order (MySQL keeps no creation order); views are left out, as the
    SQLite reader leaves out everything but plain tables. Raises SchemaUnsafe for names that
    could forge prompt lines.

    Give it a dedicated connection on the read-tier account: it ends with a rollback, which
    would discard uncommitted work of a shared connection. Only SELECTs are sent."""
    deadline = time.monotonic() + TOTAL_VALUE_SECONDS
    try:
        with con.cursor() as cur:
            cur.execute(
                "select table_name from information_schema.tables "
                "where table_schema = %s and table_type = 'BASE TABLE' order by table_name",
                (database,),
            )
            names = [checked_name(str(r[0])) for r in cur.fetchall()]
            present = set(names)
            cur.execute(
                "select table_name, column_name, column_type, data_type, column_key "
                "from information_schema.columns where table_schema = %s "
                "order by table_name, ordinal_position",
                (database,),
            )
            columns: dict[str, list[tuple[str, str, str, bool]]] = {}
            for t, c, ctype, dtype, key in cur.fetchall():
                if str(t) in present:  # view columns are neither used nor checked
                    columns.setdefault(str(t), []).append(
                        (checked_name(str(c)), str(ctype), str(dtype).lower(), str(key) == "PRI")
                    )
            cur.execute(
                "select table_name, column_name, referenced_table_name, referenced_column_name "
                "from information_schema.key_column_usage where table_schema = %s "
                "and referenced_table_schema = table_schema "
                "and referenced_table_name is not null "
                "order by table_name, constraint_name, ordinal_position",
                (database,),
            )
            fks: dict[str, list[tuple[str, str, str]]] = {}
            for t, c, ref, ref_c in cur.fetchall():
                fks.setdefault(str(t), []).append(
                    (checked_name(str(c)), checked_name(str(ref)), checked_name(str(ref_c)))
                )

            def values(table: str, column: str, dtype: str) -> tuple[str, ...]:
                if dtype not in _TEXT_TYPES | _TEMPORAL_TYPES or time.monotonic() > deadline:
                    return ()
                return _mysql_values(
                    cur, database, table, column, max_distinct,
                    temporal=dtype in _TEMPORAL_TYPES,
                )  # fmt: skip

            tables = []
            for name in names:
                cols = tuple(
                    Column(name=c, type=checked_type(ctype), primary_key=pk,
                           values=values(name, c, dtype))
                    for c, ctype, dtype, pk in columns.get(name, [])
                )  # fmt: skip
                tables.append(Table(name, cols, tuple(fks.get(name, []))))
            return tuple(tables)
    finally:
        con.rollback()
