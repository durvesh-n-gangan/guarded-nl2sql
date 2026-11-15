"""Write scoring by resulting database state (PLAN.md §7 "Writes").

The gold and the predicted statement each run on their own fresh copy of the item's
database (``nl2sql.executor.sqlite_scratch``); the prediction is correct when the two
resulting states are equal: the same schema and, for every table, the same multiset of
normalised rows. Columns marked volatile in the sample-database spec (filled by the engine
at run time, such as a trigger's timestamp) are left out of the comparison.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from nl2sql.evaluation.items import TestItem
from nl2sql.evaluation.scoring import normalise_value
from nl2sql.executor.db_state import DbState, Row, snapshot
from nl2sql.executor.sqlite_scratch import ScratchRefused, run_on_scratch_copy
from nl2sql.sample_dbs import volatile_columns

__all__ = ["WriteVerdict", "compare_states", "score_write", "snapshot"]


@dataclass(frozen=True)
class WriteVerdict:
    correct: bool
    ran: bool  # the prediction executed without error
    changed: bool  # the prediction changed the database at all
    differing: tuple[str, ...]  # "schema" and/or table names where it differs from gold
    error: str = ""  # why the prediction did not run (authorizer refusal, SQL error, timeout)


def _comparable(state: DbState, table: str, volatile: frozenset[tuple[str, str]]) -> Counter[Row]:
    columns = state.columns[table]
    keep = [i for i, c in enumerate(columns) if (table, c) not in volatile]
    out: Counter[Row] = Counter()
    for row, count in state.tables[table].items():
        out[tuple(normalise_value(row[i]) for i in keep)] += count
    return out


def compare_states(a: DbState, b: DbState, db_name: str | None = None) -> tuple[str, ...]:
    """Names of what differs: "schema" first, then table names in order. Volatile columns of
    the named sample database (any, if None) are not compared."""
    volatile = volatile_columns(db_name)
    differing: list[str] = []
    if a.schema != b.schema:
        differing.append("schema")
    for table in sorted(set(a.tables) | set(b.tables)):
        if (
            table not in a.tables
            or table not in b.tables
            or a.columns[table] != b.columns[table]
            or _comparable(a, table, volatile) != _comparable(b, table, volatile)
        ):
            differing.append(table)
    return tuple(differing)


def score_write(item: TestItem, predicted_sql: str, db_path: Path) -> WriteVerdict:
    base = snapshot(db_path)
    (gold_sql,) = item.gold_sql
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
