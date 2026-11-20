"""Scoring a predicted read against gold (PLAN.md §7 "Metrics").

Execution accuracy on normalised result sets.
- Values are normalised so the two engines compare equal: numbers by value, rounded to
  12 significant figures (12.5 == Decimal("12.50"); 0.1 + 0.2 == 0.3), dates and datetimes as
  ISO text, booleans as integers. Text is compared exactly: 'Paid' and 'paid' are different
  data, and NULL differs from '' and from 0. Rounding is to a grid, so two values a hair apart
  can still land on either side of a rounding boundary; with 12 significant figures this
  needs a difference near 1e-12 relative, which real answers do not produce.
- Rows are compared as a multiset (duplicates count) unless the item says order matters.
  This is stricter than Spider's set comparison, so absolute numbers are not comparable
  with Spider's own evaluator; the Spider secondary number uses the official evaluator.
- Column names never matter for ``correct``, and column order does not matter for results
  of up to MAX_PERMUTED_COLUMNS columns (wider results are compared in the given order).
- ``right_rows`` is reported apart from ``correct`` (PLAN.md §7: wrong rows counted apart
  from wrong columns). A prediction has the right rows when
  * it is correct, or
  * it has extra columns and some choice of its columns reproduces a gold result exactly, or
  * it has fewer columns, each named like a gold column (case-insensitive, table prefix
    dropped), and the gold result projected on those columns equals it.
  Matching a narrower result by content alone was rejected: a single low-cardinality column
  (a status) would "match" by coincidence (slice 1.2 review).
- A truncated prediction is never correct and never has the right rows.
- A gold query whose result is empty is a test-set error: any wrong filter that also
  returns nothing would score correct (``gold_results`` raises).
- Known limit: results are compared on one database instance, so a wrong query that happens
  to return the gold rows on this data scores correct. Spider's test-suite evaluator uses
  many perturbed copies; that is planned for the final evaluation (phase 8).
"""

from __future__ import annotations

import datetime as dt
import itertools
from collections import Counter
from dataclasses import dataclass
from decimal import Context, Decimal
from pathlib import Path

from nl2sql.evaluation.items import TestItem, gold_for
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read

MAX_PERMUTED_COLUMNS = 8
_SIGNIFICANT = Context(prec=12)

Row = tuple[object, ...]


def normalise_value(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, bool):
        return ("num", Decimal(int(value)))
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite():  # SQLite can return inf; NaN never equals itself
            return ("num", str(number))
        return ("num", _SIGNIFICANT.plus(number).normalize(_SIGNIFICANT))
    if isinstance(value, dt.datetime):
        return ("text", value.isoformat(sep=" "))
    if isinstance(value, dt.date):
        return ("text", value.isoformat())
    if isinstance(value, str):
        return ("text", value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ("bytes", bytes(value))
    return ("other", repr(value))


@dataclass(frozen=True)
class ReadVerdict:
    correct: bool
    right_rows: bool
    matched_gold: int | None  # index of the gold answer that matched, if correct


@dataclass(frozen=True)
class _Table:
    names: tuple[str, ...]
    rows: list[Row]

    @property
    def width(self) -> int:
        return len(self.names) if self.names else (len(self.rows[0]) if self.rows else 0)


def _table(result: ReadResult) -> _Table:
    names = tuple(c.split(".")[-1].strip('"`[] ').lower() for c in result.columns)
    rows = [tuple(normalise_value(v) for v in row) for row in result.rows]
    return _Table(names, rows)


def _same(a: list[Row], b: list[Row], order_matters: bool) -> bool:
    return a == b if order_matters else Counter(a) == Counter(b)


def _project(rows: list[Row], columns: tuple[int, ...]) -> list[Row]:
    return [tuple(row[i] for i in columns) for row in rows]


def _equal(pred: _Table, gold: _Table, order: bool) -> bool:
    """Equal under some ordering of the columns."""
    if pred.width != gold.width or len(pred.rows) != len(gold.rows):
        return False
    if not pred.rows:
        return True
    if pred.width > MAX_PERMUTED_COLUMNS:
        return _same(pred.rows, gold.rows, order)
    return any(
        _same(_project(pred.rows, perm), gold.rows, order)
        for perm in itertools.permutations(range(pred.width))
    )


def _rows_agree(pred: _Table, gold: _Table, order: bool) -> bool:
    if len(pred.rows) != len(gold.rows) or not gold.rows:
        return False
    if pred.width > gold.width:  # extra columns: some choice of them reproduces gold exactly
        if pred.width > MAX_PERMUTED_COLUMNS:
            return False
        return any(
            _same(_project(pred.rows, cols), gold.rows, order)
            for cols in itertools.permutations(range(pred.width), gold.width)
        )
    if pred.width < gold.width:  # missing columns: align the ones present by name
        try:
            positions = tuple(gold.names.index(name) for name in pred.names)
        except ValueError:
            return False
        if not positions or len(set(positions)) != len(positions):
            return False
        return _same(_project(gold.rows, positions), pred.rows, order)
    return False


def compare_read(
    predicted: ReadResult, golds: list[ReadResult], *, order_matters: bool = False
) -> ReadVerdict:
    if not golds:
        raise ValueError("compare_read needs at least one gold result")
    if predicted.truncated:
        return ReadVerdict(correct=False, right_rows=False, matched_gold=None)
    pred = _table(predicted)
    tables = [_table(g) for g in golds]
    for index, gold in enumerate(tables):
        if _equal(pred, gold, order_matters):
            return ReadVerdict(correct=True, right_rows=True, matched_gold=index)
    right_rows = any(_rows_agree(pred, gold, order_matters) for gold in tables)
    return ReadVerdict(correct=False, right_rows=right_rows, matched_gold=None)


def gold_results(item: TestItem, db_path: Path) -> list[ReadResult]:
    """Run every gold query of a read item through the read path.

    A gold query that fails, is truncated or returns no rows is an error in the test set,
    never a wrong answer by the model, so it raises.
    """
    results: list[ReadResult] = []
    for sql in gold_for(item, "sqlite"):
        try:
            result = run_read(db_path, sql)
        except ReadRefused as exc:
            raise RuntimeError(f"{item.id}: gold query failed: {exc}") from exc
        if result.truncated:
            raise RuntimeError(f"{item.id}: gold result was truncated; raise the row limit")
        if not result.rows:
            raise RuntimeError(
                f"{item.id}: gold result is empty, so a wrong query returning nothing would "
                "score correct; change the item or the data"
            )
        results.append(result)
    return results


def score_read(item: TestItem, predicted: ReadResult, db_path: Path) -> ReadVerdict:
    return compare_read(predicted, gold_results(item, db_path), order_matters=item.order_matters)
