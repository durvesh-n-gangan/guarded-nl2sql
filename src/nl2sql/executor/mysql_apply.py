"""MySQL schema-change preview, confirm and apply, backup (PLAN.md §4.5b).

- ``preview_schema_mysql``: DDL commits implicitly in MySQL (slice 0.4), so a schema change is
  previewed on a scratch copy: a fresh ``nl2sql_scratch_<random>`` database gets a copy of
  every table (made by the admin account; triggers are not copied, so none can fire), the
  statement runs there as the destructive tier's account, the structures are compared, and
  the scratch database is always dropped.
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
import os
import secrets
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    _snapshot,
    dry_run_mysql,
)
from nl2sql.executor.tiers import DeleteBudget, Tier
from nl2sql.mysql_setup import DEFAULT_SOCKET, connect

MYSQLDUMP = "/usr/local/mysql/bin/mysqldump"


class MySQLDataMoved(MySQLRefused):
    """The data or schema changed since the preview; nothing was changed."""


@dataclass(frozen=True)
class MySQLSchemaPreview:
    sql: str
    target: str
    tier: Tier
    schema_changes: tuple[str, ...]
    rows_lost: dict[str, int]


@dataclass(frozen=True)
class MySQLApplied:
    tier: Tier
    backup: Path | None


def _structure(cur: Any, database: str) -> dict[str, tuple[object, ...]]:
    cur.execute(
        "select lower(table_name), lower(column_name), column_type, is_nullable, column_default, "
        "ordinal_position from information_schema.columns where table_schema = %s",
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


def preview_schema_mysql(env: dict[str, str], database: str, sql: str) -> MySQLSchemaPreview:
    schema, decision = _check(env, database, sql)
    if decision.kind != "schema" and decision.schema_action != "truncate":
        raise MySQLRefused("this is a row change; preview it with the row dry run")
    scratch = f"nl2sql_scratch_{secrets.token_hex(6)}"
    counts: dict[str, int] = {}
    admin = connect("admin", env)
    try:
        with admin.cursor() as cur:
            cur.execute(f"create database {_bq(scratch)}")
            cur.execute("set session foreign_key_checks = 0")
            for table in sorted(schema.gate.tables):
                cur.execute(
                    f"create table {_bq(scratch)}.{_bq(table)} like {_bq(database)}.{_bq(table)}"
                )
                src, dst = f"{_bq(database)}.{_bq(table)}", f"{_bq(scratch)}.{_bq(table)}"
                cur.execute(f"insert into {dst} select * from {src}")  # noqa: S608
                counts[table] = int(cur.rowcount)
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
        with contextlib.suppress(Exception), admin.cursor() as cur:
            cur.execute(f"drop database if exists {_bq(scratch)}")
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
    )


def backup_mysql(env: dict[str, str], database: str, folder: Path) -> Path:
    """``mysqldump`` into a private file; the password never appears on a command line."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = folder / f"{database}-{stamp}.sql"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    opt_fd, opt_name = tempfile.mkstemp(suffix=".cnf")
    try:
        with os.fdopen(opt_fd, "w") as opts:
            opts.write(
                "[client]\nuser=nl2sql_admin\n"
                f"password={env['NL2SQL_MYSQL_ADMIN_PASSWORD']}\n"
                f"socket={env.get('NL2SQL_MYSQL_SOCKET', DEFAULT_SOCKET)}\n"
            )
        with os.fdopen(fd, "w") as out:
            subprocess.run(  # noqa: S603 - fixed program and arguments
                [MYSQLDUMP, f"--defaults-extra-file={opt_name}", "--single-transaction",
                 "--set-gtid-purged=OFF", "--skip-lock-tables", "--triggers",
                 "--no-tablespaces", "--", database],
                stdout=out, stderr=subprocess.PIPE, check=True, timeout=120,
            )  # fmt: skip
    except subprocess.CalledProcessError as exc:
        target.unlink(missing_ok=True)
        raise MySQLRefused(f"backup failed: {exc.stderr.decode()[:200]}") from exc
    finally:
        os.unlink(opt_name)
    return target


def _signature(changes: tuple[MySQLChange, ...]) -> Counter[tuple[object, ...]]:
    return Counter((c.table, c.op, c.old, c.new) for c in changes)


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
        schema_backup = backup_mysql(env, database, backup_dir)
        con = connect("ddl", env, database)
        try:
            _run_with_deadline(env, con, fresh_schema.sql, 30.0)
        except MySQLRefused as exc:
            raise MySQLRefused(f"{exc} (a backup was taken first: {schema_backup})") from exc
        finally:
            con.close()
        return MySQLApplied(tier=Tier.DESTRUCTIVE, backup=schema_backup)

    fresh = dry_run_mysql(
        env, database, preview.decision.sql, approved_triggers=approved_triggers, budget=budget
    )
    if (
        _signature(fresh.changes) != _signature(preview.changes)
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
    con = connect(_TIER_ACCOUNT[tier], env, database)
    try:
        con.begin()
        before = _snapshot(con, fresh.writable)
        _run_with_deadline(env, con, fresh.decision.sql, 5.0)
        if _signature(_diff(before, _snapshot(con, fresh.writable), positions)) != _signature(
            preview.changes
        ):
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
    return MySQLApplied(tier=tier, backup=backup)
