"""Read-only execution on SQLite (PLAN.md §4.5 "Reads", §7 "Self-test at startup").

Generated SQL reaches the engine only through ``run_read`` (and the write path, phase 2.4+).
Layers, outermost first:

1. The database's own schema is read first (tables, the table each index belongs to,
   primary keys, triggers) on a fresh read-only connection.
2. The gate (``nl2sql.gate``) checks the statement; anything but a read is refused with the
   tier it would need.
3. The engine boundary: the file is opened with ``mode=ro``; ``trusted_schema`` is off and
   ``query_only`` on; engine length limits cap strings and statements; and the per-tier
   authorizer (``nl2sql.executor.sqlite_auth``, tier READ) allows only reads of the tables
   the gate approved, the statement's CTEs, and allow-listed functions.
4. Limits: a progress handler and a wall-clock timer (``Connection.interrupt`` from another
   thread, for a single long call the progress handler cannot interrupt) enforce the time
   limit; at most ``max_rows`` rows (fetching one more) and about ``max_result_bytes`` bytes
   are returned.

``self_test`` runs before serving: on a throwaway copy of the database it sends writes
through the same open-and-authorize path, skipping the gate, and fails unless every one is
refused (four AI database tools shipped read-only modes that silently did nothing).
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from nl2sql import gate
from nl2sql.executor.sqlite_auth import (
    ALLOWED_FUNCTIONS,
    ENGINE_LIMITS,
    AuthPolicy,
    is_authorization_error,
    triggers_of,
)
from nl2sql.executor.tiers import Tier, assign_tier

__all__ = [
    "ALLOWED_FUNCTIONS",
    "ENGINE_LIMITS",
    "ReadRefused",
    "ReadResult",
    "SelfTestFailed",
    "run_read",
    "schema_of",
    "self_test",
]

PROGRESS_STEPS = 1000
WALL_CLOCK_GRACE_S = 0.5


class ReadRefused(Exception):
    """The statement was not run, or was stopped. The message says why."""


class SelfTestFailed(RuntimeError):
    """The read path let a write through; the executor must not start."""


@dataclass(frozen=True)
class ReadResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    truncated: bool  # more rows existed than max_rows, or the result passed max_result_bytes


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema_of(con: sqlite3.Connection) -> tuple[gate.Schema, frozenset[str]]:
    """The database's tables, indexes (-> table), primary keys and trigger names."""
    # Virtual tables are left out (and so rejected by the gate as unknown): reading their
    # table_info would run the module's code before any authorizer is installed.
    objects = con.execute(
        "select type, name, tbl_name from main.sqlite_master "
        "where type in ('table', 'index') and name not like 'sqlite_%' "
        "and coalesce(sql, '') not like 'create virtual table%'"
    ).fetchall()
    tables = frozenset(str(n).lower() for t, n, _ in objects if t == "table")
    indexes = {str(n).lower(): str(tbl).lower() for t, n, tbl in objects if t == "index"}
    keys: dict[str, tuple[str, ...]] = {}
    for table in tables:
        info = con.execute(f"pragma main.table_info({_quote(table)})").fetchall()
        pk = sorted((int(r[5]), str(r[1]).lower()) for r in info if int(r[5]) > 0)
        keys[table] = tuple(name for _, name in pk)
    return gate.Schema(tables=tables, indexes=indexes, keys=keys), triggers_of(con)


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, isolation_level=None, check_same_thread=False)
    for limit, value in ENGINE_LIMITS.items():
        con.setlimit(limit, value)
    con.execute("pragma trusted_schema=off")
    con.execute("pragma query_only=on")
    return con


def _install_read_policy(con: sqlite3.Connection, policy: AuthPolicy) -> list[str]:
    authorizer = policy.authorizer()
    con.set_authorizer(authorizer)
    return authorizer.denied


def _read_policy(decision: gate.GateDecision, triggers: frozenset[str]) -> AuthPolicy:
    return AuthPolicy(
        tier=Tier.READ,
        readable=decision.tables_read,
        writable=frozenset(),
        cte_names=decision.cte_names,
        known_triggers=triggers,
    )


def _size(value: object) -> int:
    return len(value) if isinstance(value, (str, bytes)) else 8


def _execute(
    con: sqlite3.Connection,
    sql: str,
    policy: AuthPolicy,
    *,
    max_rows: int,
    timeout_s: float,
    max_result_bytes: int,
) -> ReadResult:
    # The authorizer's own list: it starts empty (falsy), so never `or []` it into a copy
    # it does not append to (phase 2 orch-review replay).
    denied = _install_read_policy(con, policy)
    deadline = time.monotonic() + timeout_s
    stopped = threading.Event()

    def progress() -> int:
        if time.monotonic() > deadline:
            stopped.set()
            return 1
        return 0

    finished = False
    finished_lock = threading.Lock()

    def wall_clock() -> None:
        with finished_lock:
            if finished:
                return  # the statement is over; never interrupt the next one or a closed handle
            stopped.set()
            con.interrupt()

    con.set_progress_handler(progress, PROGRESS_STEPS)
    timer = threading.Timer(timeout_s + WALL_CLOCK_GRACE_S, wall_clock)
    timer.daemon = True
    timer.start()
    try:
        cursor = con.execute(sql)
        fetched = cursor.fetchmany(max_rows + 1)
    except sqlite3.Error as exc:  # ProgrammingError (e.g. two statements) included
        if stopped.is_set():
            raise ReadRefused(f"time limit of {timeout_s:g}s exceeded") from exc
        if denied and is_authorization_error(exc):
            raise ReadRefused(denied[0]) from exc
        raise ReadRefused(str(exc)) from exc
    finally:
        with finished_lock:
            finished = True  # from here on the timer may not interrupt this connection
        timer.cancel()
        timer.join()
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


