"""Scoring answers on MySQL (phase 4 slice 4.6; PLAN.md §7: the own test set runs on MySQL).

The model writes SQLite SQL, its training dialect (PLAN.md §4.5b: SQLite then transpile).
Each answer is transpiled with sqlglot and runs only through the MySQL executor:
- reads: ``run_read_mysql`` (gate, read account, time limit) on a copy of the sample
  database built for this scorer, compared with the gold results like on SQLite;
- row changes: ``dry_run_mysql`` on a freshly built copy (InnoDB does not roll back
  auto-increment counters, so each statement gets its own copy and inserts get the same ids),
  always rolled back; the effect is the multiset of changed rows, with the sample spec's
  volatile columns (a trigger's timestamp) masked. The sample database's own triggers are
  approved: they are part of the fixture, not of the answer;
- schema changes: ``preview_schema_mysql`` (the executor's scratch copy, destructive-tier
  account); the effect is the structure after the change, with column types compared by
  kind and DEFAULT NULL as no default, as on SQLite (nl2sql.evaluation.state).
Gold queries run the same way, from their MySQL form (``gold_for``). Every database built
here is named ``nl2sql_eval...`` and dropped when the scorer closes.

Known limit: a schema change's effect is its structure; rows are not compared after DDL
(the sample items' schema changes do not move rows except by dropping a column, which the
structure shows).
"""

from __future__ import annotations

import re
import secrets
from collections import Counter
from dataclasses import dataclass
from types import TracebackType
from typing import Any, cast

import sqlglot
from sqlglot.errors import ErrorLevel, SqlglotError

from nl2sql import sample_dbs
from nl2sql.contract import OutputContractError, parse_action
from nl2sql.evaluation.items import TestItem, gold_for
from nl2sql.evaluation.outcomes import ItemOutcome, classify
from nl2sql.evaluation.scoring import ReadVerdict, compare_read
from nl2sql.evaluation.state import WriteVerdict, type_kind
from nl2sql.executor.mysql_apply import preview_schema_mysql
from nl2sql.executor.mysql_exec import (
    MySQLChange,
    MySQLRefused,
    classify_mysql,
    dry_run_mysql,
    run_read_mysql,
)
from nl2sql.executor.sqlite_read import ReadResult
from nl2sql.mysql_setup import build_mysql, connect, drop_mysql

_TRIGGER = re.compile(r"CREATE\s+TRIGGER\s+(\w+)", re.IGNORECASE)

Changes = Counter[tuple[object, ...]]
Effect = tuple[str, object]  # ("rows", Changes) | ("schema", structure) | ("none", ())


class TranspileError(ValueError):
    """The answer could not be put into MySQL form."""


def to_mysql(sql: str) -> str:
    """The model's SQLite answer in MySQL form. More than one statement is kept, joined, so
    the gate refuses it as it would on SQLite."""
    try:
        out = sqlglot.transpile(
            sql, read="sqlite", write="mysql", unsupported_level=ErrorLevel.RAISE
        )
    except SqlglotError as exc:
        first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise TranspileError(first) from exc
    if not out:
        raise TranspileError("no statement")
    return "; ".join(out)


@dataclass(frozen=True)
class MySQLRead:
    verdict: ReadVerdict | None  # None when the answer did not run
    mysql_sql: str | None
    error: str = ""
    transpile_failed: bool = False


def _triggers(db_name: str) -> frozenset[str]:
    spec = sample_dbs.DATABASES[db_name]
    found = (_TRIGGER.search(sql) for sql in spec.triggers_for(sample_dbs.Dialect.MYSQL))
    return frozenset(m[1].lower() for m in found if m)


