"""Dry run of a write on SQLite (PLAN.md §4.5 "Writes: dry run, then re-apply").

``dry_run`` shows exactly what a write would do, then undoes it:

1. The schema is read from the database and the gate checks the statement; a read is sent
   back to the read path.
2. What the statement can reach is worked out from the database itself: the tables it
   writes; tables a foreign-key cascade (CASCADE, SET NULL, SET DEFAULT) would change, found
   by walking the keys; and the tables that approved triggers write. Tables linked by any
   foreign key are readable, because SQLite reads them to enforce the keys.
3. Temporary logging triggers on every writable table record each inserted, updated and
   deleted row as SQL literals (``quote()``), so cascades and trigger writes are captured
   too (mechanism measured in slice 0.2). A no-op update is not recorded.
4. BEGIN; the per-tier authorizer is installed; the statement runs under a time limit; the
   log, a structural schema snapshot and per-table row counts are read; the authorizer is
   removed; ROLLBACK, always. A trigger the user has not approved stops the statement and
   is named in the refusal.
5. Row counts are cross-checked against the log: a table whose count moved by more or less
   than its logged inserts and deletes means a change was not recorded (INSERT OR REPLACE
   is one known cause, slice 0.2), and the statement is refused.
6. The tier is escalated if the statement changes more than 20 rows in all tables together
   (cascades included) or more than half of any table, and deletes are counted against the
   session's hourly delete budget.

The original file is never written: everything happens in a rolled-back transaction and the
logging objects live in the connection's temp schema.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from nl2sql import gate
from nl2sql.executor.db_state import SchemaEntry, snapshot_connection
from nl2sql.executor.sqlite_auth import (
    ENGINE_LIMITS,
    foreign_key_neighbours,
    policy_for,
    refusal_reason,
)
from nl2sql.executor.sqlite_read import schema_of
from nl2sql.executor.tiers import DeleteBudget, Tier, assign_tier, escalate_tables

LOG_TABLE = "_chg"
_CASCADING = {"CASCADE", "SET NULL", "SET DEFAULT"}
_TRIGGER_WRITE = re.compile(
    r"\b(?:insert\s+(?:or\s+\w+\s+)?into|update(?:\s+or\s+\w+)?|delete\s+from)\s+[\"`\[]?(\w+)",
    re.IGNORECASE,
)


class WriteRefused(Exception):
    """The write was refused or failed in the dry run; nothing changed. The message says why."""


@dataclass(frozen=True)
class RowChange:
    table: str
    op: str  # "I", "U" or "D"
    columns: tuple[str, ...]
    old: tuple[str, ...] | None  # SQL literals for display, e.g. "'York'", "NULL", "12.5"
    new: tuple[str, ...] | None
    # Exact values as "type:HEX" (quote() stops at an embedded NUL; slice 2.4 review), used
    # to compare and re-apply.
    old_exact: tuple[str, ...] | None = None
    new_exact: tuple[str, ...] | None = None


@dataclass(frozen=True)
class DryRunResult:
    decision: gate.GateDecision
    static_tier: Tier
    tier: Tier  # after escalation
    changes: tuple[RowChange, ...]
    schema_changes: tuple[str, ...]
    rows_lost: dict[str, int] = field(default_factory=dict)  # tables dropped -> rows
    rows_created: dict[str, int] = field(default_factory=dict)  # tables created -> rows
    cascade_tables: frozenset[str] = frozenset()
    triggers: frozenset[str] = frozenset()  # approved triggers on the touched tables
    writable: frozenset[str] = frozenset()


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _open(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise WriteRefused("database not found")
    con = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    for limit, value in ENGINE_LIMITS.items():
        con.setlimit(limit, value)
    con.execute("pragma trusted_schema=off")
    con.execute("pragma foreign_keys=on")
    return con


def _columns(con: sqlite3.Connection, table: str) -> tuple[str, ...]:
    return tuple(str(r[1]) for r in con.execute(f"pragma main.table_info({_q(table)})"))


def _table_names(con: sqlite3.Connection) -> list[str]:
    rows = con.execute("select name from main.sqlite_master where type = 'table'").fetchall()
    return [str(r[0]) for r in rows]


def _cascade_children(con: sqlite3.Connection, tables: frozenset[str]) -> frozenset[str]:
    """Tables a foreign-key action would change when ``tables`` change, transitively."""
    edges: list[tuple[str, str]] = []  # (parent, child)
    for child in _table_names(con):
        for row in con.execute(f"pragma main.foreign_key_list({_q(child)})"):
            if str(row[5]).upper() in _CASCADING or str(row[6]).upper() in _CASCADING:
                edges.append((str(row[2]).lower(), child.lower()))
    reached: set[str] = set()
    frontier = set(tables)
    while frontier:
        nxt = {c for p, c in edges if p in frontier and c not in reached and c not in tables}
        reached |= nxt
        frontier = nxt
    return frozenset(reached)


def _trigger_targets(con: sqlite3.Connection, approved: frozenset[str]) -> frozenset[str]:
    """Tables the approved triggers write, read from their own SQL."""
    targets: set[str] = set()
    for name, sql in con.execute("select name, sql from main.sqlite_master where type='trigger'"):
        if str(name).lower() in approved:
            body = re.split(r"\bbegin\b", str(sql), maxsplit=1, flags=re.IGNORECASE)[-1]
            targets.update(m.group(1).lower() for m in _TRIGGER_WRITE.finditer(body))
    return frozenset(targets)


def _install_loggers(con: sqlite3.Connection, tables: frozenset[str]) -> frozenset[str]:
    """Temporary AFTER triggers logging every row change on ``tables``; returns their names."""
    con.execute(
        f"create temp table if not exists {LOG_TABLE} "
        "(seq integer primary key, tbl text, op text, old text, new text, old_x text, new_x text)"
    )
    names: set[str] = set()
    for index, table in enumerate(sorted(tables)):
        cols = _columns(con, table)
        old = "json_array(" + ", ".join(f"quote(OLD.{_q(c)})" for c in cols) + ")"
        new = "json_array(" + ", ".join(f"quote(NEW.{_q(c)})" for c in cols) + ")"
        old_x = (
            "json_array("
            + ", ".join(f"typeof(OLD.{_q(c)}) || ':' || hex(OLD.{_q(c)})" for c in cols)
            + ")"
        )
        new_x = (
            "json_array("
            + ", ".join(f"typeof(NEW.{_q(c)}) || ':' || hex(NEW.{_q(c)})" for c in cols)
            + ")"
        )
        lit = table.replace("'", "''")
        log = f"insert into {LOG_TABLE} (tbl, op, old, new, old_x, new_x) values ('{lit}'"  # noqa: S608
        bodies = {
            "u": f"after update on main.{_q(table)} when {old_x} is not {new_x} "
            f"begin {log}, 'U', {old}, {new}, {old_x}, {new_x}); end",
            "d": f"after delete on main.{_q(table)} "
            f"begin {log}, 'D', {old}, null, {old_x}, null); end",
            "i": f"after insert on main.{_q(table)} "
            f"begin {log}, 'I', null, {new}, null, {new_x}); end",
        }
        for op, body in bodies.items():
            name = f"_nl2sql_log_{op}_{index}"
            con.execute(f"create temp trigger {name} {body}")
            names.add(name)
    return frozenset(names)


def _counts(con: sqlite3.Connection, tables: frozenset[str]) -> dict[str, int]:
    existing = {t.lower() for t in _table_names(con)}
    return {
        t: int(con.execute(f"select count(*) from main.{_q(t)}").fetchone()[0])  # noqa: S608
        for t in tables
        if t in existing
    }


def _schema_changes(
    before: tuple[SchemaEntry, ...], after: tuple[SchemaEntry, ...]
) -> tuple[str, ...]:
    def tables(entries: tuple[SchemaEntry, ...]) -> dict[str, SchemaEntry]:
        return {str(e[1]): e for e in entries if e[0] == "table"}

    def indexes(entries: tuple[SchemaEntry, ...]) -> Counter[SchemaEntry]:
        return Counter(e for e in entries if e[0] == "index")

    def others(entries: tuple[SchemaEntry, ...]) -> dict[tuple[str, str], SchemaEntry]:
        return {(str(e[0]), str(e[1])): e for e in entries if e[0] in ("view", "trigger")}

    out: list[str] = []
    tb, ta = tables(before), tables(after)
    out += [f"table {n} dropped" for n in sorted(tb.keys() - ta.keys())]
    out += [f"table {n} created" for n in sorted(ta.keys() - tb.keys())]
    out += [f"table {n} changed" for n in sorted(tb.keys() & ta.keys()) if tb[n] != ta[n]]
    ib, ia = indexes(before), indexes(after)
    out += [f"index on {e[1]} dropped" for e in sorted((ib - ia).elements(), key=repr)]
    out += [f"index on {e[1]} created" for e in sorted((ia - ib).elements(), key=repr)]
    ob, oa = others(before), others(after)
    out += [f"{k[0]} {k[1]} dropped" for k in sorted(ob.keys() - oa.keys())]
    out += [f"{k[0]} {k[1]} changed" for k in sorted(ob.keys() & oa.keys()) if ob[k] != oa[k]]
    return tuple(out)


def _run_timed(con: sqlite3.Connection, sql: str, timeout_s: float) -> bool:
    """Run ``sql``; True if the time limit stopped it, otherwise an engine error propagates."""
    deadline = time.monotonic() + timeout_s
    stopped = threading.Event()
    finished = False
    lock = threading.Lock()

    def wall_clock() -> None:
        with lock:
            if not finished:
                stopped.set()
                con.interrupt()

    def progress() -> int:
        if time.monotonic() > deadline:
            stopped.set()
            return 1
        return 0

    con.set_progress_handler(progress, 1000)
    timer = threading.Timer(timeout_s + 0.5, wall_clock)
    timer.daemon = True
    timer.start()
    try:
        con.execute(sql).fetchall()
    except sqlite3.Error:
        if stopped.is_set():
            return True
        raise
    finally:
        with lock:
            finished = True
        timer.cancel()
        timer.join()
        con.set_progress_handler(None, 0)
    return False


def _parse_log(con: sqlite3.Connection) -> tuple[RowChange, ...]:
    changes: list[RowChange] = []
    columns: dict[str, tuple[str, ...]] = {}
    log = f"select tbl, op, old, new, old_x, new_x from temp.{LOG_TABLE} order by seq"  # noqa: S608
    rows = con.execute(log).fetchall()
    for tbl, op, old, new, old_x, new_x in rows:
        table = str(tbl)
        if table not in columns:
            columns[table] = _columns(con, table)
        changes.append(
            RowChange(
                table=table,
                op=str(op),
                columns=columns[table],
                old=tuple(json.loads(old)) if old is not None else None,
                new=tuple(json.loads(new)) if new is not None else None,
                old_exact=tuple(json.loads(old_x)) if old_x is not None else None,
                new_exact=tuple(json.loads(new_x)) if new_x is not None else None,
            )
        )
    return tuple(changes)


def dry_run(
    db_path: Path,
    sql: str,
    *,
    approved_triggers: frozenset[str] = frozenset(),
    budget: DeleteBudget | None = None,
    timeout_s: float = 5.0,
) -> DryRunResult:
    """Run ``sql`` in a transaction that is always rolled back and report its effect."""
    approved = frozenset(t.lower() for t in approved_triggers)
    con = _open(db_path)
    try:
        schema, triggers = schema_of(con)
        try:
            decision = gate.check(sql, schema, dialect="sqlite")
        except gate.GateRejected as exc:
            raise WriteRefused(exc.reason) from exc
        if decision.kind == "read":
            raise WriteRefused("this is a read; it runs on the read path, not as a write")
        static = assign_tier(decision)
        cascade = _cascade_children(con, decision.tables_written)
        trigger_tables = _trigger_targets(con, approved) & schema.tables
        writable = decision.tables_written | cascade | trigger_tables
        readable = foreign_key_neighbours(con, writable) | writable
        loggers = _install_loggers(con, writable & schema.tables)
        before_schema = snapshot_connection(con).schema
        counts_before = _counts(con, schema.tables)
        policy = policy_for(
            decision,
            static,
            approved_triggers=approved,
            extra_writable=writable,
            extra_readable=readable,
            logger_triggers=loggers,
            known_triggers=triggers,
        )
        authorizer = policy.authorizer()
        con.execute("begin")
        try:
            con.set_authorizer(authorizer)
            try:
                if _run_timed(con, decision.sql, timeout_s):
                    raise WriteRefused(f"time limit of {timeout_s:g}s exceeded")
            except sqlite3.Error as exc:
                reason = refusal_reason(authorizer.denied, exc)
                if "_nl2sql_log" in reason:  # never show the executor's internal trigger names
                    reason = "the change log could not record this statement"
                raise WriteRefused(reason) from exc
            finally:
                con.set_authorizer(None)
            changes = _parse_log(con)
            after_schema = snapshot_connection(con).schema
            counts_after = _counts(con, schema.tables | decision.tables_written)
        finally:
            if con.in_transaction:  # an interrupt has already rolled back on its own
                con.execute("rollback")
    finally:
        con.close()

    _cross_check(changes, counts_before, counts_after)
    action = decision.schema_action
    rows_lost = (
        {t: n for t, n in counts_before.items() if t not in counts_after}
        if action == "drop_table"
        else {}
    )
    rows_created = (
        {t: n for t, n in counts_after.items() if t not in counts_before}
        if action == "create_table"
        else {}
    )
    schema_changes = _schema_changes(before_schema, after_schema)
    if action == "alter_table":
        schema_changes = _as_rename(schema_changes)
    return DryRunResult(
        decision=decision,
        static_tier=static,
        tier=_escalated(static, decision, changes, counts_before, budget),
        changes=changes,
        schema_changes=schema_changes,
        rows_lost=rows_lost,
        rows_created=rows_created,
        cascade_tables=cascade,
        triggers=frozenset(t for t in triggers if t in approved),
        writable=writable,
    )


def _as_rename(changes: tuple[str, ...]) -> tuple[str, ...]:
    dropped = [c for c in changes if c.startswith("table ") and c.endswith(" dropped")]
    created = [c for c in changes if c.startswith("table ") and c.endswith(" created")]
    if len(dropped) == 1 and len(created) == 1:
        old, new = dropped[0].split()[1], created[0].split()[1]
        rest = tuple(c for c in changes if c not in (dropped[0], created[0]))
        return (f"table {old} renamed to {new}", *rest)
    return changes


def _cross_check(
    changes: tuple[RowChange, ...], before: dict[str, int], after: dict[str, int]
) -> None:
    delta: Counter[str] = Counter()
    for change in changes:
        delta[change.table.lower()] += {"I": 1, "D": -1}.get(change.op, 0)
    for table, count in before.items():
        if table not in after:
            continue  # dropped or renamed: reported as a schema change
        if after[table] - count != delta[table]:
            raise WriteRefused(
                f"changes to {table} were not fully recorded (row count moved by "
                f"{after[table] - count}, the log shows {delta[table]}); refusing to continue"
            )


def _escalated(
    static: Tier,
    decision: gate.GateDecision,
    changes: tuple[RowChange, ...],
    counts_before: dict[str, int],
    budget: DeleteBudget | None,
) -> Tier:
    changed = Counter(c.table.lower() for c in changes if c.op in ("U", "D"))
    targets = {t.lower() for t in decision.tables_written}
    inserted = sum(1 for c in changes if c.op == "I" and c.table.lower() in targets)
    tier = escalate_tables(static, changed=changed, table_rows=counts_before, inserted=inserted)
    deleted = sum(1 for c in changes if c.op == "D")
    if budget is not None and deleted:
        tier = max(tier, budget.tier_for_delete(tier, rows=deleted))
    return tier