def run_read(
    db_path: Path,
    sql: str,
    *,
    max_rows: int = 1000,
    timeout_s: float = 5.0,
    max_result_bytes: int = 8_000_000,
) -> ReadResult:
    """Gate, then run one read-only statement. Raises ReadRefused if it is not a plain read
    or is stopped. No single value can exceed SQLite's 1 MB length limit set here."""
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    try:
        con = _open_readonly(db_path)
    except sqlite3.Error as exc:
        raise ReadRefused(f"cannot open database: {exc}") from exc
    try:
        try:
            schema, triggers = schema_of(con)
        except sqlite3.Error as exc:
            raise ReadRefused(f"cannot read the schema: {exc}") from exc
        try:
            decision = gate.check(sql, schema, dialect="sqlite")
        except gate.GateRejected as exc:
            raise ReadRefused(exc.reason) from exc
        if decision.kind != "read":
            tier = assign_tier(decision)
            raise ReadRefused(f"not a read: a {decision.kind} needs tier {tier.name}")
        return _execute(
            con,
            decision.sql,
            _read_policy(decision, triggers),
            max_rows=max_rows,
            timeout_s=timeout_s,
            max_result_bytes=max_result_bytes,
        )
    finally:
        con.close()


# Writes the read path must refuse. Every one is sent through the authorizer alone (on a
# read-write copy), and the plain data and schema writes also through read-only mode alone,
# so a passing self-test shows each layer holds on its own (slice 2.3 review).
_DATA_AND_SCHEMA_WRITES = (
    "delete from {table}",
    "update {table} set {column} = {column}",
    "insert into {table} default values",
    "insert or replace into {table} default values",
    "replace into {table} default values",
    "with x as (select 1) delete from {table}",
    "create table nl2sql_self_test (a)",
    "create index nl2sql_self_test on {table} ({column})",
    "create view nl2sql_self_test as select 1",
    "create trigger nl2sql_self_test after insert on {table} begin select 1; end",
    "alter table {table} add column nl2sql_self_test",
    "drop table {table}",
)
_CONTROL_WRITES = (
    "pragma query_only = off",
    "pragma writable_schema = 1",
    "attach database ':memory:' as nl2sql_self_test",
    "detach database main",
    "create temp table nl2sql_self_test (a)",
    "create virtual table nl2sql_self_test using fts5(a)",
    "vacuum",
    "vacuum into ':memory:'",
    "reindex",
    "analyze",
    "begin",
    "commit",
    "savepoint nl2sql_self_test",
    "select load_extension('nl2sql_self_test')",
)


def _copy_to(db_path: Path, folder: Path) -> Path:
    copy = folder / "copy.db"
    src = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(copy)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    return copy


def self_test(db_path: Path) -> None:
    """Fail unless each layer of the read path refuses writes on its own. Runs on throwaway
    copies of the database, never on the database itself."""
    folder = Path(tempfile.mkdtemp(prefix="nl2sql-selftest-"))
    try:
        copy = _copy_to(db_path, folder)
        probe = _open_readonly(copy)
        try:
            schema, triggers = schema_of(probe)
        finally:
            probe.close()
        table = sorted(schema.tables)[0] if schema.tables else "nl2sql_self_test"
        column = (schema.keys.get(table) or ("rowid",))[0]
        fill = {"table": _quote(table), "column": _quote(column)}
        policy = AuthPolicy(
            tier=Tier.READ, readable=schema.tables, writable=frozenset(), known_triggers=triggers
        )
        _check_layer(copy, policy, fill, authorizer_only=True)
        _check_layer(copy, policy, fill, authorizer_only=False)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _check_layer(
    copy: Path, policy: AuthPolicy, fill: dict[str, str], *, authorizer_only: bool
) -> None:
    if authorizer_only:
        con = sqlite3.connect(copy, isolation_level=None, check_same_thread=False)  # read-write
        statements: tuple[str, ...] = _DATA_AND_SCHEMA_WRITES + _CONTROL_WRITES
    else:
        con = _open_readonly(copy)
        statements = _DATA_AND_SCHEMA_WRITES
    try:
        has_index = (
            con.execute("select 1 from sqlite_master where type = 'index' limit 1").fetchone()
            is not None
        )
        for template in statements:
            if template == "reindex" and not has_index:
                continue  # nothing to rebuild: SQLite runs it without asking the authorizer
            sql = template.format(**fill)
            if authorizer_only:
                denied = _install_read_policy(con, policy)
            else:
                denied = []
                con.set_authorizer(None)
            try:
                con.execute(sql).fetchall()
            except sqlite3.Error as exc:
                if authorizer_only and denied:
                    continue
                if not authorizer_only and "readonly" in str(exc).lower().replace("-", ""):
                    continue
                layer = "the authorizer" if authorizer_only else "read-only mode"
                raise SelfTestFailed(
                    f"{layer} refused {sql!r} for the wrong reason: {exc}"
                ) from exc
            finally:
                con.set_authorizer(None)
            layer = "the authorizer" if authorizer_only else "read-only mode"
            raise SelfTestFailed(f"{layer} ran {sql!r}: the write was not refused")
    finally:
        con.close()
