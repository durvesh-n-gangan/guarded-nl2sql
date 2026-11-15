"""MySQL backend (phase 2 slice 2.8a; PLAN.md §4.5b): read path and DML dry run."""

from collections.abc import Callable

import pytest

from nl2sql.executor import mysql_exec
from nl2sql.executor.mysql_exec import MySQLRefused, dry_run_mysql, run_read_mysql
from nl2sql.executor.tiers import Tier

from .conftest import ENV, Connect

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")
Build = Callable[[str], str]


def count(as_tier: Connect, db: str, sql: str) -> object:
    con = as_tier("read", db)
    with con.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def test_a_read_returns_rows_through_the_read_account(env: dict[str, str], mysql_db: Build) -> None:
    db = mysql_db("shop")
    result = run_read_mysql(env, db, "select count(*) from orders where lower(status) = 'paid'")
    assert result.rows == ((8,),)
    assert run_read_mysql(env, db, "select count(*) from orders where status = 'paid'").rows == (
        (6,),
    )


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("delete from orders where id = 11", "not a read"),
        ("select 1 /*!50000 + sleep(1) */", "executable comment"),
        ("select * from information_schema.tables", "system table"),
        ("select sleep(5)", "function sleep"),
        ("select * from nope", "unknown table"),
        ("select * from customers for update", "locking"),
    ],
)
def test_the_mysql_gate_runs_first(
    env: dict[str, str], mysql_db: Build, sql: str, reason: str
) -> None:
    with pytest.raises(MySQLRefused, match=reason):
        run_read_mysql(env, mysql_db("shop"), sql)


def test_another_project_database_cannot_be_named(env: dict[str, str], mysql_db: Build) -> None:
    shop, clinic = mysql_db("shop"), mysql_db("clinic")
    with pytest.raises(MySQLRefused, match="qualified"):
        run_read_mysql(env, shop, f"select * from {clinic}.patients")


def test_rows_are_capped(env: dict[str, str], mysql_db: Build) -> None:
    result = run_read_mysql(env, mysql_db("shop"), "select id from orders order by id", max_rows=5)
    assert len(result.rows) == 5
    assert result.truncated is True


def test_an_update_is_previewed_and_rolled_back(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    db = mysql_db("shop")
    preview = dry_run_mysql(env, db, "update customers set city = 'York' where id = 5")
    assert preview.tier is Tier.CHANGE
    ((table, op, old, new),) = [(c.table, c.op, c.old, c.new) for c in preview.changes]
    assert (table, op) == ("customers", "U")
    assert old is not None
    assert new is not None
    assert any("York" in v for v in new)
    assert not any("York" in v for v in old)
    assert count(as_tier, db, "select count(*) from customers where city = 'York'") == 0


def test_an_insert_is_previewed(env: dict[str, str], mysql_db: Build) -> None:
    preview = dry_run_mysql(
        env,
        mysql_db("shop"),
        "insert into customers (name, joined) values ('Priya Shah', '2025-06-01')",
    )
    assert preview.tier is Tier.ADD
    assert [c.op for c in preview.changes] == ["I"]


def test_a_cascade_is_shown_even_though_mysql_fires_no_triggers_for_it(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    db = mysql_db("clinic")
    preview = dry_run_mysql(env, db, "delete from appointments where id = 2")
    assert sorted({c.table for c in preview.changes}) == ["appointments", "prescriptions"]
    assert preview.cascade_tables == frozenset({"prescriptions"})
    assert count(as_tier, db, "select count(*) from prescriptions") == 6  # rolled back


def test_an_unapproved_trigger_is_refused_because_it_runs_with_definer_rights(
    env: dict[str, str], mysql_db: Build
) -> None:
    with pytest.raises(MySQLRefused, match="products_price_audit"):
        dry_run_mysql(env, mysql_db("shop"), "update products set price = 13 where id = 1")


def test_an_approved_trigger_and_its_writes_are_shown(env: dict[str, str], mysql_db: Build) -> None:
    preview = dry_run_mysql(
        env,
        mysql_db("shop"),
        "update products set price = 13 where id = 1",
        approved_triggers=frozenset({"products_price_audit"}),
    )
    assert sorted(c.table for c in preview.changes) == ["audit_log", "products"]


def test_bulk_changes_are_escalated(env: dict[str, str], mysql_db: Build) -> None:
    assert (
        dry_run_mysql(env, mysql_db("shop"), "update customers set city = 'X' where id > 3").tier
        is Tier.DESTRUCTIVE
    )


def test_a_read_is_sent_to_the_read_path(env: dict[str, str], mysql_db: Build) -> None:
    with pytest.raises(MySQLRefused, match="read path"):
        dry_run_mysql(env, mysql_db("shop"), "select * from customers")


def test_a_write_that_runs_too_long_is_killed(env: dict[str, str], mysql_db: Build) -> None:
    # MAX_EXECUTION_TIME does not cover writes (slice 0.4); the client deadline kills the query.
    db = mysql_db("shop")
    con = mysql_exec.connect_tier("change", env, db)
    try:
        with pytest.raises(MySQLRefused, match="time limit"):
            mysql_exec._run_with_deadline(
                env, con, "update customers set city = city where id = 1 and sleep(3) = 0", 0.5
            )
    finally:
        con.rollback()
        con.close()


def test_triggers_are_seen_even_though_the_read_account_cannot_see_them(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    db = mysql_db("shop")
    con = as_tier("read", db)
    with con.cursor() as cur:
        cur.execute(
            "select count(*) from information_schema.triggers where trigger_schema = %s", (db,)
        )
        assert cur.fetchone()[0] == 0  # hidden from the tier account (measured)
    assert "products_price_audit" in mysql_exec._schema(env, db).triggers
