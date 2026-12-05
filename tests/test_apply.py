"""Confirm and re-apply, backup, undo (phase 2 slice 2.5; PLAN.md §4.5)."""

import sqlite3
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.executor.sqlite_apply import DataMoved, UndoRefused, apply, undo
from nl2sql.executor.sqlite_write import WriteRefused, dry_run
from nl2sql.executor.tiers import DeleteBudget, Tier


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


@pytest.fixture
def backups(tmp_path: Path) -> Path:
    folder = tmp_path / "backups"
    folder.mkdir()
    return folder


def q(db: Path, sql: str) -> list[tuple[object, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_a_confirmed_change_is_applied_exactly_as_previewed(shop: Path, backups: Path) -> None:
    preview = dry_run(shop, "update customers set city = 'York' where id = 5")
    applied = apply(shop, preview, backup_dir=backups)
    assert q(shop, "select city from customers where id = 5") == [("York",)]
    assert applied.changes == preview.changes
    assert applied.backup is None  # tier 2: no backup


def test_if_the_data_moved_since_the_preview_nothing_is_committed(
    shop: Path, backups: Path
) -> None:
    preview = dry_run(shop, "update products set stock = 0 where stock > 50")  # 2 rows
    con = sqlite3.connect(shop)
    con.execute("update products set stock = 60 where id = 1")  # someone else changes the data
    con.commit()
    con.close()
    with pytest.raises(DataMoved, match="changed since the preview"):
        apply(shop, preview, backup_dir=backups)
    assert q(shop, "select count(*) from products where stock = 0") == [
        (1,)
    ]  # only Assam, as before


def test_tier_three_needs_the_typed_table_name_and_takes_a_backup(
    shop: Path, backups: Path
) -> None:
    preview = dry_run(shop, "delete from order_items")
    assert preview.tier is Tier.DESTRUCTIVE
    with pytest.raises(WriteRefused, match="type the table name"):
        apply(shop, preview, backup_dir=backups)
    with pytest.raises(WriteRefused, match="type the table name"):
        apply(shop, preview, backup_dir=backups, typed_confirmation="orders")
    applied = apply(shop, preview, backup_dir=backups, typed_confirmation="order_items")
    assert q(shop, "select count(*) from order_items") == [(0,)]
    assert applied.backup is not None
    assert q(applied.backup, "select count(*) from order_items") == [(14,)]


def test_deletes_are_counted_against_the_session_budget(shop: Path, backups: Path) -> None:
    budget = DeleteBudget()
    apply(
        shop, dry_run(shop, "delete from orders where id = 11"), backup_dir=backups, budget=budget
    )
    assert budget.deleted_last_hour() == 1


def test_undo_reverses_the_last_row_change(shop: Path, backups: Path) -> None:
    before = q(shop, "select * from customers order by id")
    applied = apply(
        shop, dry_run(shop, "update customers set city = 'York' where id = 5"), backup_dir=backups
    )
    undo(shop, applied.undo)
    assert q(shop, "select * from customers order by id") == before


def test_undo_reverses_inserts_and_deletes(shop: Path, backups: Path) -> None:
    before = q(shop, "select * from orders order by id")
    applied = apply(shop, dry_run(shop, "delete from orders where id = 11"), backup_dir=backups)
    undo(shop, applied.undo)
    assert q(shop, "select * from orders order by id") == before
    inserted = apply(
        shop,
        dry_run(shop, "insert into customers (name, joined) values ('Priya Shah', '2025-06-01')"),
        backup_dir=backups,
    )
    undo(shop, inserted.undo)
    assert q(shop, "select count(*) from customers") == [(8,)]


def test_undo_is_refused_if_the_rows_changed_since(shop: Path, backups: Path) -> None:
    applied = apply(
        shop, dry_run(shop, "update customers set city = 'York' where id = 5"), backup_dir=backups
    )
    con = sqlite3.connect(shop)
    con.execute("update customers set city = 'Hull' where id = 5")
    con.commit()
    con.close()
    with pytest.raises(UndoRefused, match="changed since"):
        undo(shop, applied.undo)
    assert q(shop, "select city from customers where id = 5") == [("Hull",)]


def test_undo_of_a_change_with_trigger_side_effects_points_to_the_backup(
    shop: Path, backups: Path
) -> None:
    # Undoing a price change fires the audit trigger again, so an exact undo is impossible.
    preview = dry_run(
        shop,
        "update products set price = 13 where id = 1",
        approved_triggers=frozenset({"products_price_audit"}),
    )
    applied = apply(
        shop, preview, backup_dir=backups, approved_triggers=frozenset({"products_price_audit"})
    )
    before = q(shop, "select * from products order by id")
    with pytest.raises(UndoRefused, match="backup"):
        undo(shop, applied.undo)
    assert q(shop, "select * from products order by id") == before  # nothing half-undone


def test_a_schema_change_is_undone_from_its_backup(shop: Path, backups: Path) -> None:
    original = q(shop, "select name from sqlite_master order by name")
    applied = apply(
        shop,
        dry_run(shop, "drop table audit_log"),
        backup_dir=backups,
        typed_confirmation="audit_log",
    )
    assert ("audit_log",) not in q(shop, "select name from sqlite_master")
    undo(shop, applied.undo)
    assert q(shop, "select name from sqlite_master order by name") == original
    assert q(shop, "select count(*) from audit_log") == [(3,)]


def test_undo_from_backup_is_refused_if_anything_changed_since(shop: Path, backups: Path) -> None:
    applied = apply(
        shop,
        dry_run(shop, "drop table audit_log"),
        backup_dir=backups,
        typed_confirmation="audit_log",
    )
    con = sqlite3.connect(shop)
    con.execute("update customers set city = 'Hull' where id = 5")
    con.commit()
    con.close()
    with pytest.raises(UndoRefused, match="changed since"):
        undo(shop, applied.undo)


def test_backups_never_overwrite_each_other(shop: Path, backups: Path) -> None:
    a = apply(
        shop,
        dry_run(shop, "delete from order_items where qty = 6"),
        backup_dir=backups,
        typed_confirmation="order_items",
    )
    b = apply(
        shop,
        dry_run(shop, "delete from audit_log"),
        backup_dir=backups,
        typed_confirmation="audit_log",
    )
    assert a.backup is not None
    assert b.backup is not None
    assert a.backup != b.backup
    assert a.backup.exists()
    assert b.backup.exists()


# --- slice 2.5 review findings --------------------------------------------------------------------


def test_backups_are_private(shop: Path, backups: Path) -> None:
    import stat

    applied = apply(
        shop,
        dry_run(shop, "delete from audit_log"),
        backup_dir=backups,
        typed_confirmation="audit_log",
    )
    assert applied.backup is not None
    assert stat.S_IMODE(applied.backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(backups.stat().st_mode) == 0o700


def test_a_forged_lower_tier_cannot_skip_the_typed_confirmation(shop: Path, backups: Path) -> None:
    import dataclasses

    preview = dry_run(shop, "update products set stock = 0 where stock > 5")  # escalated to 3
    assert preview.tier is Tier.DESTRUCTIVE
    forged = dataclasses.replace(preview, tier=Tier.CHANGE)
    with pytest.raises(WriteRefused, match="type the table name"):
        apply(shop, forged, backup_dir=backups)


def test_a_forged_preview_with_other_changes_is_refused(shop: Path, backups: Path) -> None:
    import dataclasses

    preview = dry_run(shop, "update customers set city = 'York' where id = 5")
    forged = dataclasses.replace(preview, changes=())
    with pytest.raises(DataMoved):
        apply(shop, forged, backup_dir=backups)


def test_undo_from_backup_fails_fast_when_the_database_is_busy(shop: Path, backups: Path) -> None:
    applied = apply(
        shop,
        dry_run(shop, "drop table audit_log"),
        backup_dir=backups,
        typed_confirmation="audit_log",
    )
    reader = sqlite3.connect(shop, isolation_level=None)
    reader.execute("begin")
    reader.execute("select count(*) from customers").fetchall()  # holds a shared lock
    try:
        with pytest.raises(UndoRefused, match="busy"):
            undo(shop, applied.undo)
    finally:
        reader.execute("rollback")
        reader.close()
    undo(shop, applied.undo)  # works once the reader is gone
    assert q(shop, "select count(*) from audit_log") == [(3,)]


def test_a_failed_apply_leaves_no_backup(shop: Path, backups: Path) -> None:
    preview = dry_run(shop, "delete from order_items")
    con = sqlite3.connect(shop)
    con.execute("delete from order_items where qty = 6")
    con.commit()
    con.close()
    with pytest.raises(DataMoved):
        apply(shop, preview, backup_dir=backups, typed_confirmation="order_items")
    assert list(backups.iterdir()) == []


def test_a_rename_is_applied_and_undone_from_its_backup(shop: Path, backups: Path) -> None:
    preview = dry_run(shop, "alter table orders rename to sales")
    applied = apply(shop, preview, backup_dir=backups, typed_confirmation="orders")
    assert applied.schema_changes[0] == "table orders renamed to sales"
    undo(shop, applied.undo)
    assert q(shop, "select count(*) from orders") == [(12,)]


def test_a_schema_undo_without_a_backup_is_refused(shop: Path, backups: Path) -> None:
    import dataclasses

    applied = apply(
        shop,
        dry_run(shop, "drop table audit_log"),
        backup_dir=backups,
        typed_confirmation="audit_log",
    )
    with pytest.raises(UndoRefused, match="no backup"):
        undo(shop, dataclasses.replace(applied.undo, backup=None))


def test_apply_refuses_if_the_table_disappeared_since_the_preview(
    shop: Path, backups: Path
) -> None:
    preview = dry_run(shop, "delete from audit_log where id = 1")
    con = sqlite3.connect(shop)
    con.execute("drop table audit_log")
    con.commit()
    con.close()
    with pytest.raises(WriteRefused, match="unknown table"):
        apply(shop, preview, backup_dir=backups)
    assert list(backups.iterdir()) == []


def test_a_failed_backup_leaves_no_partial_file(
    shop: Path, backups: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Phase 2 review: a partial backup must never be left where a restore could pick it up.
    from nl2sql.executor import sqlite_apply

    real_connect = sqlite3.connect

    class FailingSource:
        def __init__(self, con: sqlite3.Connection) -> None:
            self.con = con

        def backup(self, target: sqlite3.Connection) -> None:
            raise sqlite3.OperationalError("disk full")

        def close(self) -> None:
            self.con.close()

    def fake_connect(database: str, *args: object, **kwargs: object) -> object:
        con = real_connect(database, *args, **kwargs)  # type: ignore[call-overload]
        return FailingSource(con) if "mode=ro" in str(database) else con

    monkeypatch.setattr(sqlite3, "connect", fake_connect)
    with pytest.raises(sqlite3.OperationalError, match="disk full"):
        sqlite_apply._backup(shop, backups)
    assert list(backups.iterdir()) == []


def test_undo_from_backup_restores_autoincrement_counters(shop: Path, backups: Path) -> None:
    # Phase 2 review (LOW): sqlite_sequence was rebuilt from the copied rows, so an id freed
    # by deleting the newest row could be handed out again after the undo.
    con = sqlite3.connect(shop)
    con.execute("create table tickets (id integer primary key autoincrement, note text)")
    con.executemany("insert into tickets (note) values (?)", [("a",), ("b",), ("c",)])
    con.execute("delete from tickets where id = 3")
    con.commit()
    con.close()
    seq = "select seq from sqlite_sequence where name = 'tickets'"
    assert q(shop, seq) == [(3,)]
    applied = apply(
        shop, dry_run(shop, "drop table audit_log"), backup_dir=backups,
        typed_confirmation="audit_log",
    )  # fmt: skip
    undo(shop, applied.undo)
    assert q(shop, seq) == [(3,)]
    assert q(shop, "select count(*) from audit_log") == [(3,)]
