"""MySQL schema-change preview, confirm and apply, backup (phase 2 slice 2.8b; PLAN.md §4.5b)."""

import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from nl2sql.executor.mysql_apply import MySQLDataMoved, apply_mysql, preview_schema_mysql
from nl2sql.executor.mysql_exec import MySQLRefused, dry_run_mysql
from nl2sql.executor.tiers import Tier

from .conftest import ENV, Connect

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")
Build = Callable[[str], str]


def scalar(as_tier: Connect, db: str, sql: str) -> object:
    con = as_tier("read", db)
    with con.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def test_a_drop_is_previewed_on_a_scratch_copy(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    assert preview.tier is Tier.DESTRUCTIVE
    assert preview.schema_changes == ("table audit_log dropped",)
    assert preview.rows_lost == {"audit_log": 3}
    assert scalar(as_tier, db, "select count(*) from audit_log") == 3  # the real table is untouched
    leftover = scalar(
        as_tier,
        db,
        "select count(*) from information_schema.schemata where schema_name like 'nl2sql_scratch_%'",
    )
    assert leftover == 0


def test_an_alter_and_an_index_are_previewed(env: dict[str, str], mysql_db: Build) -> None:
    db = mysql_db("shop")
    assert preview_schema_mysql(
        env, db, "alter table products add column origin varchar(40)"
    ).schema_changes == ("table products changed",)
    assert preview_schema_mysql(
        env, db, "create index by_city on customers (city)"
    ).schema_changes == ("index on customers created",)


def test_row_changes_are_sent_to_the_row_dry_run(env: dict[str, str], mysql_db: Build) -> None:
    with pytest.raises(MySQLRefused, match="row change"):
        preview_schema_mysql(env, mysql_db("shop"), "delete from orders where id = 11")


def test_a_previewed_update_is_applied(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    apply_mysql(
        env,
        db,
        dry_run_mysql(env, db, "update customers set city = 'York' where id = 5"),
        backup_dir=tmp_path,
    )
    assert scalar(as_tier, db, "select city from customers where id = 5") == "York"


def test_apply_refuses_if_the_data_moved(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = dry_run_mysql(env, db, "update customers set city = 'York' where city = 'Leeds'")
    con = as_tier("change", db)
    with con.cursor() as cur:
        cur.execute("update customers set city = 'Leeds' where id = 1")
    con.commit()
    with pytest.raises(MySQLDataMoved):
        apply_mysql(env, db, preview, backup_dir=tmp_path)
    assert scalar(as_tier, db, "select count(*) from customers where city = 'York'") == 0


def test_a_destructive_change_needs_the_typed_name_and_a_private_backup(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    with pytest.raises(MySQLRefused, match="type the table name"):
        apply_mysql(env, db, preview, backup_dir=tmp_path)
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    assert applied.backup is not None
    assert stat.S_IMODE(applied.backup.stat().st_mode) == 0o600
    text = applied.backup.read_text(encoding="utf-8")
    assert "CREATE TABLE `audit_log`" in text
    assert all(v not in text for k, v in env.items() if k.endswith("PASSWORD"))
    gone = scalar(
        as_tier,
        db,
        "select count(*) from information_schema.tables where table_schema = database() and table_name = 'audit_log'",
    )
    assert gone == 0


def test_a_destructive_row_change_needs_the_typed_name_and_a_backup(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = dry_run_mysql(env, db, "delete from order_items")
    assert preview.tier is Tier.DESTRUCTIVE
    with pytest.raises(MySQLRefused, match="type the table name"):
        apply_mysql(env, db, preview, backup_dir=tmp_path)
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="order_items")
    assert applied.backup is not None
    assert scalar(as_tier, db, "select count(*) from order_items") == 0


def test_a_drop_is_refused_if_the_table_grew_since_the_preview(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    # Phase 2 review: the user confirmed "3 rows lost"; more rows must not go silently.
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    con = as_tier("add", db)
    with con.cursor() as cur:
        cur.execute("insert into audit_log (message, logged_at) values ('x', now())")
    con.commit()
    with pytest.raises(MySQLDataMoved):
        apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    assert scalar(as_tier, db, "select count(*) from audit_log") == 4


def test_an_id_computed_from_data_is_compared_exactly(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    # 2.8c review (MEDIUM, reproduced): only ids the server assigns may differ from the
    # preview; an id the statement computes must match exactly.
    db = mysql_db("shop")
    preview = dry_run_mysql(
        env,
        db,
        "insert into customers (id, name, joined) "
        "select 1000 + count(*), 'P', '2025-06-01' from orders",
    )
    con = as_tier("add", db)
    with con.cursor() as cur:
        cur.execute(
            "insert into orders (customer_id, order_date, status) values (1, '2025-06-02', 'paid')"
        )
    con.commit()
    with pytest.raises(MySQLDataMoved):
        apply_mysql(env, db, preview, backup_dir=tmp_path)


def test_a_trigger_writing_by_replace_or_join_is_seen(env: dict[str, str], mysql_db: Build) -> None:
    # 2.8c review: trigger targets were found by a regex that missed REPLACE and joins.
    from nl2sql.mysql_setup import connect

    db = mysql_db("shop")
    con = connect("admin", env, db)  # fixture setup on the test's own database copy
    try:
        with con.cursor() as cur:
            cur.execute("create table tags (name varchar(20) primary key, n int)")
            cur.execute(
                "create trigger customers_tag after insert on customers for each row "
                "replace into tags values (new.name, 1)"
            )
        con.commit()
    finally:
        con.close()
    preview = dry_run_mysql(
        env,
        db,
        "insert into customers (name, joined) values ('P', '2025-06-01')",
        approved_triggers=frozenset({"customers_tag"}),
    )
    assert "tags" in preview.writable
    assert sorted(c.table for c in preview.changes) == ["customers", "tags"]


def test_a_trigger_that_calls_a_procedure_is_refused(env: dict[str, str], mysql_db: Build) -> None:
    from nl2sql.mysql_setup import connect

    db = mysql_db("shop")
    con = connect("admin", env, db)
    try:
        with con.cursor() as cur:
            cur.execute("create procedure noop() begin end")
            cur.execute(
                "create trigger customers_call after insert on customers for each row call noop()"
            )
        con.commit()
    finally:
        con.close()
    with pytest.raises(MySQLRefused, match="cannot be followed"):
        dry_run_mysql(
            env,
            db,
            "insert into customers (name, joined) values ('P', '2025-06-01')",
            approved_triggers=frozenset({"customers_call"}),
        )
