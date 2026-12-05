"""MySQL backend (PLAN.md §4.5b, measured in phase 0 slice 0.4): read path and DML dry run.

Layers mirror the SQLite executor, with MySQL's own boundary:

- the schema (tables, indexes, primary keys, foreign keys, triggers) is read from
  information_schema for the one target database;
- the gate (``nl2sql.gate``, MySQL dialect) checks the statement first; it rejects executable
  comments, qualified names (tier accounts can see every ``nl2sql_*`` database),
  information_schema, CREATE/DROP DATABASE and everything else measured in slice 0.4;
- the statement runs as the account of its tier (read, add, change, ddl), which holds only
  that tier's grants: the engine boundary if the gate is wrong;
- reads: ``MAX_EXECUTION_TIME`` and an N+1 row cap. Writes: a client-side deadline that
  kills the query from a second connection, because MAX_EXECUTION_TIME does not cover
  writes (slice 0.4).

Dry run of row changes: MySQL triggers run with their definer's rights and are not limited
by the tier's grants (slice 0.4), so every trigger on a table the statement can reach must be
approved first. Foreign-key cascades fire no triggers in MySQL, so changes are found by
snapshotting every reachable table (target, cascade children, approved triggers' targets)
before and after inside the transaction, which is always rolled back. InnoDB keeps an
AUTO_INCREMENT counter advanced after a rollback, so a counter the dry run moved is set back
afterwards (as the ddl account, an in-place metadata change) unless another session has moved
it since; MySQL never sets a counter below the highest id in use. Schema changes commit
implicitly in MySQL and are previewed on a scratch copy (slice 2.8b).
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
from collections import Counter
from dataclasses import dataclass
from typing import Any

import pymysql  # type: ignore[import-untyped]

from nl2sql import gate
from nl2sql.executor.sqlite_read import ReadResult
from nl2sql.executor.tiers import DeleteBudget, Tier, assign_tier, escalate_tables
from nl2sql.mysql_setup import connect

_log = logging.getLogger(__name__)
_TIER_ACCOUNT = {Tier.READ: "read", Tier.ADD: "add", Tier.CHANGE: "change", Tier.DESTRUCTIVE: "ddl"}
# A trigger body is followed by every table name it mentions (an over-approximation: tables
# it only reads are snapshotted too). Bodies that call procedures, run dynamic SQL or name a
# project database cannot be followed and are refused (slice 2.8c review: a write regex
# missed REPLACE, joins and qualified names). The definer (admin) is granted nothing outside
# nl2sql_% databases, so those are the only other places a trigger could write.
_WORD = re.compile(r"\w+")
_UNFOLLOWABLE = re.compile(r"\b(?:call|prepare|execute)\b|\bnl2sql_\w*`?\s*\.", re.IGNORECASE)


class MySQLRefused(Exception):
    """The statement was refused, stopped or failed; nothing changed. The message says why."""


@dataclass(frozen=True)
class MySQLChange:
    table: str
    op: str  # I, U or D
    old: tuple[str, ...] | None
    new: tuple[str, ...] | None


@dataclass(frozen=True)
class MySQLDryRun:
    decision: gate.GateDecision
    tier: Tier
    changes: tuple[MySQLChange, ...]
    cascade_tables: frozenset[str]
    writable: frozenset[str]


def _bq(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def connect_tier(
    account: str, env: dict[str, str], database: str
) -> pymysql.connections.Connection:
    return connect(account, env, database)


@dataclass(frozen=True)
class _Schema:
    gate: gate.Schema
    fks: tuple[tuple[str, str, str], ...]  # (child, parent, delete rule)
    triggers: dict[str, tuple[str, str]]  # name -> (table, action statement)
    non_transactional: frozenset[str] = frozenset()  # e.g. MyISAM: cannot be rolled back


def _schema(env: dict[str, str], database: str) -> _Schema:
    # Read as admin: MySQL hides triggers in information_schema from accounts without the
    # TRIGGER privilege, so the read account would see none and an unapproved trigger would
    # run unnoticed (slice 2.8a). Admin runs only these fixed queries, never model SQL.
    con = connect("admin", env, database)
    try:
        with con.cursor() as cur:
            cur.execute(
                "select lower(table_name) from information_schema.tables "
                "where table_schema = %s and table_type = 'BASE TABLE'",
                (database,),
            )
            tables = frozenset(r[0] for r in cur.fetchall())
            cur.execute(
                "select lower(table_name), lower(column_name), seq_in_index, lower(index_name) "
                "from information_schema.statistics where table_schema = %s",
                (database,),
            )
            keys: dict[str, list[tuple[int, str]]] = {}
            indexes: dict[str, str] = {}
            for table, column, seq, index in cur.fetchall():
                if index == "primary":
                    keys.setdefault(table, []).append((int(seq), column))
                else:
                    indexes[index] = table
            cur.execute(
                "select lower(table_name), lower(referenced_table_name), "
                "case when delete_rule in ('CASCADE', 'SET NULL') "
                "or update_rule in ('CASCADE', 'SET NULL') then 'CASCADE' else 'NO ACTION' end "
                "from information_schema.referential_constraints where constraint_schema = %s",
                (database,),
            )
            fks = tuple((c, p, str(r).upper()) for c, p, r in cur.fetchall())
            cur.execute(
                "select lower(trigger_name), lower(event_object_table), action_statement "
                "from information_schema.triggers where trigger_schema = %s",
                (database,),
            )
            triggers = {n: (t, str(s)) for n, t, s in cur.fetchall()}
            cur.execute(
                "select lower(table_name) from information_schema.tables where table_schema = %s "
                "and table_type = 'BASE TABLE' and engine <> 'InnoDB'",
                (database,),
            )
            non_transactional = frozenset(r[0] for r in cur.fetchall())
    finally:
        con.close()
    schema = gate.Schema(
        tables=tables,
        indexes=indexes,
        keys={t: tuple(c for _, c in sorted(cols)) for t, cols in keys.items()},
    )
    return _Schema(gate=schema, fks=fks, triggers=triggers, non_transactional=non_transactional)


def _check(env: dict[str, str], database: str, sql: str) -> tuple[_Schema, gate.GateDecision]:
    schema = _schema(env, database)
    try:
        return schema, gate.check(sql, schema.gate, dialect="mysql")
    except gate.GateRejected as exc:
        raise MySQLRefused(exc.reason) from exc


def classify_mysql(env: dict[str, str], database: str, sql: str) -> gate.GateDecision:
    """The gate's decision for ``sql`` against ``database``'s live schema, or MySQLRefused.
    Runs nothing; the caller picks the path (read, row dry run, schema preview) from it."""
    return _check(env, database, sql)[1]


def run_read_mysql(
    env: dict[str, str], database: str, sql: str, *, max_rows: int = 1000, timeout_s: float = 5.0
) -> ReadResult:
    _, decision = _check(env, database, sql)
    if decision.kind != "read":
        raise MySQLRefused(f"not a read: a {decision.kind} needs tier {assign_tier(decision).name}")
    con = connect("read", env, database)
    try:
        with con.cursor() as cur:
            cur.execute("set session max_execution_time = %s", (int(timeout_s * 1000),))
            try:
                cur.execute(decision.sql)
                fetched = cur.fetchmany(max_rows + 1)
            except pymysql.err.MySQLError as exc:
                raise MySQLRefused(str(exc.args[-1]) if exc.args else str(exc)) from exc
            columns = tuple(str(d[0]) for d in (cur.description or ()))
        con.rollback()
    finally:
        con.close()
    return ReadResult(
        columns=columns,
        rows=tuple(tuple(r) for r in fetched[:max_rows]),
        truncated=len(fetched) > max_rows,
    )


def _run_with_deadline(
    env: dict[str, str], con: pymysql.connections.Connection, sql: str, timeout_s: float
) -> None:
    """Run ``sql``; kill it from an admin connection if it outlives ``timeout_s``."""
    killed = threading.Event()
    kill_failed: list[str] = []
    finished = False
    lock = threading.Lock()
    thread_id = con.thread_id()

    def kill() -> None:
        with lock:
            if finished:
                return
            killed.set()
        try:
            admin = connect("admin", env)
            try:
                with admin.cursor() as cur:
                    cur.execute(f"kill query {int(thread_id)}")
            finally:
                admin.close()
        except pymysql.err.MySQLError as exc:
            # Either the query finished in the meantime (harmless) or the kill could not be
            # sent; keep the reason so a stuck query is not reported as a plain timeout.
            kill_failed.append(str(exc.args[-1]) if exc.args else str(exc))

    timer = threading.Timer(timeout_s, kill)
    timer.daemon = True
    timer.start()
    try:
        with con.cursor() as cur:
            cur.execute(sql)
    except pymysql.err.MySQLError as exc:
        if killed.is_set():
            raise MySQLRefused(_timeout_message(timeout_s, kill_failed)) from exc
        raise MySQLRefused(str(exc.args[-1]) if exc.args else str(exc)) from exc
    finally:
        with lock:
            finished = True
        timer.cancel()
        timer.join()
    if killed.is_set():
        raise MySQLRefused(_timeout_message(timeout_s, kill_failed))


def _counters(cur: Any, database: str, tables: frozenset[str]) -> dict[str, int]:
    """The current AUTO_INCREMENT counter of each of ``tables`` that has one (read live, not
    from the cached statistics)."""
    cur.execute("set session information_schema_stats_expiry = 0")
    cur.execute(
        "select lower(table_name), auto_increment from information_schema.tables "
        "where table_schema = %s and auto_increment is not null",
        (database,),
    )
    return {str(t): int(v) for t, v in cur.fetchall() if str(t) in tables}


def _reset_counters(
    env: dict[str, str], database: str, start: dict[str, int], used: dict[str, int]
) -> None:
    """Set back each counter the rolled-back dry run moved (``start`` before it, ``used``
    inside it), only if it still stands where the dry run left it: if another session has
    inserted since, its value stays. A failure (including a 3 s lock wait) is logged, never
    raised: the counter is cosmetic and the dry run's own result or error matters more.
    Accepted residual: a row another session inserts and deletes inside the dry run's own
    window is not seen, and its freed id can be handed out again."""
    moved = {t: v for t, v in start.items() if used.get(t, v) != v}
    if not moved:
        return
    try:
        # The ddl account by design: only it holds ALTER, and the statement is fixed (table
        # names from information_schema within the dry run's writable tables, values read
        # before the model's statement ran), so the model's SQL cannot choose what changes.
        con = connect("ddl", env, database, read_timeout=10)
        try:
            with con.cursor() as cur:
                # The ALTER needs the table's metadata lock: never wait behind another
                # session's open transaction for long (MySQL's default is a year).
                cur.execute("set session lock_wait_timeout = 3")
                now = _counters(cur, database, frozenset(moved))
                for table, value in sorted(moved.items()):
                    if now.get(table) == used[table]:
                        cur.execute(
                            f"alter table {_bq(table)} auto_increment = {int(value)}, "
                            "algorithm = inplace, lock = none"
                        )
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001 - runs in a finally block; must not mask the dry run
        _log.warning("AUTO_INCREMENT counter of %r not set back after a dry run: %r",
                     sorted(moved), str(exc))  # fmt: skip


def _timeout_message(timeout_s: float, kill_failed: list[str]) -> str:
    message = f"time limit of {timeout_s:g}s exceeded"
    if kill_failed:
        message += f"; the query could not be stopped in time ({kill_failed[0][:120]})"
    return message


def _cascade_children(schema: _Schema, tables: frozenset[str]) -> frozenset[str]:
    reached: set[str] = set()
    frontier = set(tables)
    while frontier:
        nxt = {
            c for c, p, rule in schema.fks
            if p in frontier and rule in ("CASCADE", "SET NULL") and c not in reached | tables
        }  # fmt: skip
        reached |= nxt
        frontier = nxt
    return frozenset(reached)


def _snapshot(
    con: pymysql.connections.Connection, tables: frozenset[str]
) -> dict[str, Counter[tuple[str, ...]]]:
    out: dict[str, Counter[tuple[str, ...]]] = {}
    with con.cursor() as cur:
        for table in sorted(tables):
            cur.execute(f"select * from {_bq(table)}")  # noqa: S608 - names from information_schema
            out[table] = Counter(tuple(repr(v) for v in row) for row in cur.fetchall())
    return out


def _diff(
    before: dict[str, Counter[tuple[str, ...]]],
    after: dict[str, Counter[tuple[str, ...]]],
    keys: dict[str, tuple[int, ...]],
) -> tuple[MySQLChange, ...]:
    changes: list[MySQLChange] = []
    for table in sorted(before):
        removed = list((before[table] - after[table]).elements())
        added = list((after[table] - before[table]).elements())
        positions = keys.get(table, ())
        by_key = {tuple(r[i] for i in positions): r for r in added} if positions else {}
        for row in removed:
            key = tuple(row[i] for i in positions)
            if positions and key in by_key:
                changes.append(MySQLChange(table, "U", row, by_key.pop(key)))
            else:
                changes.append(MySQLChange(table, "D", row, None))
        remaining = list(by_key.values()) if positions else added
        changes.extend(MySQLChange(table, "I", None, row) for row in remaining)
    return tuple(changes)


def dry_run_mysql(
    env: dict[str, str],
    database: str,
    sql: str,
    *,
    approved_triggers: frozenset[str] = frozenset(),
    budget: DeleteBudget | None = None,
    timeout_s: float = 5.0,
) -> MySQLDryRun:
    schema, decision = _check(env, database, sql)
    if decision.kind == "read":
        raise MySQLRefused("this is a read; it runs on the read path, not as a write")
    if decision.kind == "schema" or decision.schema_action == "truncate":
        raise MySQLRefused(
            "schema changes commit implicitly in MySQL; preview them on a scratch copy"
        )
    static = assign_tier(decision)
    cascade = _cascade_children(schema, decision.tables_written)
    reach = decision.tables_written | cascade
    approved = frozenset(t.lower() for t in approved_triggers)
    # Follow triggers transitively: a trigger's target may have triggers of its own.
    writable = set(reach)
    frontier = set(reach)
    while frontier:
        found: set[str] = set()
        for name, (table, action) in sorted(schema.triggers.items()):
            if table in frontier:
                if name not in approved:
                    raise MySQLRefused(
                        f"the statement can fire trigger {name}, which runs with its owner's "
                        "rights; approve it to continue"
                    )
                if _UNFOLLOWABLE.search(action):
                    raise MySQLRefused(
                        f"trigger {name} cannot be followed (it calls a procedure, runs dynamic "
                        "SQL or names another database); a dry run is not possible"
                    )
                found.update(w.lower() for w in _WORD.findall(action))
        frontier = (found & schema.gate.tables) - writable
        writable |= frontier
    writable_set = frozenset(writable)
    if writable_set & schema.non_transactional:
        bad = ", ".join(sorted(writable_set & schema.non_transactional))
        raise MySQLRefused(f"{bad} cannot be rolled back (not InnoDB); a dry run is not possible")
    columns: dict[str, tuple[int, ...]] = {}
    start: dict[str, int] = {}
    used: dict[str, int] = {}
    # read_timeout is a second bound if the KILL QUERY in _run_with_deadline cannot be sent.
    con = connect(_TIER_ACCOUNT[static], env, database, read_timeout=int(timeout_s) + 30)
    try:
        with con.cursor() as cur:
            for table in writable_set:
                cur.execute(f"select * from {_bq(table)} limit 0")  # noqa: S608
                names = [str(d[0]).lower() for d in cur.description or ()]
                columns[table] = tuple(names.index(k) for k in schema.gate.keys.get(table, ()))
        con.begin()
        with con.cursor() as cur:
            start = _counters(cur, database, writable_set)
        before = _snapshot(con, writable_set)
        try:
            _run_with_deadline(env, con, decision.sql, timeout_s)
        finally:
            with contextlib.suppress(pymysql.err.MySQLError), con.cursor() as cur:
                used = _counters(cur, database, writable_set)
        after = _snapshot(con, writable_set)
    finally:
        # Closing discards the transaction on the server even if this rollback fails.
        with contextlib.suppress(pymysql.err.MySQLError):
            con.rollback()
        con.close()
        _reset_counters(env, database, start, used)
    changes = _diff(before, after, columns)
    changed = Counter(c.table for c in changes if c.op in ("U", "D"))
    rows = {t: sum(counter.values()) for t, counter in before.items()}
    inserted = sum(1 for c in changes if c.op == "I" and c.table in decision.tables_written)
    tier = escalate_tables(static, changed=changed, table_rows=rows, inserted=inserted)
    deleted = sum(1 for c in changes if c.op == "D")
    if budget is not None and deleted:
        tier = max(tier, budget.tier_for_delete(tier, rows=deleted))
    return MySQLDryRun(
        decision=decision,
        tier=tier,
        changes=changes,
        cascade_tables=cascade,
        writable=writable_set,
    )
