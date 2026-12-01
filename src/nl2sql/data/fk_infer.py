"""Foreign-key inference (PLAN.md §4.1; phase 5 slice 5.2).

When a database declares no foreign keys, candidates are inferred: a column whose type matches
a single-column primary key of a table, whose name says it points to that table
(``name_matches``), and whose distinct values are at least 95% present in that key. Value
overlap alone misleads on integer keys (unrelated id columns overlap heavily), so all three are
required, and an inferred key is only a candidate: it reaches the prompt only after the user
confirms it (``nl2sql.data.key_store``).

The name rule was written against the declared keys of the 20 Spider dev databases; its
recovery is reported on the Spider training databases, which were not inspected
(scripts/fk_report.py).

The overlap queries are fixed text with quoted identifiers taken from the schema readers
(which check every name), never model output. Each has a deadline and all of them share a
total budget; a query that runs out of time gives no key and is reported, never a hang.
"""

from __future__ import annotations

import contextlib
import itertools
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pymysql  # type: ignore[import-untyped]

from nl2sql.data.context import MYSQL_TIMEOUT_ERRORS, mysql_ident
from nl2sql.data.schema_text import (
    PROGRESS_STEPS,
    VALUE_QUERY_SECONDS,
    Table,
    _open,
    _q,
    checked_name,
)

MIN_OVERLAP = 0.95
TOTAL_SECONDS = 30.0
MAX_PAIRS = 5000  # overlap queries per database at most; the rest are counted as not tried
# key names that say nothing about which table they belong to
_GENERIC = frozenset({"id", "code", "name", "key", "no", "num", "number"})
_MIN_NAME = 4  # shorter names (cid, uid) are too ambiguous to match on


def affinity(declared: str) -> str:
    """SQLite's type affinity rules (also applied to MySQL column types)."""
    t = declared.lower()
    if "int" in t:
        return "integer"
    if any(x in t for x in ("char", "clob", "text")):
        return "text"
    if not t or "blob" in t:
        return "blob"
    if any(x in t for x in ("real", "floa", "doub")):
        return "real"
    return "numeric"


def _same_kind(x: str, y: str) -> bool:
    return x == y or "blob" in (x, y) or {x, y} == {"integer", "numeric"}


def compatible(a: str, b: str) -> bool:
    return _same_kind(affinity(a), affinity(b))


