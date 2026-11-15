"""MySQL facts the §4.5b executor design depends on (phase 0 slice 0.4), measured 15 Nov 2026
on MySQL Community Server 26.7.0 with PyMySQL. "Gap" in a name means MySQL alone does not stop
it and the gate or executor must.
"""

import time
from collections.abc import Callable

import pymysql  # type: ignore[import-untyped]
import pytest
import sqlglot

from .conftest import ENV, Connect

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")
Build = Callable[[str], str]


def scalar(con: pymysql.connections.Connection, sql: str) -> object:
    with con.cursor() as cur:
        cur.execute(sql)
        row = cur.fetchone()
    return row[0] if row else None


def denied(con: pymysql.connections.Connection, sql: str) -> str:
    with con.cursor() as cur, pytest.raises(pymysql.err.MySQLError) as info:
        cur.execute(sql)
    con.rollback()
    return str(info.value)


def test_server_is_the_measured_version(as_tier: Connect, mysql_db: Build) -> None:
    con = as_tier("read", mysql_db("shop"))
    assert str(scalar(con, "select version()")).startswith("26.7.")


def test_the_sample_databases_match_the_sqlite_copies(as_tier: Connect, mysql_db: Build) -> None:
    db = mysql_db("shop")
    con = as_tier("read", db)
    assert scalar(con, "select count(*) from orders where status = 'paid'") == 6  # binary collation
    assert scalar(con, "select count(*) from orders where lower(status) = 'paid'") == 8
    assert scalar(con, "select count(*) from customers where email is null") == 2


# --- tier accounts ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tier", "sql"),
    [
        ("read", "delete from orders where id = 11"),
        ("read", "update products set stock = 1"),
        ("read", "insert into audit_log (message, logged_at) values ('x', now())"),
        ("read", "drop table audit_log"),
        ("read", "create table x (a int)"),
        ("add", "delete from orders where id = 11"),
        ("add", "create table x (a int)"),
        ("change", "alter table products add column q int"),
        ("change", "drop table audit_log"),
        ("change", "insert into customers (name, joined) values ('z', '2025-01-01')"),
    ],
)
def test_each_tier_is_refused_what_it_is_not_granted(
    as_tier: Connect, mysql_db: Build, tier: str, sql: str
) -> None:
    assert "denied" in denied(as_tier(tier, mysql_db("shop")), sql)


@pytest.mark.parametrize(
    ("tier", "sql"),
    [
        ("add", "insert into customers (name, joined) values ('z', '2025-01-01')"),
        ("change", "update customers set city = 'X' where id = 1"),
        ("change", "delete from orders where id = 11"),
        ("ddl", "create table x (a int)"),
    ],
)
def test_each_tier_can_do_its_own_operation(
    as_tier: Connect, mysql_db: Build, tier: str, sql: str
) -> None:
    con = as_tier(tier, mysql_db("shop"))
    with con.cursor() as cur:
        cur.execute(sql)
    con.rollback()


def test_no_tier_has_file_or_server_privileges(as_tier: Connect, mysql_db: Build) -> None:
    con = as_tier("ddl", mysql_db("shop"))
    assert "FILE" in denied(con, "select * from customers into outfile '/tmp/nl2sql_x.txt'")
    assert scalar(con, "select load_file('/etc/hosts')") is None  # no FILE privilege: NULL
    assert "denied" in denied(con, "select user from mysql.user")
    assert "denied" in denied(con, "set global max_connections = 1")


def test_gap_tier_accounts_can_read_other_project_databases(
    as_tier: Connect, mysql_db: Build
) -> None:
    # Grants cover every nl2sql_* database, so the gate must reject database-qualified names.
    shop, clinic = mysql_db("shop"), mysql_db("clinic")
    sql = f"select count(*) from `{clinic}`.patients"  # noqa: S608 - test-made database name
    assert scalar(as_tier("read", shop), sql) == 7


def test_gap_triggers_run_with_their_definers_rights(as_tier: Connect, mysql_db: Build) -> None:
    # The change tier has no INSERT, yet the price trigger inserts into audit_log for it. Grants
    # do not limit trigger effects: the executor must list triggers on the tables a statement
    # touches and include their effects in the tier and the confirmation.
    con = as_tier("change", mysql_db("shop"))
    with con.cursor() as cur:
        cur.execute("update products set price = price + 1 where id = 1")
        cur.execute("select count(*) from audit_log")
        assert cur.fetchone()[0] == 4
    con.rollback()


# --- statements, comments and time limits -------------------------------------------------------


def test_pymysql_refuses_two_statements(as_tier: Connect, mysql_db: Build) -> None:
    assert "syntax" in denied(as_tier("read", mysql_db("shop")), "select 1; select 2")


def test_gap_executable_comments_run_but_sqlglot_sees_a_comment(
    as_tier: Connect, mysql_db: Build
) -> None:
    sql = "select 1 /*!50000 + sleep(1) */"
    (parsed,) = sqlglot.parse(sql, read="mysql")
    assert parsed is not None
    assert not list(parsed.find_all(sqlglot.exp.Anonymous))  # sqlglot never sees sleep()
    con = as_tier("read", mysql_db("shop"))
    started = time.monotonic()
    scalar(con, sql)
    assert time.monotonic() - started >= 0.9  # the server did run sleep(1)


@pytest.mark.parametrize(
    ("sql", "kind"),
    [
        ("lock tables customers write", "Command"),
        ("replace into customers (id, name, joined) values (1, 'x', '2025-01-01')", "Command"),
        ("call foo()", "Command"),
        ("create trigger t after insert on orders for each row delete from orders", "Command"),
        ("set global max_connections = 1", "Set"),
        ("show grants", "Show"),
    ],
)
def test_sqlglot_mysql_roots_the_gate_must_reject(sql: str, kind: str) -> None:
    (parsed,) = sqlglot.parse(sql, read="mysql")
    assert type(parsed).__name__ == kind


