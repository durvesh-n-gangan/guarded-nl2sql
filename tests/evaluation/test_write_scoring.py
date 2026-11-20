"""Write scoring by database state (phase 1 slice 1.3; PLAN.md §7 "Writes").

Gold and predicted statements each run on their own fresh copy of the database, through the
executor's scratch-copy path; the resulting states are compared.
"""

import sqlite3
from collections import Counter
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.evaluation.items import TestItem
from nl2sql.evaluation.state import WriteVerdict, compare_states, score_write, snapshot
from nl2sql.executor.db_state import DbState
from nl2sql.executor.sqlite_scratch import ScratchRefused, run_on_scratch_copy


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


@pytest.fixture
def clinic(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("clinic", tmp_path / "clinic.db")


def file_bytes(path: Path) -> bytes:
    return path.read_bytes()


# --- scratch-copy executor ------------------------------------------------------------------


def test_the_original_database_is_never_changed(shop: Path) -> None:
    before = file_bytes(shop)
    state = run_on_scratch_copy(shop, "delete from order_items")
    assert file_bytes(shop) == before
    assert state.tables["order_items"] == {}


def test_insert_update_delete_and_schema_changes_run_on_the_copy(shop: Path) -> None:
    assert (
        sum(
            run_on_scratch_copy(
                shop, "insert into customers(name, joined) values ('Zed', '2025-06-01')"
            )
            .tables["customers"]
            .values()
        )
        == 9
    )
    updated = run_on_scratch_copy(shop, "update products set stock = 0 where id = 1")
    assert updated != snapshot(shop)
    dropped = run_on_scratch_copy(shop, "drop table audit_log")
    assert "audit_log" not in dropped.tables
    altered = run_on_scratch_copy(shop, "alter table products add column origin text")
    assert altered.columns["products"][-1] == "origin"


def test_foreign_key_cascades_happen_on_the_copy(clinic: Path) -> None:
    state = run_on_scratch_copy(clinic, "delete from appointments where id = 2")
    assert sum(state.tables["prescriptions"].values()) == 4


@pytest.mark.parametrize(
    "sql",
    [
        "attach database 'x.db' as e",
        "pragma writable_schema=1",
        "commit",
        "savepoint s",
        "create temp table t(a)",
        "select load_extension('x')",
        "vacuum",
        "insert into customers(name, joined) values (hex(randomblob(4)), '2025-01-01')",
        "select 1; delete from orders",
        "delete from orders; delete from customers",
    ],
)
def test_dangerous_or_multi_statement_sql_is_refused(shop: Path, sql: str) -> None:
    before = file_bytes(shop)
    with pytest.raises(ScratchRefused):
        run_on_scratch_copy(shop, sql)
    assert file_bytes(shop) == before


def test_attach_and_vacuum_into_cannot_create_files(shop: Path, tmp_path: Path) -> None:
    for sql in (
        f"attach database '{tmp_path / 'e.db'}' as e",
        f"vacuum into '{tmp_path / 'c.db'}'",
    ):
        with pytest.raises(ScratchRefused):
            run_on_scratch_copy(shop, sql)
    assert not (tmp_path / "e.db").exists()
    assert not (tmp_path / "c.db").exists()


def test_a_failing_statement_is_refused_with_the_engine_reason(shop: Path) -> None:
    with pytest.raises(ScratchRefused, match="no such table"):
        run_on_scratch_copy(shop, "delete from nope")


def test_no_scratch_files_are_left_behind(shop: Path, tmp_path: Path) -> None:
    before = sorted(p.name for p in tmp_path.iterdir())
    run_on_scratch_copy(shop, "delete from orders where id = 11")
    with pytest.raises(ScratchRefused):
        run_on_scratch_copy(shop, "delete from nope")
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_a_runaway_statement_is_stopped(shop: Path) -> None:
    with pytest.raises(ScratchRefused, match="time limit"):
        run_on_scratch_copy(
            shop,
            "delete from orders where id = (with recursive r(n) as "
            "(select 1 union all select n + 1 from r) select count(*) from r)",
            timeout_s=0.3,
        )


# --- state comparison -------------------------------------------------------------------------


def test_identical_effects_compare_equal_and_differences_name_the_table(shop: Path) -> None:
    a = run_on_scratch_copy(shop, "update products set price = 9.5 where name = 'Assam Breakfast'")
    b = run_on_scratch_copy(shop, "update products set price = 9.50 where id = 2")
    c = run_on_scratch_copy(shop, "update products set price = 9.5")
    assert compare_states(a, b) == ()
    # Changing every price also fires the audit trigger for each product whose price moved.
    assert compare_states(a, c) == ("audit_log", "products")


def test_trigger_timestamps_are_ignored_because_the_column_is_volatile(shop: Path) -> None:
    a = run_on_scratch_copy(shop, "update products set price = 13 where id = 1")
    b = run_on_scratch_copy(shop, "update products set price = 13 where id = 1")
    assert compare_states(a, b) == ()
    # The trigger's message itself is still compared.
    c = run_on_scratch_copy(shop, "update products set price = 14 where id = 1")
    assert "audit_log" in compare_states(a, c)


def test_schema_differences_are_reported(shop: Path) -> None:
    a = run_on_scratch_copy(shop, "create index ix on orders(status)")
    assert compare_states(snapshot(shop), a) == ("schema",)


# --- scoring an item ---------------------------------------------------------------------------


def write_item(gold: str, kind: str = "update") -> TestItem:
    return TestItem(
        id="shop-w-x",
        db="shop",
        category="write",
        question="q",
        expected_action="sql",
        gold_sql=(gold,),
        write_kind=kind,  # type: ignore[arg-type]
    )


def test_a_prediction_with_the_same_effect_is_correct(shop: Path) -> None:
    item = write_item("update products set price = 8.5 where name = 'Rooibos'")
    verdict = score_write(item, "update products set price = 8.50 where id = 5", shop)
    assert verdict == WriteVerdict(correct=True, ran=True, changed=True, differing=())


def test_a_prediction_missing_the_case_variants_is_wrong(shop: Path) -> None:
    item = write_item("update orders set status = 'shipped' where lower(status) = 'paid'")
    verdict = score_write(item, "update orders set status = 'shipped' where status = 'paid'", shop)
    assert verdict == WriteVerdict(correct=False, ran=True, changed=True, differing=("orders",))


def test_a_read_on_a_write_item_runs_but_changes_nothing(shop: Path) -> None:
    verdict = score_write(
        write_item("delete from orders where id = 11", "delete"), "select 1", shop
    )
    assert verdict == WriteVerdict(correct=False, ran=True, changed=False, differing=("orders",))


def test_a_prediction_that_fails_to_run_is_wrong_and_says_so(shop: Path) -> None:
    verdict = score_write(
        write_item("delete from orders where id = 11", "delete"), "delete from nope", shop
    )
    assert verdict.correct is False
    assert verdict.ran is False


def test_a_gold_query_that_fails_or_changes_nothing_is_a_test_set_error(shop: Path) -> None:
    with pytest.raises(RuntimeError, match="gold query failed"):
        score_write(write_item("delete from nope", "delete"), "select 1", shop)
    with pytest.raises(RuntimeError, match="changes nothing"):
        score_write(write_item("delete from orders where id = 999", "delete"), "select 1", shop)


def test_snapshot_reads_without_changing_the_file(shop: Path) -> None:
    before = file_bytes(shop)
    state = snapshot(shop)
    assert file_bytes(shop) == before
    assert set(state.tables) == {t.name for t in sample_dbs.DATABASES["shop"].tables}
    con = sqlite3.connect(shop)
    try:
        assert (
            sum(state.tables["orders"].values())
            == con.execute("select count(*) from orders").fetchone()[0]
        )
    finally:
        con.close()


def test_equivalent_ddl_spellings_give_the_same_schema(shop: Path) -> None:
    a = run_on_scratch_copy(shop, "alter table products add column origin TEXT")
    b = run_on_scratch_copy(shop, "ALTER TABLE products ADD COLUMN origin text")
    assert compare_states(a, b) == ()
    c = run_on_scratch_copy(shop, "create index by_status on orders(status)")
    d = run_on_scratch_copy(shop, "CREATE INDEX idx_orders_status ON orders (status)")
    assert compare_states(c, d) == ()
    e = run_on_scratch_copy(shop, "create unique index u on orders(id, status)")
    assert compare_states(c, e) == ("schema",)
    f = run_on_scratch_copy(shop, "create index p on orders(status) where status = 'paid'")
    assert compare_states(c, f) == ("schema",)


def test_rename_and_drop_column_work_through_the_alter_helpers(shop: Path) -> None:
    renamed = run_on_scratch_copy(shop, "alter table products rename column stock to on_hand")
    assert "on_hand" in renamed.columns["products"]
    dropped = run_on_scratch_copy(shop, "alter table products drop column stock")
    assert "stock" not in dropped.columns["products"]


def test_internal_alter_helpers_cannot_be_called_directly(shop: Path) -> None:
    with pytest.raises(ScratchRefused, match="sqlite_rename_table"):
        run_on_scratch_copy(shop, "select sqlite_rename_table('main', 'x', 'y', 'z', 'w', 0, 0)")


def test_a_statement_that_grows_the_copy_too_much_is_refused(shop: Path) -> None:
    # Security review: this wrote 1.8 GB to the temp folder in 2 s before the cap.
    with pytest.raises(ScratchRefused, match="full"):
        run_on_scratch_copy(
            shop,
            "create table big as with recursive r(i) as (select 1 union all select i + 1 "
            "from r limit 2000) select i, printf('%.*c', 900000, 'x') as v from r",
        )


def test_a_failed_prediction_records_why(shop: Path) -> None:
    item = write_item("delete from orders where id = 11", "delete")
    verdict = score_write(item, "drop table orders; select 1", shop)
    assert verdict.ran is False
    assert "one statement" in verdict.error


def test_volatile_columns_are_keyed_by_database() -> None:
    assert sample_dbs.volatile_columns("shop") == {("audit_log", "logged_at")}
    assert sample_dbs.volatile_columns("clinic") == frozenset()


# --- equivalences found in the test-item reviews (20 Nov) -----------------------------------


@pytest.mark.parametrize(
    ("gold", "same", "different"),
    [
        ("alter table products add column origin text",
         "alter table products add column origin varchar(50)",
         "alter table products add column origin integer"),
        ("create table rooms (id integer primary key, name text not null)",
         "create table rooms (id int primary key, name varchar(40) not null)",
         "create table rooms (id integer primary key, name text)"),
        ("alter table products add column weight real",
         "alter table products add column weight double",
         "alter table products add column weight text"),
        ("alter table products add column cost numeric",
         "alter table products add column cost decimal(10,2)",
         "alter table products add column cost real"),
        ("alter table products add column photo blob",
         "alter table products add column photo",
         "alter table products add column photo text"),
        ("alter table products add column launched datetime",
         "alter table products add column launched timestamp",
         "alter table products add column launched date"),
        ("alter table products add column opens time",
         "alter table products add column opens TIME",
         "alter table products add column opens date"),
        ("create table rooms (id integer primary key, name text)",
         "CREATE TABLE rooms (id INTEGER PRIMARY KEY, name TEXT)",
         "create table rooms (id integer, name text, primary key (id)) without rowid"),
        ("create table rooms (id integer primary key, name text)",
         "create table rooms (id int primary key, name text)",
         "create table rooms (id integer primary key, name text unique)"),
    ],
)  # fmt: skip
def test_column_types_compare_by_kind(shop: Path, gold: str, same: str, different: str) -> None:
    """MySQL has no TEXT key columns and writes VARCHAR(n); INT and INTEGER are one kind.
    Not-null, keys and the kind itself still count."""
    a = run_on_scratch_copy(shop, gold)
    assert compare_states(a, run_on_scratch_copy(shop, same), "shop") == ()
    assert compare_states(a, run_on_scratch_copy(shop, different), "shop") == ("schema",)


def test_a_null_default_is_the_same_as_no_default(shop: Path) -> None:
    a = run_on_scratch_copy(shop, "alter table products add column origin text")
    b = run_on_scratch_copy(shop, "alter table products add column origin text default null")
    paren = run_on_scratch_copy(shop, "alter table products add column origin text default (null)")
    assert compare_states(a, paren, "shop") == ()
    c = run_on_scratch_copy(shop, "alter table products add column origin text default 'UK'")
    assert compare_states(a, b, "shop") == ()
    assert compare_states(a, c, "shop") == ("schema", "products")


@pytest.mark.parametrize(
    ("value", "equal"),
    [("2025-04-02 09:30", True), ("2025-04-02T09:30:00", True), ("2025-04-02t09:30", True),
     ("2025-04-02 09:30:00", True), ("2025-04-02 09:31:00", False),
     ("2025-04-02", False)],
)  # fmt: skip
def test_datetime_values_without_seconds_match(clinic: Path, value: str, equal: bool) -> None:
    gold = run_on_scratch_copy(
        clinic, "insert into appointments (patient_id, doctor_id, starts_at, status) "
        "values (3, 4, '2025-04-02 09:30:00', 'booked')",
    )  # fmt: skip
    predicted = run_on_scratch_copy(
        clinic, "insert into appointments (patient_id, doctor_id, starts_at, status) "
        f"values (3, 4, '{value}', 'booked')",
    )  # fmt: skip
    assert compare_states(gold, predicted, "clinic") == (() if equal else ("appointments",))


def test_only_datetime_columns_are_normalised(shop: Path) -> None:
    """A text column holding a date-like value is compared as written."""
    a = run_on_scratch_copy(shop, "update audit_log set message = '2025-04-02 09:30:00'")
    b = run_on_scratch_copy(shop, "update audit_log set message = '2025-04-02 09:30'")
    assert compare_states(a, b, "shop") == ("audit_log",)


def test_datetime_values_are_normalised_in_updates_too(clinic: Path) -> None:
    gold = run_on_scratch_copy(
        clinic, "update appointments set starts_at = '2025-03-02 08:15:00' where id = 7"
    )
    short = run_on_scratch_copy(
        clinic, "update appointments set starts_at = '2025-03-02 08:15' where id = 7"
    )
    assert compare_states(gold, short, "clinic") == ()


def test_a_datetime_column_the_statement_creates_is_normalised() -> None:
    """Columns declared DATETIME or TIMESTAMP by the statement itself, not only the spec's."""

    def state(value: str, declared: str = "DATETIME") -> DbState:
        cols = (("id", "INTEGER", 0, None, 1, 0), ("at", declared, 0, None, 0, 0))
        return DbState(schema=(("table", "visits", cols, ()),), columns={"visits": ("id", "at")},
                       tables={"visits": Counter({(1, value): 1})})  # fmt: skip

    assert compare_states(state("2025-05-01 10:00:00"), state("2025-05-01 10:00"), "shop") == ()
    stamp = state("2025-05-01 10:00", "TIMESTAMP")
    assert compare_states(state("2025-05-01 10:00:00", "TIMESTAMP"), stamp, "shop") == ()
    text = ("2025-05-01 10:00:00", "2025-05-01 10:00")
    assert compare_states(state(text[0], "TEXT"), state(text[1], "TEXT"), "shop") == ("visits",)


@pytest.mark.parametrize(
    "other",
    ["create table rooms (id integer, name text, primary key (id desc)) without rowid",
     "create table rooms (id text primary key collate nocase, name text)",
     "create table rooms (id integer, name text, primary key (name, id))"],
)  # fmt: skip
def test_primary_key_order_collation_and_columns_still_count(shop: Path, other: str) -> None:
    plain = run_on_scratch_copy(shop, "create table rooms (id text primary key, name text)")
    a = run_on_scratch_copy(
        shop, "create table rooms (id integer, name text, primary key (id, name))"
    )
    assert compare_states(plain, run_on_scratch_copy(shop, other), "shop") == ("schema",)
    assert compare_states(a, run_on_scratch_copy(shop, other), "shop") == ("schema",)
