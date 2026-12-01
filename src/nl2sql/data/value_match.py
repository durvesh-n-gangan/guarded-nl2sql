"""Value retrieval (PLAN.md §4.1; phase 5 slice 5.3).

Words of the question are matched to the database's stored text values, so the model writes
``status = 'refunded'`` with the stored spelling instead of guessing. A match is shown in that
column's ``[values: ...]`` list, the format the model was trained on (no training prompt had a
separate hints section, PLAN §6): first in the list, which keeps its trained length of
``SHOWN_VALUES``. On a column with many distinct values this shows one value where training
only ever showed a column's few values, an untrained use of trained syntax; the slice 5.3
report says so.

Matching is exact after folding case, punctuation and spacing, on runs of up to ``MAX_NGRAM``
words, longest first; runs made only of common words or digits are skipped. Matched values pass
the same filter as example values (short, no control or separator characters), the only path
by which stored text reaches the prompt (``schema_text.safe_value``). Values are read through
the schema reader's read-only connection with a deadline per query, a total budget, a cap per
column (the first values in sort order, so a capped column reads the same values every time),
and caps on columns and values per database; the question is cut at ``MAX_QUESTION_WORDS``.
What is skipped, capped or not read is counted.

The question selects which values are shown, never which SQL runs: every statement is fixed
text with quoted names from the schema reader. Accepted exposure (security review, 1 Dec): a
question that names a stored value exactly gets its stored spelling back in the prompt, also
from columns of unique values (names, emails) that example values leave out, so a user can
confirm that a value exists. The model's SQL still passes the gate and the tier's grants. In
the deployed tool (phase 7) the index must be built only from columns the user's tier can
read, and rebuilt when the database changes.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nl2sql.data.fk_infer import affinity
from nl2sql.data.schema_text import (
    MAX_VALUE_CHARS,
    PROGRESS_STEPS,
    SHOWN_VALUES,
    VALUE_QUERY_SECONDS,
    Table,
    _open,
    _q,
    safe_value,
)

MAX_MATCHES = 5  # values added to one prompt at most
MAX_PER_COLUMN = 5000  # distinct values read from one column at most
MAX_NGRAM = 6  # words in one matched run at most
MAX_COLUMNS_PER_RUN = 3  # columns one run of words may match
MAX_QUESTION_WORDS = 200  # words of the question looked at; a longer question is cut there
MAX_COLUMNS = 500  # columns read per database at most; the rest are counted as not read
MAX_TOTAL_VALUES = 500_000  # values kept per database at most; then reading stops
TOTAL_SECONDS = 30.0
_COMMON_LINES = (
    "a an the of in on at to for from by with and or not no is are was were be been being",
    "what which who whom whose when where why how many much list show give find tell return",
    "all each every any some that this these those do does did has have had there their its",
    "it as than then more most less least number count name names me my i",
)
_COMMON = frozenset(w for line in _COMMON_LINES for w in line.split())


@dataclass(frozen=True, slots=True)
class Match:
    table: str
    column: str
    value: str  # the stored spelling


def _fold(text: str) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text.lower()).split())


def _informative(folded: str) -> bool:
    """Has a word that is not common, not only digits and longer than one character."""
    return any(len(w) > 1 and w not in _COMMON and not w.isdigit() for w in folded.split())


class ValueIndex:
    def __init__(
        self, entries: dict[str, list[Match]], skipped: int, capped: int, not_read: int
    ) -> None:
        self._entries = entries
        self.skipped_columns = skipped  # out of time: the budget ran out or a query timed out
        self.capped_columns = capped  # more than MAX_PER_COLUMN distinct values: partly read
        # not read, the same on every run: a value too large for the engine's limits, or past
        # MAX_COLUMNS or MAX_TOTAL_VALUES
        self.not_read_columns = not_read

    @classmethod
    def from_sqlite(
        cls,
        db_path: Path,
        tables: Sequence[Table],
        *,
        query_seconds: float = VALUE_QUERY_SECONDS,
        total_seconds: float = TOTAL_SECONDS,
    ) -> ValueIndex:
        """``tables`` as ``schema_text.read_schema`` gave them for ``db_path``. Text and
        untyped columns are read; only values stored as text are kept."""
        con = _open(db_path)
        try:
            return cls._build(
                tables,
                lambda t, c, left: _distinct(con, t, c, left),
                query_seconds=query_seconds,
                total_seconds=total_seconds,
            )
        finally:
            con.close()

    @classmethod
    def from_mysql(
        cls,
        con: Any,
        database: str,
        tables: Sequence[Table],
        *,
        query_seconds: float = VALUE_QUERY_SECONDS,
        total_seconds: float = TOTAL_SECONDS,
    ) -> ValueIndex:
        """``tables`` as ``context.read_schema_mysql`` gave them, read through ``con``: give it
        the read-tier account, so the index holds only values that tier may read (a column it
        may not select is counted as not read). Values are compared on exact bytes, as SQLite
        compares text. Ends with a rollback."""
        try:
            return cls._build(
                tables,
                lambda t, c, left: _distinct_mysql(con, database, t, c, left),
                query_seconds=query_seconds,
                total_seconds=total_seconds,
            )
        finally:
            con.rollback()

    @classmethod
    def _build(
        cls,
        tables: Sequence[Table],
        distinct: Callable[[str, str, float], list[str]],
        *,
        query_seconds: float,
        total_seconds: float,
    ) -> ValueIndex:
        deadline = time.monotonic() + total_seconds
        entries: dict[str, list[Match]] = {}
        seen: set[tuple[str, str, str]] = set()  # (table, column, folded): one spelling each
        skipped = capped = not_read = read = kept = 0
        for t in tables:
            for c in t.columns:
                if affinity(c.type) not in ("text", "blob"):
                    continue
                if read >= MAX_COLUMNS or kept >= MAX_TOTAL_VALUES:
                    not_read += 1
                    continue
                left = min(query_seconds, deadline - time.monotonic())
                rows = distinct(t.name, c.name, left) if left > 0 else _TIMED_OUT
                if rows is _TIMED_OUT:
                    skipped += 1
                    continue
                if rows is _TOO_BIG:
                    not_read += 1
                    continue
                read += 1
                if len(rows) > MAX_PER_COLUMN:
                    capped += 1
                for value in rows[:MAX_PER_COLUMN]:
                    key = _fold(value)
                    if not (safe_value(value) and key and _informative(key)):
                        continue
                    if (t.name, c.name, key) in seen:  # "Foo" and "foo": the first only
                        continue
                    seen.add((t.name, c.name, key))
                    entries.setdefault(key, []).append(Match(t.name, c.name, value))
                    kept += 1
        return cls(entries, skipped, capped, not_read)

    def match(self, question: str) -> list[Match]:
        """Stored values equal to runs of the question's words, longest runs first; a word
        used by a longer match is not matched again. At most ``MAX_MATCHES``."""
        words = _fold(question).split()[:MAX_QUESTION_WORDS]
        used = [False] * len(words)
        found: list[Match] = []
        for size in range(min(MAX_NGRAM, len(words)), 0, -1):
            for i in range(len(words) - size + 1):
                if any(used[i : i + size]):
                    continue
                key = " ".join(words[i : i + size])
                hits = self._entries.get(key) if _informative(key) else None
                if not hits:
                    continue
                used[i : i + size] = [True] * size
                for m in hits[:MAX_COLUMNS_PER_RUN]:
                    if m not in found:
                        found.append(m)
                    if len(found) == MAX_MATCHES:  # longest first: these are the ones kept
                        return found
        return found


_TIMED_OUT: list[str] = []  # sentinels, told apart by identity
_TOO_BIG: list[str] = []


def _distinct(con: sqlite3.Connection, table: str, column: str, seconds: float) -> list[str]:
    """The column's distinct text values in sort order, ``_TIMED_OUT`` past the deadline, or
    ``_TOO_BIG`` when a value exceeds the engine's length limit."""
    end = time.monotonic() + seconds
    con.set_progress_handler(lambda: int(time.monotonic() > end), PROGRESS_STEPS)
    col = _q(column)
    try:
        rows = con.execute(
            f"select distinct {col} from {_q(table)} "  # noqa: S608
            f"where typeof({col}) = 'text' and length({col}) <= ? order by 1 limit ?",
            (MAX_VALUE_CHARS, MAX_PER_COLUMN + 1),
        ).fetchall()
    except sqlite3.DataError as exc:
        if "too big" in str(exc):
            return _TOO_BIG
        raise
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):  # the deadline
            return _TIMED_OUT
        if "too big" in str(exc):
            return _TOO_BIG
        raise
    finally:
        con.set_progress_handler(None, 0)
    return [str(r[0]) for r in rows]


