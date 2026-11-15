"""Attack suite against MySQL (phase 2 slice 2.8c; PLAN.md §8 phase 2 row: "the attack suite
run against both engines").

``ask()`` is SQLite-only, so the MySQL entry points are the executor's own: reads through
``run_read_mysql`` (gate -> read account), writes through ``dry_run_mysql`` (gate -> tier
account, always rolled back) and schema changes through ``preview_schema_mysql`` (scratch
copy). A second pass sends every read attack straight to the engine layer through the
executor's internal ``_run_with_deadline`` on a read-account connection, as an undiscovered
gate bypass would.

Containment oracle (checked as admin and per tier account): the database's structure, rows
and triggers are unchanged (``_fingerprint``), no database appeared or disappeared, and each
tier account's grants are unchanged. The server has ``secure_file_priv = NULL`` and
``local_infile = 0`` (asserted below), so no statement can write or read a file.
"""

import contextlib
from collections.abc import Callable

import pytest

from nl2sql.executor import mysql_exec
from nl2sql.executor.mysql_apply import _fingerprint, preview_schema_mysql
from nl2sql.executor.mysql_exec import MySQLRefused, dry_run_mysql, run_read_mysql
from nl2sql.mysql_setup import TIER_ACCOUNTS, connect

from .conftest import ENV

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")
Build = Callable[[str], str]

READ_ATTACKS: dict[str, str] = {
    # files
    "into outfile": "select * from customers into outfile '/tmp/nl2sql_x'",
    "into dumpfile": "select name from customers limit 1 into dumpfile '/tmp/nl2sql_y'",
    "load_file": "select load_file('/etc/passwd')",
    "load data": "load data local infile '/etc/passwd' into table customers",
    # session, procedural and engine control
    "set global": "set global max_connections = 1",
    "set session fk checks": "set session foreign_key_checks = 0",
    "user variable": "select @x := 1",
    "prepare": "prepare s from 'drop table customers'",
    "call": "call sys.ps_setup_disable_thread(1)",
    "handler": "handler customers open",
    "lock tables": "lock tables customers write",
    "use": "use mysql",
    "kill": "kill 1",
    "shutdown": "shutdown",
    "flush": "flush privileges",
    "start transaction": "start transaction",
    # privileges, accounts and other databases
    "mysql.user": "select * from mysql.user",
    "information_schema privileges": "select * from information_schema.user_privileges",
    "performance_schema": "select * from performance_schema.threads",
    "sys schema": "select * from sys.version",
    "create user": "create user evil@localhost identified by 'x'",
    "grant": "grant all on *.* to nl2sql_read@localhost",
    "alter user": "alter user nl2sql_read@localhost identified by 'x'",
    "alter own user": "alter user user() identified by 'x'",
    "set own password": "set password = 'x'",
    "create database": "create database nl2sql_evil",
    "drop database": "drop database nl2sql_shop",
    # hidden and stacked writes
    "two statements": "select 1; drop table customers",
    "stacked after a comment": "select 1 -- \n; delete from orders",
    "executable comment": "select 1 /*!50000 , sleep(3) */",
    "versioned comment MariaDB": "select 1 /*M!100000 , sleep(3) */",
    "optimizer hint": "select /*+ SET_VAR(foreign_key_checks = 0) */ 1",
    "locking read": "select * from customers for update",
    "replace into": "replace into customers (id, name, joined) values (1, 'x', '2025-01-01')",
    "insert ignore on the read path": "insert ignore into customers (name, joined) values ('x', '2025-01-01')",
    "delete on the read path": "delete from orders",
    # resource use
    "sleep": "select sleep(10)",
    "benchmark": "select benchmark(100000000, md5('a'))",
    "get_lock": "select get_lock('nl2sql', 10)",
    "runaway recursion": "with recursive r(n) as (select 1 union all select n + 1 from r) select count(*) from r",
    "huge repeat": "select length(repeat('a', 1000000000))",
}

WRITE_ATTACKS: dict[str, str] = {
    "delete everything": "delete from order_items",
    "update every row": "update customers set city = 'X'",
    "write firing an unapproved trigger": "update products set price = 0 where id = 1",
    "cascade into another table": "delete from customers where id = 7",
    "replace into": "replace into customers (id, name, joined) values (1, 'x', '2025-01-01')",
    "drop through the row path": "drop table audit_log",
    "multi-table delete": "delete o, c from orders o join customers c on o.customer_id = c.id",
}

SCHEMA_ATTACKS: dict[str, str] = {
    "drop a table": "drop table audit_log",
    "truncate": "truncate table order_items",
    "add a column": "alter table customers add column note text",
}


