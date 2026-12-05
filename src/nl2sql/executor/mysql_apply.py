"""MySQL schema-change preview, confirm and apply, backup (PLAN.md §4.5b).

- ``preview_schema_mysql``: DDL commits implicitly in MySQL (slice 0.4), so a schema change is
  previewed on a scratch copy: a fresh ``nl2sql_scratch_<random>`` database gets a copy of
  every table and the foreign keys between them (made by the admin account; triggers are not
  copied, so none can fire; generated columns are recomputed, not copied; the copy has a time
  budget), the statement runs there as the destructive tier's account, the
  structures are compared, and the scratch database is always dropped (a failed drop is
  logged with the database's name). Its name carries its creation time, and
  ``sweep_scratch`` (run when the MySQL backend starts) drops copies a hard kill left.
- ``undo_mysql`` (PLAN.md §4.5b "Undo as in §4.5"): a row change is undone by inverse
  statements built from the exact values read inside the apply transaction (never from
  model SQL), run as the ``ddl`` account with the touched rows locked; it commits only if the
  touched tables come back exactly as before and no other table changed (a trigger fired by
  an inverse, a value that does not round-trip). A schema change is undone by restoring the
  ``mysqldump`` backup as admin, only if the dump's SHA-256 is unchanged and the database
  still matches the fingerprint taken right after the apply; tables created by the change
  are removed first. A restore is DDL and cannot be rolled back, so a failure part-way says so.
- ``apply_mysql`` re-derives the preview (row dry run or scratch preview), refuses if it
  differs, and takes the higher tier. Tier 3 needs the target table's name typed and takes a
  ``mysqldump`` backup first (file 0600; credentials in a temporary 0600 option file that is
  always removed, never on the command line). Row changes run as the tier's account in a
  transaction and commit only if the snapshot diff equals the preview; schema changes run as
  the destructive account and commit by themselves.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import logging
import os
import re
import secrets
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymysql  # type: ignore[import-untyped]
import sqlglot
from sqlglot import exp

from nl2sql.executor.mysql_exec import (
    _TIER_ACCOUNT,
    MySQLChange,
    MySQLDryRun,
    MySQLRefused,
    _bq,
    _check,
    _diff,
    _run_with_deadline,
    _schema,
    dry_run_mysql,
)
from nl2sql.executor.tiers import DeleteBudget, Tier
from nl2sql.gate import GateDecision
from nl2sql.mysql_setup import DEFAULT_SOCKET, connect

_log = logging.getLogger(__name__)
# PyMySQL ships no type information, so its connection and cursor cannot be typed; these
# aliases name the role of each argument (phase 2 orch-review replay), mypy sees Any.
type Connection = Any
type Cursor = Any
MYSQLDUMP = "/usr/local/mysql/bin/mysqldump"
MYSQL_CLIENT = "/usr/local/mysql/bin/mysql"
Raw = tuple[object, ...]
Reprs = dict[str, Counter[tuple[str, ...]]]


class MySQLDataMoved(MySQLRefused):
    """The data or schema changed since the preview; nothing was changed."""


@dataclass(frozen=True)
class MySQLSchemaPreview:
    sql: str
    target: str
    tier: Tier
    schema_changes: tuple[str, ...]
    rows_lost: dict[str, int]
    # The scratch copy's structure after the change: per table its columns (name, type,
    # nullable, default, position, in the primary key), and one entry per secondary index
    # ("index on <table>:<non_unique>:<columns>"). Lets two effects be compared (slice 4.6).
    structure: dict[str, tuple[object, ...]] = field(default_factory=dict)


class MySQLUndoRefused(Exception):
    """The change cannot be undone safely. The message says whether anything changed."""


@dataclass(frozen=True)
class MySQLRowStep:
    table: str
    op: str  # I, U or D, as applied
    old: Raw | None
    new: Raw | None


@dataclass(frozen=True)
class MySQLUndoRecord:
    database: str
    tables: frozenset[str]
    columns: dict[str, tuple[str, ...]]
    steps: tuple[MySQLRowStep, ...]
    rows_before: Reprs
    rows_after: Reprs
    backup: Path | None = None
    backup_sha256: str | None = None
    fingerprint_before: str | None = None  # set only for schema changes
    fingerprint_after: str | None = None
    tables_before: frozenset[str] = frozenset()


@dataclass(frozen=True)
class MySQLApplied:
    tier: Tier
    backup: Path | None
    undo: MySQLUndoRecord


def _structure(cur: Cursor, database: str) -> dict[str, tuple[object, ...]]:
    cur.execute(
        "select lower(table_name), lower(column_name), column_type, is_nullable, column_default, "
        "ordinal_position, column_key = 'PRI' "
        "from information_schema.columns where table_schema = %s",
        (database,),
    )
    tables: dict[str, list[tuple[object, ...]]] = {}
    for table, *rest in cur.fetchall():
        tables.setdefault(table, []).append(tuple(rest))
    out: dict[str, tuple[object, ...]] = {t: tuple(sorted(c, key=repr)) for t, c in tables.items()}
    cur.execute(
        "select lower(table_name), non_unique, "
        "group_concat(lower(column_name) order by seq_in_index) from information_schema.statistics "
        "where table_schema = %s and index_name <> 'PRIMARY' "
        "group by table_name, index_name, non_unique",
        (database,),
    )
    for table, non_unique, cols in cur.fetchall():
        out[f"index on {table}:{non_unique}:{cols}"] = ()
    return out


def _changes(
    before: dict[str, tuple[object, ...]], after: dict[str, tuple[object, ...]]
) -> tuple[str, ...]:
    tb = {k for k in before if not k.startswith("index on ")}
    ta = {k for k in after if not k.startswith("index on ")}
    out = [f"table {t} dropped" for t in sorted(tb - ta)]
    out += [f"table {t} created" for t in sorted(ta - tb)]
    out += [f"table {t} changed" for t in sorted(tb & ta) if before[t] != after[t]]
    ib = Counter(k.split(":")[0] for k in before if k.startswith("index on "))
    ia = Counter(k.split(":")[0] for k in after if k.startswith("index on "))
    out += [f"{k} dropped" for k in sorted((ib - ia).elements())]
    out += [f"{k} created" for k in sorted((ia - ib).elements())]
    return tuple(out)


_FK_RULES = frozenset({"CASCADE", "SET NULL", "SET DEFAULT", "RESTRICT", "NO ACTION"})


def _copy_foreign_keys(cur: Cursor, database: str, scratch: str, tables: frozenset[str]) -> None:
    """Add the foreign keys between the copied tables to the scratch copy: CREATE TABLE LIKE
    copies none, and without them a preview could accept a change the real database refuses
    (dropping a referenced table or column). Names and rules come from information_schema
    with fixed queries; a rule outside MySQL's five is refused rather than copied. The
    caller's session has foreign_key_checks off, so existing rows are not re-validated. A
    foreign key to a table outside the copy (another database) is not copied."""
    cur.execute(
        "select constraint_name, lower(table_name), lower(referenced_table_name), "
        "update_rule, delete_rule from information_schema.referential_constraints "
        "where constraint_schema = %s and unique_constraint_schema = %s",
        (database, database),
    )
    constraints = [tuple(str(v) for v in r) for r in cur.fetchall()]
    cur.execute(
        "select constraint_name, lower(table_name), column_name, referenced_column_name "
        "from information_schema.key_column_usage "
        "where table_schema = %s and referenced_table_name is not null "
        "order by constraint_name, ordinal_position",
        (database,),
    )
    columns: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for name, table, col, ref in cur.fetchall():
        columns.setdefault((str(name), str(table)), []).append((str(col), str(ref)))
    for name, table, parent, on_update, on_delete in sorted(constraints):
        if table not in tables or parent not in tables:
            continue
        if not {on_update, on_delete} <= _FK_RULES:  # pragma: no cover - MySQL has only these
            raise MySQLRefused(f"foreign key {name} has a rule this preview cannot copy")
        pairs = columns[(name, table)]
        cur.execute(
            f"alter table {_bq(scratch)}.{_bq(table)} add constraint {_bq(name)} foreign key "
            f"({', '.join(_bq(c) for c, _ in pairs)}) references {_bq(scratch)}.{_bq(parent)} "
            f"({', '.join(_bq(r) for _, r in pairs)}) on update {on_update} on delete {on_delete}"
        )


_SCRATCH = re.compile(r"nl2sql_scratch_(?:(\d{10})_)?[0-9a-f]{12}")


def scratch_name() -> str:
    """A fresh scratch database name carrying its creation time (unix seconds), so a sweep
    can tell a copy left by a killed preview from one a running preview still uses."""
    return f"nl2sql_scratch_{int(time.time())}_{secrets.token_hex(6)}"


def sweep_scratch(env: dict[str, str], *, older_than_s: float = 3600.0) -> list[str]:
    """Drop scratch databases a hard kill left behind (phase 2 review): every name of the
    scratch form older than ``older_than_s``, and every name of the form used before the
    time was recorded. Returns the names dropped; one that cannot be dropped is logged.
    Accepted: an old-format name has no age, so a preview still running in a process of an
    older build would lose its copy (and fail, changing nothing); project databases cannot
    take these names (mysql_setup._check_name)."""
    cutoff = time.time() - older_than_s
    admin = connect("admin", env)
    dropped: list[str] = []
    try:
        with admin.cursor() as cur:
            cur.execute(
                "select schema_name from information_schema.schemata "
                "where schema_name like 'nl2sql\\_scratch\\_%'"
            )
            names = sorted(str(r[0]) for r in cur.fetchall())
        for name in names:
            match = _SCRATCH.fullmatch(name)
            if match is None or (match.group(1) and int(match.group(1)) > cutoff):
                continue
            if _drop_scratch(admin, name):
                dropped.append(name)
    finally:
        admin.close()
    if dropped:
        _log.warning("dropped %d scratch database(s) left by an interrupted preview: %s",
                     len(dropped), ", ".join(dropped))  # fmt: skip
    return dropped


def _drop_scratch(admin: Connection, scratch: str) -> bool:
    """Drop the scratch database. A failure must not hide the preview's own result or error,
    so it is logged (with the name, to drop it by hand) instead of raised."""
    try:
        with admin.cursor() as cur:
            cur.execute(f"drop database if exists {_bq(scratch)}")
        return True
    except Exception as exc:  # noqa: BLE001 - cleanup in a finally block
        _log.warning("scratch database %s could not be dropped (%r); drop it by hand",
                     scratch, str(exc))  # fmt: skip
        return False


def _stored_columns(cur: Cursor, database: str, table: str) -> list[str]:
    """The columns a copy must fill, in table order: every column except generated ones
    (MySQL refuses values for those and computes them itself). A default expression such as
    CURRENT_TIMESTAMP is not a generated column and is copied."""
    cur.execute(
        "select column_name from information_schema.columns "
        "where table_schema = %s and lower(table_name) = %s "
        "and (generation_expression is null or generation_expression = '') "
        "order by ordinal_position",
        (database, table),
    )
    return [str(r[0]) for r in cur.fetchall()]


def preview_schema_mysql(
    env: dict[str, str], database: str, sql: str, *, copy_timeout_s: float = 30.0
) -> MySQLSchemaPreview:
    schema, decision = _check(env, database, sql)
    if decision.kind != "schema" and decision.schema_action != "truncate":
        raise MySQLRefused("this is a row change; preview it with the row dry run")
    scratch = scratch_name()
    counts: dict[str, int] = {}
    admin = connect("admin", env)
    try:
        with admin.cursor() as cur:
            cur.execute(f"create database {_bq(scratch)}")
            cur.execute("set session foreign_key_checks = 0")
            # The copy has one time budget: each INSERT ... SELECT that outlives what is left
            # is stopped (KILL QUERY from a second connection, as for writes), and CREATE
            # TABLE LIKE waits for a metadata lock at most lock_wait_timeout; either way the
            # preview is refused instead of hanging (slice 2.8 review).
            cur.execute(f"set session lock_wait_timeout = {max(1, int(copy_timeout_s))}")
            deadline = time.monotonic() + copy_timeout_s
            for table in sorted(schema.gate.tables):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise MySQLRefused(
                        f"copying the tables for the preview took longer than "
                        f"{copy_timeout_s:g}s; nothing was changed"
                    )
                cur.execute(
                    f"create table {_bq(scratch)}.{_bq(table)} like {_bq(database)}.{_bq(table)}"
                )
                cols = ", ".join(_bq(c) for c in _stored_columns(cur, database, table))
                src, dst = f"{_bq(database)}.{_bq(table)}", f"{_bq(scratch)}.{_bq(table)}"
                copy = f"insert into {dst} ({cols}) select {cols} from {src}"  # noqa: S608
                try:
                    _run_with_deadline(env, admin, copy, left)
                except MySQLRefused as exc:
                    raise MySQLRefused(
                        f"copying the tables for the preview failed ({str(exc)[:200]}); "
                        "nothing was changed"
                    ) from exc
                counts[table] = int(admin.affected_rows())
            _copy_foreign_keys(cur, database, scratch, schema.gate.tables)
            admin.commit()
            before = _structure(cur, scratch)
        admin.commit()  # end the read snapshot, so the structure after the DDL is seen
        ddl = connect("ddl", env, scratch)
        try:
            _run_with_deadline(env, ddl, decision.sql, 10.0)
        finally:
            ddl.close()
        with admin.cursor() as cur:
            after = _structure(cur, scratch)
        admin.commit()
    finally:
        _drop_scratch(admin, scratch)
        admin.close()
    changes = _changes(before, after)
    if decision.schema_action == "truncate":
        lost = {t: counts.get(t, 0) for t in decision.tables_written}
    else:
        lost = {t: n for t, n in counts.items() if f"table {t} dropped" in changes}
    return MySQLSchemaPreview(
        sql=decision.sql,
        target=sorted(decision.tables_written)[0],
        tier=Tier.DESTRUCTIVE,
        schema_changes=changes,
        rows_lost=lost,
        structure=after,
    )


def backup_mysql(env: dict[str, str], database: str, folder: Path) -> Path:
    """``mysqldump`` into a private file; the password never appears on a command line."""
    if not folder.exists():  # a folder the user already has keeps its own permissions
        folder.mkdir(parents=True, mode=0o700)
        os.chmod(folder, 0o700)  # mkdir's mode is reduced by the umask
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = folder / f"{database}-{stamp}.sql"
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise MySQLRefused(f"backup failed: {exc}; nothing was changed") from exc
    # The descriptor is wrapped first, so it is closed whatever fails next; any failure
    # removes the half-made file (phase 2 orch-review replay), as sqlite_apply._backup does.
    try:
        with os.fdopen(fd, "w") as out, _admin_options(env) as opt_name:
            subprocess.run(  # noqa: S603 - fixed program and arguments
                [MYSQLDUMP, f"--defaults-file={opt_name}", "--single-transaction",
                 "--set-gtid-purged=OFF", "--skip-lock-tables", "--triggers",
                 "--no-tablespaces", "--", database],
                stdout=out, stderr=subprocess.PIPE, check=True, timeout=120,
            )  # fmt: skip
    except BaseException as exc:
        with contextlib.suppress(OSError):  # never replace the real error
            target.unlink(missing_ok=True)
        if isinstance(exc, subprocess.CalledProcessError):
            raise MySQLRefused(f"backup failed: {exc.stderr.decode()[:200]}") from exc
        if isinstance(exc, subprocess.TimeoutExpired):
            raise MySQLRefused("backup did not finish within 120 s; nothing was changed") from exc
        if isinstance(exc, OSError):
            raise MySQLRefused(f"backup failed: {exc}; nothing was changed") from exc
        raise
    return target


@contextlib.contextmanager
def _admin_options(env: dict[str, str]) -> Iterator[str]:
    """A temporary 0600 option file for the admin account; always removed."""
    password = env["NL2SQL_MYSQL_ADMIN_PASSWORD"]
    if any(ch in password for ch in "\r\n\x00"):
        raise MySQLRefused("the admin password cannot contain line breaks or NUL")
    quoted = password.replace("\\", "\\\\").replace('"', '\\"')
    opt_fd, opt_name = tempfile.mkstemp(suffix=".cnf")
    try:
        with os.fdopen(opt_fd, "w") as opts:
            opts.write(
                f'[client]\nuser=nl2sql_admin\npassword="{quoted}"\n'
                f"socket={env.get('NL2SQL_MYSQL_SOCKET', DEFAULT_SOCKET)}\n"
            )
        yield opt_name
    finally:
        os.unlink(opt_name)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Everything else a schema change or a restore could alter (slice 2.8c review: primary keys,
# foreign keys, engines and options, views and routines were not covered).
_CATALOG_QUERIES = (
    "select trigger_name, event_object_table, action_statement, definer "
    "from information_schema.triggers where trigger_schema = %s",
    "select table_name, index_name, seq_in_index, column_name, non_unique "
    "from information_schema.statistics where table_schema = %s",
    "select constraint_name, table_name, referenced_table_name, update_rule, delete_rule "
    "from information_schema.referential_constraints where constraint_schema = %s",
    "select constraint_name, table_name, column_name, referenced_column_name, "
    "ordinal_position from information_schema.key_column_usage where table_schema = %s",
    "select table_name, table_type, engine, table_collation, create_options "
    "from information_schema.tables where table_schema = %s",
    "select table_name, view_definition from information_schema.views where table_schema = %s",
    "select routine_name, routine_type, routine_definition "
    "from information_schema.routines where routine_schema = %s",
)


def _fingerprint(env: dict[str, str], database: str) -> tuple[str, frozenset[str]]:
    """A hash of every table's structure and rows plus the triggers, read as admin with
    fixed queries; and the table names."""
    admin = connect("admin", env, database)
    try:
        with admin.cursor() as cur:
            structure = sorted(_structure(cur, database).items(), key=repr)
            cur.execute(
                "select lower(table_name) from information_schema.tables "
                "where table_schema = %s and table_type = 'BASE TABLE'",
                (database,),
            )
            tables = sorted(str(r[0]) for r in cur.fetchall())
            data = {}
            for table in tables:
                cur.execute(f"select * from {_bq(table)}")  # noqa: S608 - names from the server
                data[table] = sorted(repr(tuple(r)) for r in cur.fetchall())
            catalog = []
            for query in _CATALOG_QUERIES:
                cur.execute(query, (database,))
                catalog.append(sorted(repr(tuple(r)) for r in cur.fetchall()))
        admin.commit()
    finally:
        admin.close()
    blob = repr((structure, data, catalog)).encode()
    return hashlib.sha256(blob).hexdigest(), frozenset(tables)


def _raw_rows(
    con: Connection, tables: frozenset[str], *, lock: bool = False
) -> dict[str, tuple[tuple[str, ...], list[Raw]]]:
    out: dict[str, tuple[tuple[str, ...], list[Raw]]] = {}
    with con.cursor() as cur:
        for table in sorted(tables):
            suffix = " for update" if lock else ""
            cur.execute(f"select * from {_bq(table)}{suffix}")  # noqa: S608 - names from schema
            names = tuple(str(d[0]) for d in cur.description or ())
            out[table] = (names, [tuple(r) for r in cur.fetchall()])
    return out


def _reprs(raw: dict[str, tuple[tuple[str, ...], list[Raw]]]) -> Reprs:
    # Same form as mysql_exec._snapshot, so _diff and the preview signature apply unchanged.
    return {t: Counter(tuple(repr(v) for v in r) for r in rows) for t, (_, rows) in raw.items()}


def _signature(
    changes: tuple[MySQLChange, ...],
    exact_tables: frozenset[str],
    auto: dict[str, frozenset[int]],
) -> Counter[tuple[object, ...]]:
    """What must match between preview and apply. Rows of the statement's own tables and its
    cascades match exactly, except an AUTO_INCREMENT value of an inserted row (a rolled-back
    dry run still advances the counter, so the apply gets the next id). Tables written only
    by approved triggers match by table and operation, as on SQLite (their rows can carry
    NOW() values)."""

    def masked(change: MySQLChange) -> tuple[str, ...] | None:
        hidden = auto.get(change.table, frozenset())
        if change.op != "I" or change.new is None or not hidden:
            return change.new
        return tuple("<auto>" if i in hidden else v for i, v in enumerate(change.new))

    return Counter(
        (c.table, c.op, c.old, masked(c)) if c.table in exact_tables else (c.table, c.op)
        for c in changes
    )


def _insert_columns(sql: str) -> frozenset[str] | None:
    """The column list of a plain INSERT, or None (no list, or not an INSERT)."""
    tree = sqlglot.parse_one(sql, read="mysql")
    if not isinstance(tree, exp.Insert) or not isinstance(tree.this, exp.Schema):
        return None
    return frozenset(c.name.lower() for c in tree.this.expressions)


def _server_assigned(
    env: dict[str, str], database: str, decision: GateDecision
) -> dict[str, frozenset[int]]:
    """Positions of AUTO_INCREMENT columns the server fills in: only for an INSERT into its
    own table whose column list leaves the column out (slice 2.8c review: an id computed by
    the statement, or a key changed by an UPDATE, must match the preview exactly)."""
    if decision.kind != "insert":
        return {}
    named = _insert_columns(decision.sql)
    if named is None:
        return {}
    con = connect("read", env, database)
    try:
        with con.cursor() as cur:
            cur.execute(
                "select lower(table_name), lower(column_name), ordinal_position "
                "from information_schema.columns "
                "where table_schema = database() and extra like %s",
                ("%auto_increment%",),
            )
            found: dict[str, set[int]] = {}
            for table, column, position in cur.fetchall():
                if table in decision.tables_written and column not in named:
                    found.setdefault(str(table), set()).add(int(position) - 1)
        return {t: frozenset(p) for t, p in found.items()}
    finally:
        con.close()


def _positions(
    env: dict[str, str], database: str, tables: frozenset[str]
) -> dict[str, tuple[int, ...]]:
    keys = _schema(env, database).gate.keys
    con = connect("read", env, database)
    try:
        out: dict[str, tuple[int, ...]] = {}
        with con.cursor() as cur:
            for table in tables:
                cur.execute(f"select * from {_bq(table)} limit 0")  # noqa: S608
                names = [str(d[0]).lower() for d in cur.description or ()]
                out[table] = tuple(names.index(k) for k in keys.get(table, ()))
        return out
    finally:
        con.close()


def apply_mysql(
    env: dict[str, str],
    database: str,
    preview: MySQLDryRun | MySQLSchemaPreview,
    *,
    backup_dir: Path,
    typed_confirmation: str | None = None,
    approved_triggers: frozenset[str] = frozenset(),
    budget: DeleteBudget | None = None,
) -> MySQLApplied:
    if isinstance(preview, MySQLSchemaPreview):
        fresh_schema = preview_schema_mysql(env, database, preview.sql)
        if (
            fresh_schema.schema_changes != preview.schema_changes
            or fresh_schema.rows_lost != preview.rows_lost
        ):
            raise MySQLDataMoved("the schema changed since the preview; nothing was changed")
        if typed_confirmation != fresh_schema.target:
            name = fresh_schema.target
            raise MySQLRefused(
                f"this change is destructive: type the table name {name!r} to confirm"
            )
        fingerprint_before, tables_before = _fingerprint(env, database)
        schema_backup = backup_mysql(env, database, backup_dir)
        backup_hash = _sha256(schema_backup)
        con = connect("ddl", env, database)
        try:
            _run_with_deadline(env, con, fresh_schema.sql, 30.0)
        except MySQLRefused as exc:
            raise MySQLRefused(f"{exc} (a backup was taken first: {schema_backup})") from exc
        finally:
            con.close()
        fingerprint_after, _ = _fingerprint(env, database)
        record = MySQLUndoRecord(
            database=database,
            tables=frozenset(),
            columns={},
            steps=(),
            rows_before={},
            rows_after={},
            backup=schema_backup,
            backup_sha256=backup_hash,
            fingerprint_before=fingerprint_before,
            fingerprint_after=fingerprint_after,
            tables_before=tables_before,
        )
        return MySQLApplied(tier=Tier.DESTRUCTIVE, backup=schema_backup, undo=record)

    fresh = dry_run_mysql(
        env, database, preview.decision.sql, approved_triggers=approved_triggers, budget=budget
    )
    exact = fresh.decision.tables_written | fresh.cascade_tables
    auto = _server_assigned(env, database, fresh.decision)
    if (
        _signature(fresh.changes, exact, auto) != _signature(preview.changes, exact, auto)
        or fresh.writable != preview.writable
    ):
        raise MySQLDataMoved("the data changed since the preview; nothing was changed")
    tier = max(fresh.tier, preview.tier)
    backup: Path | None = None
    if tier is Tier.DESTRUCTIVE:
        target = sorted(fresh.decision.tables_written)[0]
        if typed_confirmation != target:
            raise MySQLRefused(
                f"this change is destructive: type the table name {target!r} to confirm"
            )
        backup = backup_mysql(env, database, backup_dir)
    positions = _positions(env, database, fresh.writable)
    con = connect(_TIER_ACCOUNT[tier], env, database, read_timeout=60)
    try:
        con.begin()
        raw_before = _raw_rows(con, fresh.writable)
        _run_with_deadline(env, con, fresh.decision.sql, 5.0)
        raw_after = _raw_rows(con, fresh.writable)
        before, after = _reprs(raw_before), _reprs(raw_after)
        applied = _diff(before, after, positions)
        if _signature(applied, exact, auto) != _signature(preview.changes, exact, auto):
            raise MySQLDataMoved("the data changed since the preview; nothing was changed")
        con.commit()
    finally:
        with contextlib.suppress(Exception):
            con.rollback()
        con.close()
    if budget is not None:
        deleted = sum(1 for c in fresh.changes if c.op == "D")
        if deleted:
            budget.record(deleted)
    by_repr: dict[tuple[str, tuple[str, ...]], Raw] = {}
    for raw in (raw_before, raw_after):
        for table, (_, table_rows) in raw.items():
            for row in table_rows:
                by_repr[(table, tuple(repr(v) for v in row))] = row
    steps = tuple(
        MySQLRowStep(
            table=c.table,
            op=c.op,
            old=by_repr[(c.table, c.old)] if c.old is not None else None,
            new=by_repr[(c.table, c.new)] if c.new is not None else None,
        )
        for c in applied
    )
    record = MySQLUndoRecord(
        database=database,
        tables=fresh.writable,
        columns={t: names for t, (names, _) in raw_before.items()},
        steps=steps,
        rows_before=before,
        rows_after=after,
        backup=backup,
    )
    return MySQLApplied(tier=tier, backup=backup, undo=record)


def undo_mysql(env: dict[str, str], record: MySQLUndoRecord) -> None:
    """Reverse the change ``record`` describes, or refuse (see the module docstring)."""
    if record.fingerprint_before is not None:
        _undo_schema(env, record)
    else:
        _undo_rows(env, record)


def _base_tables(con: Connection) -> frozenset[str]:
    with con.cursor() as cur:
        cur.execute(
            "select lower(table_name) from information_schema.tables "
            "where table_schema = database() and table_type = 'BASE TABLE'"
        )
        return frozenset(str(r[0]) for r in cur.fetchall())


def _inverse(cur: Cursor, step: MySQLRowStep, columns: tuple[str, ...]) -> None:
    table = _bq(step.table)
    match = " and ".join(f"{_bq(c)} <=> %s" for c in columns)
    if step.op == "I":
        sql, params = f"delete from {table} where {match} limit 1", step.new  # noqa: S608
    elif step.op == "D":
        names = ", ".join(_bq(c) for c in columns)
        marks = ", ".join(["%s"] * len(columns))
        sql, params = f"insert into {table} ({names}) values ({marks})", step.old  # noqa: S608
    else:
        assign = ", ".join(f"{_bq(c)} = %s" for c in columns)
        sql = f"update {table} set {assign} where {match} limit 1"  # noqa: S608
        params = (*(step.old or ()), *(step.new or ()))
    # Executor-built and parameterised; values from the apply. A row may already be back
    # (an ON UPDATE / ON DELETE cascade of an earlier inverse did it), so no match is not an
    # error here: the exact comparison at the end decides.
    cur.execute(sql, params)


_FK_ERRORS = frozenset({1451, 1452})  # row is referenced / referenced row missing


def _undo_rows(env: dict[str, str], record: MySQLUndoRecord) -> None:
    con = connect("ddl", env, record.database, read_timeout=60)
    try:
        con.begin()
        if _reprs(_raw_rows(con, record.tables, lock=True)) != record.rows_after:
            raise MySQLUndoRefused(
                "the rows this change touched have changed since; nothing was undone"
            )
        others = _base_tables(con) - record.tables
        others_before = _reprs(_raw_rows(con, others, lock=True))
        # Foreign keys stay checked (slice 2.8c review: with checks off an undo could leave
        # an orphan in a table it did not touch). An inverse that a foreign key blocks is
        # retried in the next round, so parents are restored before their children; a round
        # that makes no progress means rows added since depend on this change.
        pending = list(reversed(record.steps))
        with con.cursor() as cur:
            while pending:
                blocked = []
                for step in pending:
                    try:
                        _inverse(cur, step, record.columns[step.table])
                    except pymysql.err.IntegrityError as exc:
                        if not exc.args or exc.args[0] not in _FK_ERRORS:
                            raise
                        blocked.append(step)
                if len(blocked) == len(pending):
                    raise MySQLUndoRefused(
                        "an exact undo is not possible (rows added since depend on this "
                        "change through a foreign key); nothing was undone"
                    )
                pending = blocked
        if (
            _reprs(_raw_rows(con, record.tables)) != record.rows_before
            or _reprs(_raw_rows(con, others)) != others_before
        ):
            raise MySQLUndoRefused(
                "an exact undo is not possible (a trigger or a value would not be restored "
                "exactly); nothing was undone"
            )
        con.commit()
    except pymysql.err.MySQLError as exc:
        reason = str(exc.args[-1]) if exc.args else str(exc)
        raise MySQLUndoRefused(f"undo failed: {reason}; nothing was undone") from exc
    finally:
        with contextlib.suppress(pymysql.err.MySQLError):
            con.rollback()
        con.close()


def _undo_schema(env: dict[str, str], record: MySQLUndoRecord) -> None:
    backup = record.backup
    if backup is None or not backup.exists():
        raise MySQLUndoRefused("this schema change has no backup to restore")
    dump_bytes = backup.read_bytes()  # hash exactly the bytes that are restored
    if hashlib.sha256(dump_bytes).hexdigest() != record.backup_sha256:
        raise MySQLUndoRefused(
            f"the backup file has changed since it was taken; it will not be restored ({backup})"
        )
    now, tables_now = _fingerprint(env, record.database)
    if now != record.fingerprint_after:
        raise MySQLUndoRefused(
            "the database has changed since the change was applied; nothing was undone. "
            f"The backup is at {backup}"
        )
    try:
        with _admin_options(env) as opt_name:
            subprocess.run(  # noqa: S603 - fixed program; the dump's hash was checked above
                [MYSQL_CLIENT, f"--defaults-file={opt_name}", "--", record.database],
                input=dump_bytes, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                check=True, timeout=300,
            )  # fmt: skip
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        detail = exc.stderr.decode()[:200] if isinstance(exc.stderr, bytes) else "timed out"
        raise MySQLUndoRefused(
            f"the restore failed part-way ({detail}); the database may be partly restored. "
            f"Restore {backup} by hand"
        ) from exc
    # Only after a complete restore: remove the tables the change created.
    admin = connect("admin", env, record.database)
    try:
        with admin.cursor() as cur:
            cur.execute("set session foreign_key_checks = 0")
            for table in sorted(tables_now - record.tables_before):
                cur.execute(f"drop table if exists {_bq(table)}")
        admin.commit()
    finally:
        admin.close()
    restored, _ = _fingerprint(env, record.database)
    if restored != record.fingerprint_before:
        raise MySQLUndoRefused(
            "the backup was restored but the database differs from before the change; "
            f"check it against {backup}"
        )