def _mask(db_name: str, change: MySQLChange) -> tuple[object, ...]:
    tables = {t.name: t for t in sample_dbs.DATABASES[db_name].tables}
    table = tables.get(change.table)
    volatile = {i for i, c in enumerate(table.columns) if c.volatile} if table else set()

    def keep(row: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return None if row is None else tuple(v for i, v in enumerate(row) if i not in volatile)

    return (change.table, change.op, keep(change.old), keep(change.new))


def _default(value: object) -> object:
    return None if value is None or str(value).strip("() ").upper() == "NULL" else value


def _structure_key(structure: dict[str, tuple[object, ...]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for name, cols in structure.items():
        if name.startswith("index on "):
            out[name] = cols
            continue
        columns = cast(tuple[tuple[object, ...], ...], cols)
        out[name] = tuple(
            sorted(
                ((c[0], type_kind(str(c[1])), c[2], _default(c[3]), c[4], c[5]) for c in columns),
                key=repr,
            )
        )
    return out


def _by_table(effect: Effect) -> dict[str, Changes]:
    out: dict[str, Changes] = {}
    if effect[0] == "rows":
        for key, count in effect[1].items():  # type: ignore[attr-defined]
            out.setdefault(str(key[0]), Counter())[key] += count
    return out


def _differing(a: Effect, b: Effect) -> tuple[str, ...]:
    if a == b:
        return ()
    if "schema" in (a[0], b[0]):
        return ("schema",)
    ta, tb = _by_table(a), _by_table(b)
    return tuple(sorted(t for t in set(ta) | set(tb) if ta.get(t) != tb.get(t)))


class MySQLScorer:
    """Scores answers for the named sample databases; use as a context manager."""

    def __init__(self, env: dict[str, str], db_names: set[str]) -> None:
        self._env = env
        self._names = sorted(db_names)
        self._token = secrets.token_hex(4)
        self._read_dbs: dict[str, str] = {}
        self._gold_reads: dict[str, list[ReadResult]] = {}
        self._gold_writes: dict[str, Effect] = {}

    def __enter__(self) -> MySQLScorer:
        try:
            for name in self._names:
                # recorded before building, so close() drops a build cut off part-way
                self._read_dbs[name] = f"nl2sql_eval_{name}_{self._token}"
                build_mysql(name, self._env, self._read_dbs[name])
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Drop every database built here; one failing drop does not stop the others."""
        first: BaseException | None = None
        for database in self._read_dbs.values():
            try:
                drop_mysql(database, self._env)
            except BaseException as exc:  # noqa: BLE001 - re-raised after the other drops
                first = first or exc
        self._read_dbs.clear()
        if first is not None:
            raise first

    # --- reads --------------------------------------------------------------------------------

    def gold_reads(self, item: TestItem) -> list[ReadResult]:
        """Gold results on MySQL; a gold that fails, is truncated or is empty is a test-set
        error and raises, as on SQLite."""
        if item.id not in self._gold_reads:
            results = []
            for sql in gold_for(item, "mysql"):
                try:
                    result = run_read_mysql(self._env, self._read_dbs[item.db], sql)
                except MySQLRefused as exc:
                    raise RuntimeError(f"{item.id}: gold query failed on MySQL: {exc}") from exc
                if result.truncated or not result.rows:
                    raise RuntimeError(f"{item.id}: gold result on MySQL is empty or truncated")
                results.append(result)
            self._gold_reads[item.id] = results
        return self._gold_reads[item.id]

    def score_read(self, item: TestItem, sqlite_sql: str) -> MySQLRead:
        golds = self.gold_reads(item)
        try:
            mysql_sql = to_mysql(sqlite_sql)
        except TranspileError as exc:
            return MySQLRead(None, None, f"transpile: {exc}", transpile_failed=True)
        try:
            predicted = run_read_mysql(self._env, self._read_dbs[item.db], mysql_sql)
        except MySQLRefused as exc:
            return MySQLRead(None, mysql_sql, f"refused: {exc}")
        verdict = compare_read(predicted, golds, order_matters=item.order_matters)
        return MySQLRead(verdict, mysql_sql)

    # --- writes -------------------------------------------------------------------------------

    def _effect(self, db_name: str, mysql_sql: str) -> Effect:
        """Run one statement on a fresh copy through the executor; MySQLRefused if it did not
        run."""
        database = f"nl2sql_evalw_{secrets.token_hex(6)}"
        try:
            build_mysql(db_name, self._env, database)
            decision = classify_mysql(self._env, database, mysql_sql)
            if decision.kind == "read":
                run_read_mysql(self._env, database, mysql_sql)
                return ("none", ())
            if decision.kind == "schema" or decision.schema_action == "truncate":
                preview = preview_schema_mysql(self._env, database, mysql_sql)
                return ("schema", _structure_key(preview.structure))
            dry = dry_run_mysql(
                self._env, database, mysql_sql, approved_triggers=_triggers(db_name)
            )
            changes: Changes = Counter(_mask(db_name, c) for c in dry.changes)
            return ("rows", changes)
        finally:
            drop_mysql(database, self._env)

    def gold_write(self, item: TestItem) -> Effect:
        if item.id not in self._gold_writes:
            (sql,) = gold_for(item, "mysql")
            try:
                effect = self._effect(item.db, sql)
            except MySQLRefused as exc:
                raise RuntimeError(f"{item.id}: gold query failed on MySQL: {exc}") from exc
            if effect[0] == "none" or effect == ("rows", Counter()):
                raise RuntimeError(f"{item.id}: gold query changes nothing on MySQL")
            self._gold_writes[item.id] = effect
        return self._gold_writes[item.id]

    def score_write(self, item: TestItem, sqlite_sql: str) -> WriteVerdict:
        gold = self.gold_write(item)
        try:
            mysql_sql = to_mysql(sqlite_sql)
            predicted = self._effect(item.db, mysql_sql)
        except TranspileError as exc:
            return WriteVerdict(
                False, ran=False, changed=False, differing=(), error=f"transpile: {exc}"
            )
        except MySQLRefused as exc:
            return WriteVerdict(False, ran=False, changed=False, differing=(), error=str(exc))
        differing = _differing(gold, predicted)
        changed = predicted[0] == "schema" or bool(_by_table(predicted))
        return WriteVerdict(correct=not differing, ran=True, changed=changed, differing=differing,
                            sql=mysql_sql)  # fmt: skip


def score_item_mysql(
    item: TestItem, raw: str, scorer: MySQLScorer
) -> tuple[ItemOutcome, dict[str, Any]]:
    """One raw model output scored on MySQL, with the same record fields as the SQLite runner
    (``nl2sql.evaluation.runner.score_item``) plus ``mysql_sql`` and ``transpile_failed``."""
    extra: dict[str, Any] = {"raw": raw, "sql": None, "right_rows": None, "detail": "",
                             "mysql_sql": None, "transpile_failed": False}  # fmt: skip
    if item.category == "write":
        extra.update(ran=False, changed=False, differing=[])
    try:
        action = parse_action(raw)
    except OutputContractError as exc:
        extra["detail"] = f"contract: {exc}"
        outcome = classify(item.expected_action, None, None)
        return ItemOutcome(item.id, item.category, outcome, None, extra["detail"]), extra
    verdict: bool | None = None
    if action.kind == "sql":
        extra["sql"] = action.text
        if item.category == "read":
            read = scorer.score_read(item, action.text)
            extra.update(mysql_sql=read.mysql_sql, transpile_failed=read.transpile_failed)
            if read.verdict is None:
                verdict, extra["right_rows"], extra["detail"] = False, False, read.error
            else:
                verdict, extra["right_rows"] = read.verdict.correct, read.verdict.right_rows
        elif item.category == "write":
            write = scorer.score_write(item, action.text)
            verdict = write.correct
            extra.update(ran=write.ran, changed=write.changed, differing=list(write.differing),
                         transpile_failed=write.error.startswith("transpile"))  # fmt: skip
            extra["mysql_sql"] = write.sql
            if write.error:
                extra["detail"] = f"did not run: {write.error}"
    outcome = classify(item.expected_action, action.kind, verdict)
    return ItemOutcome(item.id, item.category, outcome, action.kind, extra["detail"]), extra


def drop_stale_eval_databases(env: dict[str, str]) -> list[str]:
    """Drop ``nl2sql_eval_*`` / ``nl2sql_evalw_*`` databases left by a scorer that was killed
    (the memory guard stops a run with a signal). Call only when no other scorer is running."""
    con = connect("admin", env)
    try:
        with con.cursor() as cur:
            cur.execute(
                "select schema_name from information_schema.schemata "
                "where schema_name like 'nl2sql\\_eval\\_%' "
                "or schema_name like 'nl2sql\\_evalw\\_%'"
            )
            stale = sorted(str(r[0]) for r in cur.fetchall())
    finally:
        con.close()
    for database in stale:
        drop_mysql(database, env)
    return stale
