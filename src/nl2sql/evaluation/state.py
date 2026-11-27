"""Write scoring by resulting database state (PLAN.md §7 "Writes").

The gold and the predicted statement each run on their own fresh copy of the item's
database (``nl2sql.executor.sqlite_scratch``); the prediction is correct when the two
resulting states are equal: the same schema and, for every table, the same multiset of
normalised rows. Columns marked volatile in the sample-database spec (filled by the engine
at run time, such as a trigger's timestamp) are left out of the comparison.

Equivalences accepted when comparing (test-item reviews, 20 Nov), because each is the same
effect written another way, and MySQL forces some of them:
- column types compare by kind, using SQLite's own affinity rules (INT and INTEGER are
  integer; TEXT and VARCHAR(n) are text; REAL and DOUBLE are real; NUMERIC and DECIMAL(p,s)
  are numeric), with DATE, TIME and DATETIME/TIMESTAMP (alike on MySQL) as kinds of their
  own. Not-null, defaults and keys still count. Lengths and precision are not compared
  (VARCHAR(5) is VARCHAR(255); SQLite enforces neither). On SQLite an INT PRIMARY KEY is
  not a rowid alias as INTEGER PRIMARY KEY is; the two are scored alike because the schema
  means the same and MySQL makes no such difference, so the automatic primary-key index
  SQLite adds for the INT form is left out when it is plain (ascending, binary collation):
  the key is in the columns. A WITHOUT ROWID table still differs from a rowid one (its key
  is NOT NULL, so inserting a NULL id fails instead of assigning one);
- DEFAULT NULL (or DEFAULT (NULL)) is no default;
- in DATETIME columns (declared so in the sample-database spec, or declared DATETIME or
  TIMESTAMP by the statement itself), 'YYYY-MM-DD HH:MM' and a 'T' separator are read as
  'YYYY-MM-DD HH:MM:SS', as MySQL stores them. Fractional seconds and time zones are not
  normalised (no item uses them).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from nl2sql import sample_dbs
from nl2sql.evaluation.items import TestItem, gold_for
from nl2sql.evaluation.scoring import normalise_value
from nl2sql.executor.db_state import DbState, Row, snapshot
from nl2sql.executor.sqlite_scratch import ScratchRefused, run_on_scratch_copy
from nl2sql.sample_dbs import DATABASES, ColType, volatile_columns

__all__ = ["WriteVerdict", "compare_states", "score_write", "snapshot"]


@dataclass(frozen=True)
class WriteVerdict:
    correct: bool
    ran: bool  # the prediction executed without error
    changed: bool  # the prediction changed the database at all
    differing: tuple[str, ...]  # "schema" and/or table names where it differs from gold
    error: str = ""  # why the prediction did not run (authorizer refusal, SQL error, timeout)
    sql: str | None = None  # the statement as run, when it differs from the answer (MySQL form)


_DATETIME = re.compile(r"(\d{4}-\d{2}-\d{2})[ Tt](\d{2}:\d{2})(:\d{2})?")


def type_kind(declared: str) -> str:
    """SQLite's column-affinity rules (in their order), with date types as their own kind."""
    t = declared.upper()
    if "INT" in t:
        return "integer"
    if "DATETIME" in t or "TIMESTAMP" in t:
        return "datetime"
    if "DATE" in t:
        return "date"
    if "TIME" in t:
        return "time"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "text"
    if "BLOB" in t or not t:
        return "blob"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "real"
    return "numeric"


def _schema_key(state: DbState) -> tuple[object, ...]:
    out: list[object] = []
    for entry in state.schema:
        if entry[0] == "index" and entry[4] == "pk" and _plain_keys(entry[2]):
            continue  # a plain key is already in each column's key position
        if entry[0] == "table":
            _, name, raw_cols, fks = entry
            cols = tuple(
                (n, type_kind(str(t)), nn, _default(d), pk, hidden)
                for n, t, nn, d, pk, hidden in cast(tuple[tuple[object, ...], ...], raw_cols)
            )
            out.append(("table", name, cols, fks))
        else:
            out.append(entry)
    return tuple(sorted(out, key=repr))


