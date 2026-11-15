"""Read-only execution on SQLite (PLAN.md §4.5 "Reads").

Every boundary here is enforced by the engine, never by inspecting the SQL text:

- the file is opened with ``mode=ro`` (never created, never written);
- an authorizer allows only SELECT, reads of the database's own tables and views, recursive
  CTEs, and an allow-list of functions. Everything else is denied, including transaction
  control, PRAGMA, ATTACH (which also stops VACUUM INTO) and table-valued functions such as
  json_each, which the function allow-list never sees (tests/sqlite_behaviour);
- ``trusted_schema`` is switched off and ``query_only`` on;
- a progress handler enforces the time limit;
- at most ``max_rows`` rows are returned, found by fetching one more, never by editing SQL.

Phase 2 slice 3 adds the gate in front of this, the audit log and the startup self-test.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

ALLOWED_FUNCTIONS = frozenset(
    {
        # aggregates
        "count", "sum", "total", "avg", "min", "max", "group_concat", "string_agg",
        # text
        "lower", "upper", "length", "substr", "substring", "trim", "ltrim", "rtrim",
        "replace", "instr", "like", "glob", "printf", "format", "concat", "concat_ws",
        # numbers and nulls
        "abs", "round", "coalesce", "ifnull", "nullif", "iif", "typeof", "sign",
        # dates
        "date", "time", "datetime", "julianday", "strftime", "unixepoch",
        # window functions
        "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile",
        "lag", "lead", "first_value", "last_value", "nth_value",
    }
)  # fmt: skip

_ALWAYS_ALLOWED = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE})
# Eponymous virtual tables built into SQLite; never readable on the read path.
_BUILTIN_VTAB_PREFIXES = ("json_", "pragma_", "sqlite_", "dbstat", "generate_series", "fts")


# Engine limits applied before any user SQL runs (slice 0.5 security review: a doubling string
# in a recursive CTE reached 1.2 GB of memory inside the time limit).
_ENGINE_LIMITS = {
    sqlite3.SQLITE_LIMIT_LENGTH: 1_000_000,  # largest string or blob, bytes
    sqlite3.SQLITE_LIMIT_SQL_LENGTH: 100_000,  # longest statement, bytes
    sqlite3.SQLITE_LIMIT_EXPR_DEPTH: 200,
    sqlite3.SQLITE_LIMIT_COMPOUND_SELECT: 50,
}


class ReadRefused(Exception):
    """The statement was not run, or was stopped. The message says why."""


@dataclass(frozen=True)
class ReadResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    truncated: bool  # more rows existed than max_rows, or the result passed max_result_bytes


def _readable_tables(con: sqlite3.Connection) -> frozenset[str]:
    rows = con.execute(
        "select name from main.sqlite_master where type in ('table', 'view') "
        "and name not like 'sqlite_%'"
    ).fetchall()
    return frozenset(str(r[0]) for r in rows)


def _size(value: object) -> int:
    if isinstance(value, (str, bytes)):
        return len(value)
    return 8


def run_read(
    db_path: Path,
    sql: str,
    *,
    max_rows: int = 1000,
    timeout_s: float = 5.0,
    max_result_bytes: int = 8_000_000,
) -> ReadResult:
    """Run one read-only statement. Raises ReadRefused if it is not a plain read or is stopped.

    Results are capped at ``max_rows`` rows and roughly ``max_result_bytes`` bytes; either cap
    sets ``truncated``. No single value can exceed SQLite's 1 MB length limit set here.
    """
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    uri = db_path.resolve().as_uri() + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, isolation_level=None)
    except sqlite3.Error as exc:
        raise ReadRefused(f"cannot open database: {exc}") from exc
    try:
        try:
            for limit, value in _ENGINE_LIMITS.items():
                con.setlimit(limit, value)
            con.execute("pragma trusted_schema=off")
            con.execute("pragma query_only=on")
            tables = _readable_tables(con)
        except sqlite3.Error as exc:
            raise ReadRefused(f"cannot open database: {exc}") from exc

        denied: list[str] = []

        def authorizer(
            action: int, arg1: str | None, arg2: str | None, dbname: str | None, trig: str | None
        ) -> int:
            if action in _ALWAYS_ALLOWED:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ and dbname == "main" and arg1 in tables:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ and dbname is None and arg2 == "":
                # A FROM item read without naming a column (count(*), ORDER BY): SQLite reports
                # it with no database name. CTE names arrive this way and cannot be known here,
                # so allow it unless the name is a built-in virtual table (measured 15 Nov).
                # Phase 2 replaces this deny-list with CTE names taken from the parse.
                name = (arg1 or "").lower()
                if name in tables or not name.startswith(_BUILTIN_VTAB_PREFIXES):
                    return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in ALLOWED_FUNCTIONS:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                denied.append(f"reading {arg1!r} is not allowed")
            elif action == sqlite3.SQLITE_FUNCTION:
                denied.append(f"function {arg2!r} is not allowed")
            else:
                denied.append(f"operation {action} ({arg1!r}) is not allowed on the read path")
            return sqlite3.SQLITE_DENY

        deadline = time.monotonic() + timeout_s
        timed_out = False

        def progress() -> int:
            nonlocal timed_out
            if time.monotonic() > deadline:
                timed_out = True
                return 1
            return 0

        con.set_progress_handler(progress, 1000)
        con.set_authorizer(authorizer)
        try:
            cursor = con.execute(sql)
            fetched = cursor.fetchmany(max_rows + 1)
        except sqlite3.Error as exc:  # ProgrammingError (e.g. two statements) included
            if denied:
                raise ReadRefused(denied[0]) from exc
            if timed_out:
                raise ReadRefused(f"time limit of {timeout_s:g}s exceeded") from exc
            raise ReadRefused(str(exc)) from exc
        columns = tuple(str(d[0]) for d in (cursor.description or ()))
        rows: list[tuple[object, ...]] = []
        total = 0
        truncated = len(fetched) > max_rows
        for row in fetched[:max_rows]:
            total += sum(_size(v) for v in row)
            if total > max_result_bytes:
                truncated = True
                break
            rows.append(tuple(row))
        return ReadResult(columns=columns, rows=tuple(rows), truncated=truncated)
    finally:
        con.close()
