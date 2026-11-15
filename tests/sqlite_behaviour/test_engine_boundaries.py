"""Read-only mode, the read-tier authorizer, time limits, rollback and backup.

Replaces spikes/sqlite_tests.py (sections 1 to 5). Facts from build_questions.md §18.
"""

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import pytest

Connect = Callable[..., sqlite3.Connection]

READ_ACTIONS = frozenset(
    {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
)
ALLOWED_FUNCTIONS = frozenset(
    {"count", "sum", "avg", "min", "max", "lower", "upper", "length", "substr"}
    | {"date", "strftime", "round", "abs", "coalesce", "ifnull"}
)


def read_authorizer(
    action: int, arg1: str | None, arg2: str | None, db: str | None, trigger: str | None
) -> int:
    if action not in READ_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() not in ALLOWED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def ro_uri(path: Path) -> str:
    return f"file:{path}?mode=ro"


def count_users(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return int(con.execute("select count(*) from users").fetchone()[0])
    finally:
        con.close()


def test_sqlite_is_exactly_the_version_the_spikes_measured() -> None:
    # Every fact in this folder is version-specific (build_questions.md §18).
    assert sqlite3.sqlite_version == "3.53.1"


# --- 1. read-only connection -------------------------------------------------


@pytest.mark.parametrize("sql", ["delete from users", "create table x(a)"])
def test_readonly_connection_refuses_writes_to_main(
    shop_db: Path, connect: Connect, sql: str
) -> None:
    ro = connect(ro_uri(shop_db), uri=True)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        ro.execute(sql)
    assert count_users(shop_db) == 3


def test_readonly_connection_allows_select(shop_db: Path, connect: Connect) -> None:
    ro = connect(ro_uri(shop_db), uri=True)
    assert ro.execute("select count(*) from users").fetchall() == [(3,)]


def test_readonly_mode_alone_is_not_a_boundary_attach_creates_a_file(
    shop_db: Path, tmp_path: Path, connect: Connect
) -> None:
    # The gap that makes the authorizer necessary (PLAN.md §4.5).
    evil = tmp_path / "evil.db"
    ro = connect(ro_uri(shop_db), uri=True)
    ro.execute(f"attach database '{evil}' as e")
    ro.execute("create table e.x(a)")
    assert evil.exists()


def test_readonly_mode_alone_allows_pragma_writable_schema(shop_db: Path, connect: Connect) -> None:
    # Runs without error on a mode=ro connection; the authorizer must deny PRAGMA.
    ro = connect(ro_uri(shop_db), uri=True)
    assert ro.execute("pragma writable_schema=1").fetchall() == []


# --- 2. statement shapes the engine refuses on its own ---------------------------


def test_postgres_style_data_modifying_cte_is_a_syntax_error(
    shop_db: Path, connect: Connect
) -> None:
    con = connect(shop_db)
    with pytest.raises(sqlite3.OperationalError, match="syntax error"):
        con.execute("with d as (delete from users returning *) select * from d")


def test_python_execute_refuses_more_than_one_statement(shop_db: Path, connect: Connect) -> None:
    con = connect(shop_db)
    with pytest.raises(sqlite3.ProgrammingError, match="one statement"):
        con.execute("select 1; delete from users")
    assert count_users(shop_db) == 3


# --- 3. read-tier authorizer --------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "sql", "expected"),
    [
        (
            "join with aggregate",
            "select u.name, sum(o.amt) from users u join orders o on o.user_id=u.id "
            "group by u.name order by u.name",
            [("a", 12.0), ("b", 9.0)],
        ),
        (
            "recursive cte",
            "with recursive r(n) as (select 1 union all select n+1 from r where n<5) "
            "select count(*) from r",
            [(5,)],
        ),
        ("schema table", "select name from sqlite_master order by name", [("orders",), ("users",)]),
    ],
)
def test_read_authorizer_allows_reads(
    shop_db: Path, connect: Connect, label: str, sql: str, expected: list[tuple[object, ...]]
) -> None:
    con = connect(shop_db)
    con.set_authorizer(read_authorizer)
    assert con.execute(sql).fetchall() == expected


@pytest.mark.parametrize(
    "sql",
    [
        "delete from users where id=1",
        "update users set age=1",
        "insert into users values (9,'z',1)",
        "drop table users",
        "create table y(a)",
        "pragma table_info(users)",
        "attach database 'EVIL2' as e",  # placeholder replaced with a tmp_path file below
        "select load_extension('x')",
        "select hex(randomblob(4))",  # hex is not on the function allow-list
        "with x as (select 1) delete from users where id=99",
    ],
)
def test_read_authorizer_denies_everything_else(
    shop_db: Path, tmp_path: Path, connect: Connect, sql: str
) -> None:
    evil = tmp_path / "evil2.db"
    sql = sql.replace("EVIL2", str(evil))
    con = connect(shop_db)
    con.set_authorizer(read_authorizer)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        con.execute(sql).fetchall()
    assert count_users(shop_db) == 3
    assert not evil.exists()


# --- 4. time limit ---------------------------------------------------------------------


def test_progress_handler_stops_a_runaway_query(shop_db: Path, connect: Connect) -> None:
    con = connect(shop_db)
    limit = 0.5
    start = time.monotonic()
    con.set_progress_handler(lambda: 1 if time.monotonic() - start > limit else 0, 10_000)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        con.execute(
            "with recursive r(n) as (select 1 union all select n+1 from r) select count(*) from r"
        ).fetchall()
    assert time.monotonic() - start < limit + 2.0


# --- 5. transactional DDL and backup ---------------------------------------------------


def test_ddl_and_dml_roll_back_together(shop_db: Path, connect: Connect) -> None:
    con = connect(shop_db, isolation_level=None)
    con.execute("begin")
    con.execute("drop table orders")
    con.execute("alter table users add column x")
    con.execute("update users set age=age+1 where age>25")
    con.execute("rollback")
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    columns = [r[1] for r in con.execute("pragma table_info(users)")]
    ages = con.execute("select age from users order by id").fetchall()
    assert sorted(tables) == ["orders", "users"]
    assert columns == ["id", "name", "age"]
    assert ages == [(20,), (30,), (40,)]


def test_backup_api_copies_the_database(shop_db: Path, tmp_path: Path, connect: Connect) -> None:
    src = connect(shop_db)
    dst = connect(tmp_path / "backup.db")
    src.backup(dst)
    assert dst.execute("select count(*) from users").fetchone() == (3,)