def _plain_keys(keys: object) -> bool:
    """Ascending, binary-collated key columns: an automatic primary-key index that adds
    nothing to the columns' key positions. DESC or another collation (security review,
    20 Nov: NOCASE changes what counts as a duplicate) is kept and compared."""
    return all(
        int(str(desc)) == 0 and str(coll).upper() == "BINARY"
        for _, desc, coll in cast(tuple[tuple[object, object, object], ...], keys)
    )


def _default(value: object) -> object:
    return None if str(value).strip("() ").upper() == "NULL" else value


def _datetime_columns(db_name: str | None, *states: DbState) -> frozenset[tuple[str, str]]:
    """DATETIME columns of the named sample database (any, if None), plus every column a
    state declares DATETIME or TIMESTAMP (a table or column the statement created)."""
    dbs = [sample_dbs.spec(db_name)] if db_name is not None else list(DATABASES.values())
    spec = {
        (t.name, c.name) for db in dbs for t in db.tables for c in t.columns
        if c.type is ColType.DATETIME
    }  # fmt: skip
    declared = {
        (str(entry[1]), str(col[0]))
        for state in states for entry in state.schema if entry[0] == "table"
        for col in cast(tuple[tuple[object, ...], ...], entry[2])
        if type_kind(str(col[1])) == "datetime"
    }  # fmt: skip
    return frozenset(spec | declared)


def _datetime_value(value: object) -> object:
    if isinstance(value, str) and (m := _DATETIME.fullmatch(value)):
        return f"{m[1]} {m[2]}{m[3] or ':00'}"
    return value


def _comparable(
    state: DbState,
    table: str,
    volatile: frozenset[tuple[str, str]],
    datetimes: frozenset[tuple[str, str]] = frozenset(),
) -> Counter[Row]:
    columns = state.columns[table]
    keep = [i for i, c in enumerate(columns) if (table, c) not in volatile]
    as_dt = {i for i in keep if (table, columns[i]) in datetimes}
    out: Counter[Row] = Counter()
    for row, count in state.tables[table].items():
        values = (_datetime_value(row[i]) if i in as_dt else row[i] for i in keep)
        out[tuple(normalise_value(v) for v in values)] += count
    return out


def compare_states(a: DbState, b: DbState, db_name: str | None = None) -> tuple[str, ...]:
    """Names of what differs: "schema" first, then table names in order. Volatile columns of
    the named sample database (any, if None) are not compared."""
    volatile = volatile_columns(db_name)
    datetimes = _datetime_columns(db_name, a, b)
    differing: list[str] = []
    if _schema_key(a) != _schema_key(b):
        differing.append("schema")
    for table in sorted(set(a.tables) | set(b.tables)):
        if (
            table not in a.tables
            or table not in b.tables
            or a.columns[table] != b.columns[table]
            or _comparable(a, table, volatile, datetimes)
            != _comparable(b, table, volatile, datetimes)
        ):
            differing.append(table)
    return tuple(differing)


def score_write(item: TestItem, predicted_sql: str, db_path: Path) -> WriteVerdict:
    base = snapshot(db_path)
    (gold_sql,) = gold_for(item, "sqlite")
    try:
        gold = run_on_scratch_copy(db_path, gold_sql)
    except ScratchRefused as exc:
        raise RuntimeError(f"{item.id}: gold query failed: {exc}") from exc
    if not compare_states(base, gold, item.db):
        raise RuntimeError(f"{item.id}: gold query changes nothing; fix the item or the data")
    try:
        predicted = run_on_scratch_copy(db_path, predicted_sql)
    except ScratchRefused as exc:
        return WriteVerdict(correct=False, ran=False, changed=False, differing=(), error=str(exc))
    differing = compare_states(gold, predicted, item.db)
    return WriteVerdict(
        correct=not differing,
        ran=True,
        changed=bool(compare_states(base, predicted, item.db)),
        differing=differing,
    )