def _compact(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _singular(name: str) -> str:
    if name.endswith("ies") and len(name) > 4:
        return name[:-3] + "y"
    if name.endswith("sses"):
        return name[:-2]
    if name.endswith("s") and not name.endswith("ss"):
        return name[:-1]
    return name


def _names_match(c: str, p: str, t: str, ts: str) -> bool:
    """``name_matches`` on names already compacted (``ts``: ``t`` made singular)."""
    if len(c) < _MIN_NAME:
        return False
    if p not in _GENERIC and len(p) >= _MIN_NAME and c.endswith(p):
        return True
    if any(x and c.endswith(x + p) for x in (t, ts)):
        return True
    return any(len(x) >= _MIN_NAME and (c.endswith(x) or x.endswith(c)) for x in (t, ts))


def name_matches(column: str, ref_table: str, ref_column: str) -> bool:
    """True when ``column``'s name says it points to ``ref_table``.``ref_column``: it ends
    with the key's own (non-generic) name, or with the table's name followed by the key's
    name, or with the table's name (as written or made singular), or the table's name ends
    with it. Case and separators are ignored."""
    t = _compact(ref_table)
    return _names_match(_compact(column), _compact(ref_column), t, _singular(t))


@dataclass(frozen=True)
class Candidate:
    table: str
    column: str
    ref_table: str
    ref_column: str
    named: bool  # passes the name rule

    def as_fk(self) -> tuple[str, str, str]:
        return (self.column, self.ref_table, self.ref_column)

    def as_text(self) -> str:
        """The candidate as the user is asked about it (names from the schema reader)."""
        return f"{self.table}.{self.column} = {self.ref_table}.{self.ref_column}"

    def key(self) -> tuple[str, str, str, str]:
        """Case-folded identity, for comparing with stored decisions and declared keys."""
        return (self.table.lower(), self.column.lower(),
                self.ref_table.lower(), self.ref_column.lower())  # fmt: skip


def declares_keys(tables: Sequence[Table]) -> bool:
    return any(t.foreign_keys for t in tables)


def strip_keys(tables: Sequence[Table]) -> tuple[Table, ...]:
    return tuple(replace(t, foreign_keys=()) for t in tables)


def pairs(
    tables: Sequence[Table], *, require_names: bool = True, max_pairs: int | None = None
) -> list[Candidate]:
    """Every (column, single-column primary key of a table) pair with compatible types and,
    unless ``require_names`` is off, a matching name; a key never points to itself. Names and
    affinities are worked out once per column, and the list stops at ``max_pairs``."""
    return list(itertools.islice(_pairs(tables, require_names), max_pairs))


def _pairs(tables: Sequence[Table], require_names: bool) -> Iterator[Candidate]:
    parents = []
    for t in tables:
        keys = [c for c in t.columns if c.primary_key]
        if len(keys) == 1:
            tc = _compact(t.name)
            parents.append((t.name, keys[0].name, affinity(keys[0].type),
                            _compact(keys[0].name), tc, _singular(tc)))  # fmt: skip
    for t in tables:
        for col in t.columns:
            ca, cc = affinity(col.type), _compact(col.name)
            for ptable, pkey, pa, pc, tc, ts in parents:
                if ptable == t.name and pkey == col.name:
                    continue
                if not _same_kind(ca, pa):
                    continue
                named = _names_match(cc, pc, tc, ts)
                if named or not require_names:
                    yield Candidate(t.name, col.name, ptable, pkey, named)


@dataclass(frozen=True)
class Inference:
    keys: tuple[Candidate, ...]  # candidates for the user to confirm
    low_overlap: tuple[Candidate, ...]  # under 95% of the child's values found
    no_rows: tuple[Candidate, ...]  # the child column holds no values
    timed_out: tuple[Candidate, ...]  # the overlap query ran out of time
    not_tried: int = 0  # pairs left when the total budget ran out, or past MAX_PAIRS


# (candidate, both columns hold text, seconds) -> (distinct child values, found in parent),
# or None when out of time
Overlap = Callable[[Candidate, bool, float], "tuple[int, int] | None"]


def _infer(
    tables: Sequence[Table],
    overlap: Overlap,
    *,
    require_names: bool,
    query_seconds: float,
    total_seconds: float,
) -> Inference:
    """Names are checked again here (the readers already do), so a ``Table`` built some
    other way cannot put an unsafe name into a statement."""
    for t in tables:
        checked_name(t.name)
        for c in t.columns:
            checked_name(c.name)
    types = {(t.name, c.name): c.type for t in tables for c in t.columns}
    deadline = time.monotonic() + total_seconds
    keys, low, empty, timed = [], [], [], []
    not_tried = 0
    for i, cand in enumerate(_pairs(tables, require_names)):
        left = min(query_seconds, deadline - time.monotonic())
        if left <= 0 or i >= MAX_PAIRS:  # counted, not kept: a huge schema cannot fill memory
            not_tried += 1
            continue
        text = all(
            affinity(types[k]) == "text"
            for k in ((cand.table, cand.column), (cand.ref_table, cand.ref_column))
        )
        result = overlap(cand, text, left)
        if result is None:
            timed.append(cand)
        elif result[0] == 0:
            empty.append(cand)
        elif result[1] * 100 >= round(MIN_OVERLAP * 100) * result[0]:
            keys.append(cand)
        else:
            low.append(cand)
    return Inference(tuple(keys), tuple(low), tuple(empty), tuple(timed), not_tried)


def _overlap_sql(child: str, column: str, parent: str, key: str, hint: str = "") -> str:
    return (
        f"select {hint}count(*), count(p.v) from "  # noqa: S608
        f"(select distinct {column} as v from {child} where {column} is not null) d "
        f"left join (select distinct {key} as v from {parent} where {key} is not null) p "
        f"on d.v = p.v"
    )


def infer_sqlite(
    db_path: Path,
    tables: Sequence[Table],
    *,
    require_names: bool = True,
    query_seconds: float = VALUE_QUERY_SECONDS,
    total_seconds: float = TOTAL_SECONDS,
) -> Inference:
    """``tables`` as ``schema_text.read_schema`` gave them for ``db_path`` (with the declared
    keys stripped when measuring). Opens the file read-only, as the schema reader does."""
    con = _open(db_path)

    def overlap(c: Candidate, text: bool, seconds: float) -> tuple[int, int] | None:
        end = time.monotonic() + seconds
        con.set_progress_handler(lambda: int(time.monotonic() > end), PROGRESS_STEPS)
        try:
            row = con.execute(
                _overlap_sql(_q(c.table), _q(c.column), _q(c.ref_table), _q(c.ref_column))
            ).fetchone()  # fmt: skip
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):  # the deadline
                return None
            raise
        finally:
            con.set_progress_handler(None, 0)
        return int(row[0]), int(row[1])

    try:
        return _infer(tables, overlap, require_names=require_names,
                      query_seconds=query_seconds, total_seconds=total_seconds)  # fmt: skip
    finally:
        con.close()


def infer_mysql(
    con: pymysql.connections.Connection,
    database: str,
    tables: Sequence[Table],
    *,
    require_names: bool = True,
    query_seconds: float = VALUE_QUERY_SECONDS,
    total_seconds: float = TOTAL_SECONDS,
) -> Inference:
    """``tables`` as ``context.read_schema_mysql`` gave them for ``database``. Give it a
    dedicated read-tier connection: it ends with a rollback. Text keys are compared on exact
    bytes (utf8mb4_bin), as SQLite compares text. Statements take no parameters, so a ``%``
    in a name is never read as a placeholder."""

    def overlap(c: Candidate, text: bool, seconds: float) -> tuple[int, int] | None:
        def value(column: str) -> str:
            col = mysql_ident(column)
            return f"convert({col} using utf8mb4) collate utf8mb4_bin" if text else col

        db = mysql_ident(database)
        sql = _overlap_sql(
            f"{db}.{mysql_ident(c.table)}", value(c.column),
            f"{db}.{mysql_ident(c.ref_table)}", value(c.ref_column),
            hint=f"/*+ MAX_EXECUTION_TIME({max(1, int(seconds * 1000))}) */ ",
        )  # fmt: skip
        try:
            with con.cursor() as cur:
                cur.execute(sql)
                row: Any = cur.fetchone()
        except pymysql.err.OperationalError as exc:
            if exc.args and exc.args[0] in MYSQL_TIMEOUT_ERRORS:
                return None
            raise
        finally:
            con.rollback()  # no snapshot or metadata locks held between queries
        return int(row[0]), int(row[1] or 0)

    try:
        return _infer(tables, overlap, require_names=require_names,
                      query_seconds=query_seconds, total_seconds=total_seconds)  # fmt: skip
    finally:
        with contextlib.suppress(pymysql.Error):  # a dead connection must not hide the error
            con.rollback()
