"""MySQL backend (phase 2 slice 2.8a; PLAN.md §4.5b): read path and DML dry run."""

from collections.abc import Callable
from pathlib import Path

import pytest

from nl2sql.executor import mysql_exec
from nl2sql.executor.mysql_exec import MySQLRefused, dry_run_mysql, run_read_mysql
from nl2sql.executor.tiers import Tier
from nl2sql.mysql_setup import connect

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


def admin_run(env: dict[str, str], db: str, *statements: str) -> None:
    con = connect("admin", env, db)
    try:
        with con.cursor() as cur:
            for sql in statements:
                cur.execute(sql)
        con.commit()
    finally:
        con.close()


def test_an_on_update_cascade_is_shown(env: dict[str, str], mysql_db: Build) -> None:
    # Slice 2.8 review: cascades follow the update rule as well as the delete rule.
    db = mysql_db("shop")
    admin_run(
        env,
        db,
        "create table regions (code varchar(4) primary key)",
        "create table depots (id int primary key, region varchar(4), foreign key (region) "
        "references regions (code) on update cascade)",
        "insert into regions values ('N'), ('S')",
        "insert into depots values (1, 'N'), (2, 'S')",
    )
    preview = dry_run_mysql(env, db, "update regions set code = 'NO' where code = 'N'")
    assert sorted({c.table for c in preview.changes}) == ["depots", "regions"]
    assert "depots" in preview.cascade_tables


def test_a_write_to_a_table_that_cannot_be_rolled_back_is_refused(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # Slice 2.8 review: MyISAM ignores ROLLBACK, so a dry run would keep its change.
    db = mysql_db("shop")
    admin_run(
        env,
        db,
        "create table notes (id int primary key, body varchar(20)) engine = MyISAM",
        "insert into notes values (1, 'a')",
    )
    with pytest.raises(MySQLRefused, match="not InnoDB"):
        dry_run_mysql(env, db, "update notes set body = 'b' where id = 1")
    assert count(as_tier, db, "select body from notes where id = 1") == "a"


def test_a_trigger_fired_by_an_approved_trigger_needs_approval_too(
    env: dict[str, str], mysql_db: Build
) -> None:
    # Slice 2.8 review: approval follows trigger targets transitively.
    db = mysql_db("shop")
    admin_run(
        env,
        db,
        "create table audit_copy (id int auto_increment primary key, note varchar(40))",
        "create trigger audit_log_copy after insert on audit_log for each row "
        "insert into audit_copy (note) values ('copied')",
    )
    sql = "update products set price = 13 where id = 1"
    with pytest.raises(MySQLRefused, match="audit_log_copy"):
        dry_run_mysql(env, db, sql, approved_triggers=frozenset({"products_price_audit"}))
    preview = dry_run_mysql(
        env, db, sql, approved_triggers=frozenset({"products_price_audit", "audit_log_copy"})
    )
    assert sorted(c.table for c in preview.changes) == ["audit_copy", "audit_log", "products"]


def test_a_key_delete_that_cascades_into_many_rows_is_destructive_on_mysql(
    env: dict[str, str], mysql_db: Build
) -> None:
    # Phase 2 review (HIGH, reproduced): 60 cascaded rows were deleted at tier 2.
    db = mysql_db("clinic")
    admin_run(
        env,
        db,
        "insert into prescriptions (appointment_id, drug, dose_mg) values "
        + ", ".join(f"(1, 'd{n}', 1)" for n in range(30)),
    )
    assert dry_run_mysql(env, db, "delete from appointments where id = 1").tier is Tier.DESTRUCTIVE
    assert dry_run_mysql(env, db, "delete from appointments where id = 2").tier is Tier.CHANGE


def test_mysql_deletes_are_counted_against_the_session_budget(
    env: dict[str, str], mysql_db: Build, tmp_path: Path
) -> None:
    from nl2sql.executor.mysql_apply import apply_mysql
    from nl2sql.executor.tiers import DeleteBudget

    db = mysql_db("shop")
    budget = DeleteBudget()
    budget.record(19)
    preview = dry_run_mysql(
        env, db, "delete from order_items where order_id = 1 and product_id = 1", budget=budget
    )
    assert preview.tier is Tier.CHANGE
    apply_mysql(env, db, preview, backup_dir=tmp_path, budget=budget)
    assert budget.deleted_last_hour() == 20
    again = dry_run_mysql(
        env, db, "delete from order_items where order_id = 1 and product_id = 5", budget=budget
    )
    assert again.tier is Tier.DESTRUCTIVE