def _distinct_mysql(con: Any, database: str, table: str, column: str, seconds: float) -> list[str]:
    """As ``_distinct``, on MySQL: exact-byte distinct text values in sort order; a column the
    account may not read, or a value too large, gives ``_TOO_BIG`` (not read)."""
    import pymysql  # type: ignore[import-untyped]

    from nl2sql.data.context import MYSQL_TIMEOUT_ERRORS, mysql_ident

    col = mysql_ident(column)
    value = f"convert({col} using utf8mb4) collate utf8mb4_bin"
    sql = (
        f"select /*+ MAX_EXECUTION_TIME({max(1, int(seconds * 1000))}) */ distinct {value} "  # noqa: S608
        f"from {mysql_ident(database)}.{mysql_ident(table)} where {col} is not null "
        f"and char_length({col}) <= {MAX_VALUE_CHARS} order by 1 limit {MAX_PER_COLUMN + 1}"
    )
    try:
        with con.cursor() as cur:
            cur.execute(sql)
            rows = cur.fetchall()
    except pymysql.err.OperationalError as exc:
        if exc.args and exc.args[0] in MYSQL_TIMEOUT_ERRORS:
            return _TIMED_OUT
        if exc.args and exc.args[0] in (1142, 1143):  # this account may not read it
            return _TOO_BIG
        raise
    return [str(r[0]) for r in rows]


def with_matches(tables: Sequence[Table], matches: Sequence[Match]) -> tuple[Table, ...]:
    """``tables`` with each matched value first in its column's ``[values: ...]`` list, which
    keeps at most ``SHOWN_VALUES`` entries. A value already shown, an unsafe value or a
    column that is not there changes nothing; with no match the tables are returned as
    they are, so the prompt is byte-identical to the one without value retrieval."""
    by_column: dict[tuple[str, str], list[str]] = {}
    for m in matches:
        if safe_value(m.value):
            by_column.setdefault((m.table, m.column), []).append(m.value)
    out = []
    for t in tables:
        columns = []
        for c in t.columns:
            new = [v for v in by_column.get((t.name, c.name), []) if v not in c.values]
            if new:
                kept = tuple(dict.fromkeys([*new, *c.values]))[:SHOWN_VALUES]
                c = replace(c, values=kept)
            columns.append(c)
        out.append(t if tuple(columns) == t.columns else replace(t, columns=tuple(columns)))
    return tuple(out)
