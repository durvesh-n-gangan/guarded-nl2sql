"""MySQL undo (phase 2 slice 2.8c; PLAN.md §4.5b "Undo as in §4.5").

Row changes are undone by inverse statements built from the exact values read inside the
apply transaction, committed only if the touched tables come back exactly as they were and
nothing else changed. Schema changes are undone by restoring the mysqldump backup, after
checking the dump's hash and that nothing changed since the apply.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from nl2sql.executor.mysql_apply import (
    MySQLUndoRefused,
    apply_mysql,
    preview_schema_mysql,
    undo_mysql,
)
from nl2sql.executor.mysql_exec import dry_run_mysql
from nl2sql.mysql_setup import connect

from .conftest import ENV, Connect

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")
Build = Callable[[str], str]


def rows(as_tier: Connect, db: str, sql: str) -> list[tuple[object, ...]]:
    con = as_tier("read", db)
    with con.cursor() as cur:
        cur.execute(sql)
        out = [tuple(r) for r in cur.fetchall()]
    con.rollback()
    return out


def admin_run(env: dict[str, str], db: str, *statements: str) -> None:
    con = connect("admin", env, db)  # fixture setup on the test's own database copy
    try:
        with con.cursor() as cur:
            for sql in statements:
                cur.execute(sql)
        con.commit()
    finally:
        con.close()


def test_an_update_is_undone(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    before = rows(as_tier, db, "select * from customers order by id")
    applied = apply_mysql(
        env, db, dry_run_mysql(env, db, "update customers set city = 'York' where id = 5"),
        backup_dir=tmp_path,
    )  # fmt: skip
    assert rows(as_tier, db, "select city from customers where id = 5") == [("York",)]
    undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select * from customers order by id") == before


def test_an_insert_is_undone(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    before = rows(as_tier, db, "select * from customers order by id")
    preview = dry_run_mysql(
        env, db, "insert into customers (name, joined) values ('Priya Shah', '2025-06-01')"
    )
    undo_mysql(env, apply_mysql(env, db, preview, backup_dir=tmp_path).undo)
    assert rows(as_tier, db, "select * from customers order by id") == before


def test_a_cascaded_delete_is_undone_parent_and_children(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("clinic")
    appointments = rows(as_tier, db, "select * from appointments order by id")
    prescriptions = rows(as_tier, db, "select * from prescriptions order by id")
    preview = dry_run_mysql(env, db, "delete from appointments where id = 2")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path)
    assert len(rows(as_tier, db, "select * from prescriptions")) == len(prescriptions) - 2
    undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select * from appointments order by id") == appointments
    assert rows(as_tier, db, "select * from prescriptions order by id") == prescriptions


def test_undo_is_refused_if_the_rows_changed_since(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    applied = apply_mysql(
        env, db, dry_run_mysql(env, db, "update customers set city = 'York' where id = 5"),
        backup_dir=tmp_path,
    )  # fmt: skip
    admin_run(env, db, "update customers set city = 'Hull' where id = 5")
    with pytest.raises(MySQLUndoRefused, match="changed since"):
        undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select city from customers where id = 5") == [("Hull",)]


def test_undo_that_would_fire_a_trigger_is_refused_and_changes_nothing(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    # The inverse update fires the price trigger again (definer rights), which adds an
    # audit_log row; the undo is then not exact and must be rolled back.
    db = mysql_db("shop")
    approved = frozenset({"products_price_audit"})
    sql = "update products set price = 13 where id = 1"
    applied = apply_mysql(
        env, db, dry_run_mysql(env, db, sql, approved_triggers=approved),
        backup_dir=tmp_path, approved_triggers=approved,
    )  # fmt: skip
    products = rows(as_tier, db, "select * from products order by id")
    audit = rows(as_tier, db, "select count(*) from audit_log")
    with pytest.raises(MySQLUndoRefused, match="exact undo is not possible"):
        undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select * from products order by id") == products
    assert rows(as_tier, db, "select count(*) from audit_log") == audit


def test_duplicate_rows_without_a_key_are_restored(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    admin_run(
        env,
        db,
        "create table tags (name varchar(10), note varchar(10))",
        "insert into tags values ('a', null), ('a', null), ('b', 'x')",
    )
    preview = dry_run_mysql(env, db, "delete from tags where name = 'a'")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="tags")
    undo_mysql(env, applied.undo)
    assert sorted(rows(as_tier, db, "select * from tags"), key=repr) == sorted(
        [("a", None), ("a", None), ("b", "x")], key=repr
    )


def test_a_dropped_table_is_restored_from_the_backup(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    before = rows(as_tier, db, "select * from audit_log order by id")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select * from audit_log order by id") == before


def test_a_created_table_is_removed_by_the_undo(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "create table notes (id int primary key)")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="notes")
    undo_mysql(env, applied.undo)
    tables = rows(
        as_tier,
        db,
        "select table_name from information_schema.tables where table_schema = database() "
        "and table_name = 'notes'",
    )
    assert tables == []


def test_a_schema_undo_is_refused_if_anything_changed_since(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    admin_run(env, db, "update customers set city = 'Hull' where id = 5")
    with pytest.raises(MySQLUndoRefused, match="changed since"):
        undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select city from customers where id = 5") == [("Hull",)]


def test_a_tampered_backup_is_never_restored(
    env: dict[str, str], mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    assert applied.backup is not None
    with applied.backup.open("a", encoding="utf-8") as handle:
        handle.write("\ncreate table planted (x int);\n")
    with pytest.raises(MySQLUndoRefused, match="backup file has changed"):
        undo_mysql(env, applied.undo)


def test_undo_never_leaves_an_orphan_in_a_table_it_did_not_touch(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    # 2.8c review (HIGH, reproduced): with FK checks off, undoing an insert removed a
    # customer that an order added since still referenced.
    db = mysql_db("shop")
    preview = dry_run_mysql(
        env, db, "insert into customers (id, name, joined) values (500, 'P', '2025-06-01')"
    )
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path)
    admin_run(
        env, db,
        "insert into orders (customer_id, order_date, status) values (500, '2025-06-02', 'paid')",
    )  # fmt: skip
    with pytest.raises(MySQLUndoRefused):
        undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select count(*) from customers where id = 500") == [(1,)]


def test_an_on_update_cascade_is_undone(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    admin_run(
        env,
        db,
        "create table regions (code varchar(4) primary key)",
        "create table depots (id int primary key, region varchar(4), foreign key (region) "
        "references regions (code) on update cascade)",
        "insert into regions values ('N'), ('S'), ('E')",
        "insert into depots values (1, 'N'), (2, 'S'), (3, 'E')",
    )
    before = rows(as_tier, db, "select * from depots order by id")
    preview = dry_run_mysql(env, db, "update regions set code = 'NO' where code = 'N'")
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path)
    undo_mysql(env, applied.undo)
    assert rows(as_tier, db, "select * from depots order by id") == before
    assert rows(as_tier, db, "select code from regions order by code") == [("E",), ("N",), ("S",)]
