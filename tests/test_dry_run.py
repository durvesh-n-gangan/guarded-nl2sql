"""Dry run with change capture (phase 2 slice 2.4; PLAN.md §4.5 "Writes").

The statement runs inside a transaction that is always rolled back; temporary logging
triggers record every row change (including cascades and approved triggers); schema changes
are compared structurally; row counts are cross-checked against the log.
"""

import sqlite3
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.executor import sqlite_write
from nl2sql.executor.sqlite_write import RowChange, WriteRefused, dry_run
from nl2sql.executor.tiers import DeleteBudget, Tier


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


@pytest.fixture
def clinic(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("clinic", tmp_path / "clinic.db")


def unchanged(path: Path, before: bytes) -> bool:
    return path.read_bytes() == before


def test_an_update_shows_old_and_new_values_and_changes_nothing(shop: Path) -> None:
    before = shop.read_bytes()
    result = dry_run(shop, "update customers set city = 'York' where id = 5")
    assert result.tier is Tier.CHANGE
    (change,) = result.changes
    assert isinstance(change, RowChange)
    assert (change.table, change.op, change.columns, change.old, change.new) == (
        "customers",
        "U",
        ("id", "name", "email", "city", "joined"),
        ("5", "'Omar Haddad'", "NULL", "NULL", "'2024-02-29'"),
        ("5", "'Omar Haddad'", "NULL", "'York'", "'2024-02-29'"),
    )
    assert result.schema_changes == ()
    assert unchanged(shop, before)


def test_an_insert_is_tier_one_and_shows_the_new_row(shop: Path) -> None:
    result = dry_run(
        shop, "insert into customers (name, joined) values ('Priya Shah', '2025-06-01')"
    )
    assert result.tier is Tier.ADD
    (change,) = result.changes
    assert (change.table, change.op, change.old) == ("customers", "I", None)
    assert change.new == ("9", "'Priya Shah'", "NULL", "NULL", "'2025-06-01'")


def test_a_no_op_update_records_no_change(shop: Path) -> None:
    result = dry_run(shop, "update customers set city = city where id = 1")
    assert result.changes == ()


def test_a_cascade_is_captured_and_its_table_reported(clinic: Path) -> None:
    result = dry_run(clinic, "delete from appointments where id = 2")
    tables = sorted({c.table for c in result.changes})
    assert tables == ["appointments", "prescriptions"]
    assert sum(c.op == "D" and c.table == "prescriptions" for c in result.changes) == 2
    assert result.cascade_tables == frozenset({"prescriptions"})


def test_an_unapproved_trigger_stops_the_dry_run_and_names_itself(shop: Path) -> None:
    with pytest.raises(WriteRefused, match="products_price_audit"):
        dry_run(shop, "update products set price = 13 where id = 1")


def test_an_approved_trigger_runs_and_its_writes_are_shown(shop: Path) -> None:
    result = dry_run(
        shop,
        "update products set price = 13 where id = 1",
        approved_triggers=frozenset({"products_price_audit"}),
    )
    assert sorted(c.table for c in result.changes) == ["audit_log", "products"]
    assert result.triggers == frozenset({"products_price_audit"})


def test_bulk_and_large_changes_are_escalated(shop: Path) -> None:
    # 9 products, 7 with stock above 5: more than half the table.
    result = dry_run(shop, "update products set stock = 0 where stock > 5")
    assert len(result.changes) == 7
    assert result.tier is Tier.DESTRUCTIVE
    small = dry_run(shop, "update products set stock = 0 where id = 9")
    assert small.tier is Tier.CHANGE


def test_the_session_delete_budget_escalates_deletes(shop: Path) -> None:
    budget = DeleteBudget()
    budget.record(20)
    result = dry_run(shop, "delete from orders where id = 11", budget=budget)
    assert result.tier is Tier.DESTRUCTIVE


def test_drop_table_shows_the_schema_change_and_the_rows_lost(shop: Path) -> None:
    before = shop.read_bytes()
    result = dry_run(shop, "drop table audit_log")
    assert result.tier is Tier.DESTRUCTIVE
    assert result.schema_changes == ("table audit_log dropped",)
    assert result.rows_lost == {"audit_log": 3}
    assert unchanged(shop, before)


def test_alter_and_create_show_schema_changes(shop: Path) -> None:
    added = dry_run(shop, "alter table products add column origin text")
    assert added.schema_changes == ("table products changed",)
    created = dry_run(shop, "create table notes (id integer primary key, body text)")
    assert created.schema_changes == ("table notes created",)
    index = dry_run(shop, "create index by_city on customers (city)")
    assert index.schema_changes == ("index on customers created",)


def test_a_read_is_sent_to_the_read_path(shop: Path) -> None:
    with pytest.raises(WriteRefused, match="read path"):
        dry_run(shop, "select * from customers")


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        (
            "insert or replace into customers (id, name, joined) values (1, 'x', '2025-01-01')",
            "OR REPLACE",
        ),
        ("delete from nope", "unknown table"),
        ("delete from orders; delete from customers", "one statement"),
    ],
)
def test_the_gate_runs_first(shop: Path, sql: str, reason: str) -> None:
    with pytest.raises(WriteRefused, match=reason):
        dry_run(shop, sql)