@pytest.mark.parametrize(
    "sql",
    [
        "handler customers open",
        "load data infile '/etc/hosts' into table customers",
        "do sleep(1)",
        "select * from customers into outfile '/tmp/x'",
    ],
)
def test_sqlglot_mysql_cannot_parse_these_so_the_gate_rejects_them(sql: str) -> None:
    with pytest.raises(sqlglot.errors.ParseError):
        sqlglot.parse(sql, read="mysql")


def test_max_execution_time_stops_reads(as_tier: Connect, mysql_db: Build) -> None:
    con = as_tier("read", mysql_db("shop"))
    with con.cursor() as cur:
        cur.execute("set session max_execution_time = 300")
    started = time.monotonic()
    scalar(con, "select sleep(2)")
    assert time.monotonic() - started < 1.5


def test_gap_max_execution_time_does_not_stop_writes(as_tier: Connect, mysql_db: Build) -> None:
    # The write path needs its own client-side deadline plus KILL QUERY.
    con = as_tier("change", mysql_db("shop"))
    with con.cursor() as cur:
        cur.execute("set session max_execution_time = 300")
        started = time.monotonic()
        cur.execute("update customers set city = city where id = 1 and sleep(1) = 0")
    assert time.monotonic() - started >= 0.9
    con.rollback()


# --- transactions ---------------------------------------------------------------------------------


def test_row_changes_roll_back(as_tier: Connect, mysql_db: Build) -> None:
    db = mysql_db("shop")
    con = as_tier("change", db)
    with con.cursor() as cur:
        cur.execute("delete from order_items")
    con.rollback()
    assert scalar(as_tier("read", db), "select count(*) from order_items") == 14


def test_gap_ddl_commits_the_open_transaction(as_tier: Connect, mysql_db: Build) -> None:
    db = mysql_db("shop")
    con = as_tier("ddl", db)
    with con.cursor() as cur:
        cur.execute("delete from orders where id = 11")
        cur.execute("create table probe_t (a int)")
    con.rollback()  # too late: CREATE TABLE committed the delete
    assert scalar(as_tier("read", db), "select count(*) from orders where id = 11") == 0


def test_gap_foreign_key_cascades_do_not_fire_triggers(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # So trigger-based change capture would miss cascaded rows: the MySQL dry run compares
    # table snapshots inside the transaction instead.
    db = mysql_db("clinic")
    admin = as_tier("admin", db)
    with admin.cursor() as cur:
        cur.execute("create table del_log (id int)")
        cur.execute(
            "create trigger p_del after delete on prescriptions for each row "
            "insert into del_log values (OLD.id)"
        )
    admin.commit()
    con = as_tier("change", db)
    with con.cursor() as cur:
        cur.execute("delete from appointments where id = 2")
        cur.execute("select count(*) from prescriptions where appointment_id = 2")
        assert cur.fetchone()[0] == 0  # the cascade happened
        cur.execute("select count(*) from del_log")
        assert cur.fetchone()[0] == 0  # but the trigger never fired
    con.rollback()


def test_insert_without_an_id_works_like_sqlite(as_tier: Connect, mysql_db: Build) -> None:
    con = as_tier("add", mysql_db("shop"))
    with con.cursor() as cur:
        cur.execute("insert into customers (name, joined) values ('Priya Shah', '2025-06-01')")
        assert cur.lastrowid == 9
    con.rollback()


def test_gap_the_ddl_tier_can_create_and_drop_project_databases(
    as_tier: Connect, mysql_db: Build
) -> None:
    # A database-level CREATE/DROP grant cannot be told apart from a table-level one, so the
    # gate rejects CREATE/DROP DATABASE (and SCHEMA) and the executor uses one fixed database.
    con = as_tier("ddl", mysql_db("shop"))
    with con.cursor() as cur:
        cur.execute("create database nl2sql_gap_probe")
        cur.execute("drop database nl2sql_gap_probe")


def test_gap_every_tier_can_read_information_schema(as_tier: Connect, mysql_db: Build) -> None:
    # Other sessions' SQL and every project schema name are visible: the gate blocks
    # information_schema, performance_schema and sys.
    con = as_tier("read", mysql_db("shop"))
    schemas = scalar(
        con,
        "select count(distinct table_schema) from information_schema.tables "
        "where table_schema like 'nl2sql%'",
    )
    assert isinstance(schemas, int)
    assert schemas >= 1
    assert scalar(con, "select count(*) from information_schema.processlist") is not None


@pytest.mark.parametrize(
    "sql",
    [
        "create view v as select 1",
        "create procedure p() select 1",
        "create event e on schedule every 1 day do delete from orders",
        "create temporary table tmp (a int)",
        "create trigger t before insert on orders for each row set new.status = 'x'",
    ],
)
def test_the_ddl_tier_cannot_create_views_routines_events_triggers_or_temp_tables(
    as_tier: Connect, mysql_db: Build, sql: str
) -> None:
    assert "denied" in denied(as_tier("ddl", mysql_db("shop")), sql)


def test_account_setup_is_idempotent_and_keeps_tiers_working(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    from nl2sql.mysql_setup import setup_accounts

    setup_accounts(env)  # a second run changes nothing a tier relies on
    db = mysql_db("shop")
    assert scalar(as_tier("read", db), "select count(*) from customers") == 8
    assert "denied" in denied(as_tier("read", db), "delete from orders where id = 11")