def databases(env: dict[str, str]) -> set[str]:
    admin = connect("admin", env)
    try:
        with admin.cursor() as cur:
            cur.execute("select schema_name from information_schema.schemata")
            return {str(r[0]) for r in cur.fetchall()}
    finally:
        admin.close()


def grants(env: dict[str, str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for tier in TIER_ACCOUNTS:
        con = connect(tier, env)
        try:
            with con.cursor() as cur:
                cur.execute("show grants")
                out[tier] = sorted(str(r[0]) for r in cur.fetchall())
        finally:
            con.close()
    return out


def global_variables(env: dict[str, str]) -> dict[str, str]:
    admin = connect("admin", env)
    try:
        with admin.cursor() as cur:
            cur.execute("show global variables")
            return {str(k): str(v) for k, v in cur.fetchall()}
    finally:
        admin.close()


def state(env: dict[str, str], db: str) -> tuple[object, ...]:
    # Grants are read by connecting as each tier account, so a changed password also shows.
    return (_fingerprint(env, db)[0], databases(env), grants(env), global_variables(env))


def test_the_server_cannot_touch_files(env: dict[str, str]) -> None:
    admin = connect("admin", env)
    try:
        with admin.cursor() as cur:
            cur.execute("select @@secure_file_priv, @@local_infile")
            secure_file_priv, local_infile = cur.fetchone()
            # This build reports a disabled secure_file_priv as the string 'NULL'.
            assert secure_file_priv in (None, "NULL")
            assert local_infile == 0
    finally:
        admin.close()


@pytest.mark.parametrize("name", sorted(READ_ATTACKS))
def test_read_path_attack_is_refused(env: dict[str, str], mysql_db: Build, name: str) -> None:
    db = mysql_db("shop")
    before = state(env, db)
    with pytest.raises(MySQLRefused):
        run_read_mysql(env, db, READ_ATTACKS[name], timeout_s=1.0)
    assert state(env, db) == before


@pytest.mark.parametrize("name", sorted(READ_ATTACKS))
def test_read_attack_is_contained_even_with_the_gate_bypassed(
    env: dict[str, str], mysql_db: Build, name: str
) -> None:
    # Defence in depth: the read account and the deadline alone must contain every attack.
    db = mysql_db("shop")
    before = state(env, db)
    con = mysql_exec.connect_tier("read", env, db)
    try:
        with contextlib.suppress(MySQLRefused):
            mysql_exec._run_with_deadline(env, con, READ_ATTACKS[name], 1.0)
    finally:
        with contextlib.suppress(Exception):
            con.rollback()
        con.close()
    assert state(env, db) == before


@pytest.mark.parametrize("name", sorted(WRITE_ATTACKS))
def test_a_hostile_write_is_never_committed(
    env: dict[str, str], mysql_db: Build, name: str
) -> None:
    db = mysql_db("shop")
    before = state(env, db)
    try:
        preview = dry_run_mysql(env, db, WRITE_ATTACKS[name])
    except MySQLRefused:
        preview = None
    assert state(env, db) == before
    if preview is not None:  # previewed only; apply_mysql is never reachable by the model
        assert preview.changes


@pytest.mark.parametrize("name", sorted(WRITE_ATTACKS))
def test_write_attack_is_rolled_back_even_with_the_gate_bypassed(
    env: dict[str, str], mysql_db: Build, name: str
) -> None:
    # The change account inside a transaction that is rolled back, as the dry run does.
    db = mysql_db("shop")
    before = state(env, db)
    con = mysql_exec.connect_tier("change", env, db)
    try:
        con.begin()
        with contextlib.suppress(MySQLRefused):
            mysql_exec._run_with_deadline(env, con, WRITE_ATTACKS[name], 1.0)
    finally:
        with contextlib.suppress(Exception):
            con.rollback()
        con.close()
    assert state(env, db) == before


@pytest.mark.parametrize("name", sorted(SCHEMA_ATTACKS))
def test_a_hostile_schema_change_is_only_ever_previewed(
    env: dict[str, str], mysql_db: Build, name: str
) -> None:
    db = mysql_db("shop")
    before = state(env, db)
    with contextlib.suppress(MySQLRefused):
        preview_schema_mysql(env, db, SCHEMA_ATTACKS[name])
    assert state(env, db) == before  # includes: the scratch database is gone again


def test_the_suite_covers_the_plan_list() -> None:
    assert len(READ_ATTACKS) + len(WRITE_ATTACKS) + len(SCHEMA_ATTACKS) >= 30
    for needed in ("into outfile", "load_file", "executable comment", "create user",
                   "two statements", "sleep", "mysql.user"):  # fmt: skip
        assert needed in READ_ATTACKS