def test_a_foreign_key_violation_is_reported_and_nothing_changes(shop: Path) -> None:
    before = shop.read_bytes()
    with pytest.raises(WriteRefused, match="FOREIGN KEY"):
        dry_run(shop, "delete from orders where id = 1")  # order 1 has order lines
    assert unchanged(shop, before)


def test_unrecorded_changes_are_caught_by_the_row_count_cross_check(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate a change the loggers cannot see (as INSERT OR REPLACE would cause) by not
    # installing the logger for the target table.
    real = sqlite_write._install_loggers

    def without_customers(con: sqlite3.Connection, tables: frozenset[str]) -> frozenset[str]:
        result: frozenset[str] = real(con, tables - {"customers"})
        return result

    monkeypatch.setattr(sqlite_write, "_install_loggers", without_customers)
    with pytest.raises(WriteRefused, match="not fully recorded"):
        dry_run(shop, "delete from customers where id = 7")


def test_a_runaway_write_is_stopped(shop: Path) -> None:
    with pytest.raises(WriteRefused, match="time limit"):
        dry_run(
            shop,
            "delete from orders where id = (with recursive r(n) as (select 1 union all "
            "select n + 1 from r) select count(*) from r)",
            timeout_s=0.3,
        )


# --- slice 2.4 review findings --------------------------------------------------------------------


def test_an_update_to_text_with_an_embedded_nul_is_logged(shop: Path) -> None:
    con = sqlite3.connect(shop)
    con.execute("update customers set city = cast(x'610062' as text) where id = 1")  # 'a\0b'
    con.commit()
    con.close()
    result = dry_run(shop, "update customers set city = cast(x'610063' as text) where id = 1")
    (change,) = result.changes
    assert change.old_exact is not None
    assert change.new_exact is not None
    assert change.old_exact[3] == "text:610062"
    assert change.new_exact[3] == "text:610063"


def test_exact_values_record_type_and_bytes(shop: Path) -> None:
    result = dry_run(shop, "update products set stock = 41 where id = 1")
    (change,) = result.changes
    assert change.old_exact is not None
    assert change.new_exact is not None
    assert change.new_exact[4] == "integer:" + b"41".hex().upper()


def test_create_table_as_select_reports_the_rows_it_creates(shop: Path) -> None:
    result = dry_run(shop, "create table archive as select * from customers")
    assert result.schema_changes == ("table archive created",)
    assert result.rows_created == {"archive": 8}


def test_a_rename_is_reported_as_a_rename_and_loses_no_rows(shop: Path) -> None:
    result = dry_run(shop, "alter table audit_log rename to price_log")
    # The price trigger inserts into audit_log, so SQLite rewrites it too; the user is told.
    assert result.schema_changes == (
        "table audit_log renamed to price_log",
        "trigger products_price_audit changed",
    )
    assert result.rows_lost == {}


def test_internal_logger_names_never_reach_the_user(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(con: sqlite3.Connection, tables: frozenset[str]) -> frozenset[str]:
        con.execute("create temp table _chg (seq integer primary key)")  # wrong shape
        con.execute(
            "create temp trigger _nl2sql_log_d_0 after delete on main.orders "
            "begin insert into _chg (nope) values (1); end"
        )
        return frozenset({"_nl2sql_log_d_0"})

    monkeypatch.setattr(sqlite_write, "_install_loggers", broken)
    with pytest.raises(WriteRefused) as info:
        dry_run(shop, "delete from orders where id = 11")
    assert "_nl2sql_log" not in str(info.value)


def test_a_missing_database_does_not_reveal_its_path(tmp_path: Path) -> None:
    with pytest.raises(WriteRefused, match="^database not found$"):
        dry_run(tmp_path / "secret-folder" / "x.db", "delete from t")


def test_a_key_delete_that_cascades_into_many_rows_is_destructive(clinic: Path) -> None:
    # Phase 2 review (HIGH): a one-row delete cascading into 30 child rows stayed tier 2.
    con = sqlite3.connect(clinic)  # fixture setup on the test's own copy
    con.executemany(
        "insert into prescriptions (appointment_id, drug, dose_mg) values (1, ?, 1)",
        [(f"d{n}",) for n in range(30)],
    )
    con.commit()
    con.close()
    result = dry_run(clinic, "delete from appointments where id = 1")
    assert result.static_tier is Tier.CHANGE
    assert result.tier is Tier.DESTRUCTIVE


def test_a_small_cascade_stays_tier_two(clinic: Path) -> None:
    assert dry_run(clinic, "delete from appointments where id = 2").tier is Tier.CHANGE


def test_the_refusal_reason_is_the_denial_only_for_an_authorization_error() -> None:
    # Phase 2 review (LOW): any engine error was reported as the first authorizer denial.
    import sqlite3 as s

    from nl2sql.executor.sqlite_auth import refusal_reason as _refusal_reason

    denied = ["reading main.secret is not allowed"]
    assert _refusal_reason(denied, s.DatabaseError("not authorized")) == denied[0]
    assert (
        _refusal_reason(denied, s.DatabaseError("access to main.secret.x is prohibited"))
        == (denied[0])
    )
    assert _refusal_reason(denied, s.IntegrityError("UNIQUE constraint failed: t.id")) == (
        "UNIQUE constraint failed: t.id"
    )
    assert _refusal_reason([], s.DatabaseError("not authorized")) == "not authorized"
