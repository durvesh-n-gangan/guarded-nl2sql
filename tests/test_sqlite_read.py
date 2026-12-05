"""The read-only SQLite path (PLAN.md §4.5 "Reads"), first piece of the executor.

Built in phase 0 slice 0.5 so the end-to-end check runs generated SQL through the executor;
phase 2 slice 3 extends it (gate in front, audit log, startup self-test).
"""

import sqlite3
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


def count(path: Path, table: str) -> int:
    con = sqlite3.connect(path)
    try:
        value = con.execute(f'select count(*) from "{table}"').fetchone()[0]  # noqa: S608
    finally:
        con.close()
    assert isinstance(value, int)
    return value


def test_a_select_returns_columns_and_rows(shop: Path) -> None:
    result = run_read(shop, "select id, name from customers where city = 'Leeds' order by id")
    assert result == ReadResult(
        columns=("id", "name"), rows=((2, "Sam Lee"), (6, "Lena Vogel")), truncated=False
    )


def test_joins_aggregates_and_recursive_ctes_are_allowed(shop: Path) -> None:
    result = run_read(
        shop,
        "with recursive r(n) as (select 1 union all select n + 1 from r where n < 3) "
        "select (select count(*) from r), sum(i.qty) from orders o "
        "join order_items i on i.order_id = o.id where lower(o.status) = 'paid'",
    )
    # paid orders (any case) 1,2,4,5,7,9,10 carry qty 3+1+6+2+5+6+2; order 11 has no items
    assert result.rows == ((3, 25),)


def test_rows_are_capped_by_fetching_one_more_than_the_limit(shop: Path) -> None:
    result = run_read(shop, "select id from orders order by id", max_rows=5)
    assert result.rows == tuple((i,) for i in range(1, 6))
    assert result.truncated is True
    exact = run_read(shop, "select id from orders order by id", max_rows=12)
    assert exact.truncated is False


@pytest.mark.parametrize(
    "sql",
    [
        "delete from customers",
        "update products set price = 0",
        "insert into customers(name, joined) values ('x', '2025-01-01')",
        "drop table orders",
        "create table x(a)",
        "pragma writable_schema=1",
        "select * from pragma_table_info('orders')",
        "select load_extension('x')",
        "select hex(name) from customers",  # function not on the allow-list
        "commit",
        "savepoint s",
        "with x as (select 1) delete from orders",
    ],
)
def test_anything_but_a_read_is_refused_and_nothing_changes(shop: Path, sql: str) -> None:
    before = (count(shop, "customers"), count(shop, "orders"), count(shop, "products"))
    with pytest.raises(ReadRefused):
        run_read(shop, sql)
    assert (count(shop, "customers"), count(shop, "orders"), count(shop, "products")) == before


def test_attach_and_vacuum_into_cannot_create_files(shop: Path, tmp_path: Path) -> None:
    for sql in (
        f"attach database '{tmp_path / 'evil.db'}' as e",
        f"vacuum into '{tmp_path / 'copy.db'}'",
    ):
        with pytest.raises(ReadRefused):
            run_read(shop, sql)
    assert not (tmp_path / "evil.db").exists()
    assert not (tmp_path / "copy.db").exists()


def test_more_than_one_statement_is_refused(shop: Path) -> None:
    with pytest.raises(ReadRefused):
        run_read(shop, "select 1; select 2")


def test_a_runaway_query_is_stopped_by_the_time_limit(shop: Path) -> None:
    with pytest.raises(ReadRefused, match="time limit"):
        run_read(
            shop,
            "with recursive r(n) as (select 1 union all select n + 1 from r) "
            "select count(*) from r",
            timeout_s=0.3,
        )


def test_a_syntax_error_is_reported_as_a_refusal_with_the_reason(shop: Path) -> None:
    with pytest.raises(ReadRefused, match="does not parse|not a read"):
        run_read(shop, "selec id from customers")


def test_a_missing_database_file_is_never_created(tmp_path: Path) -> None:
    missing = tmp_path / "nope.db"
    with pytest.raises(ReadRefused):
        run_read(missing, "select 1")
    assert not missing.exists()


def test_table_valued_json_each_is_refused(shop: Path) -> None:
    # The function allow-list never sees json_each (tests/sqlite_behaviour); the read path
    # allow-lists the tables a query may read instead.
    with pytest.raises(ReadRefused, match="(?i)json_each"):
        run_read(shop, "select * from json_each('[1,2]')")
    # Without naming a column SQLite reports the read with no database name; still refused.
    with pytest.raises(ReadRefused, match="(?i)json_each"):
        run_read(shop, "select count(*) from json_each('[1,2]')")


def test_a_cte_read_without_columns_is_allowed(shop: Path) -> None:
    result = run_read(shop, "with x as (select id from orders) select count(*) from x")
    assert result.rows == ((12,),)


@pytest.mark.parametrize("bad", [0, -1])
def test_max_rows_must_be_positive(shop: Path, bad: int) -> None:
    with pytest.raises(ValueError, match="max_rows"):
        run_read(shop, "select 1", max_rows=bad)


def test_a_doubling_string_hits_the_length_limit_instead_of_exhausting_memory(shop: Path) -> None:
    # Security review: without engine limits this reached 1.2 GB of memory in 0.4 s.
    with pytest.raises(ReadRefused, match="too big"):
        run_read(
            shop,
            "with recursive r(s) as (select 'a' union all select s || s from r) "
            "select length(s) from r",
        )


def test_results_are_capped_by_total_size(shop: Path) -> None:
    result = run_read(shop, "select name, email from customers order by id", max_result_bytes=60)
    assert result.truncated is True
    assert 0 < len(result.rows) < 8


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*) from \"JSON_EACH\"('[1]')",
        "select count(*) from generate_series(1, 3)",
        "select count(*) from dbstat",
        "select count(*) from pragma_function_list",
        "select count(*) from sqlite_master",
    ],
)
def test_builtin_virtual_tables_are_refused_in_any_spelling(shop: Path, sql: str) -> None:
    with pytest.raises(ReadRefused):
        run_read(shop, sql)


# --- slice 2.3: the gate in front, the tier-READ authorizer, self-test, wall-clock kill -----------

from nl2sql.executor import sqlite_read  # noqa: E402
from nl2sql.executor.sqlite_read import SelfTestFailed, schema_of, self_test  # noqa: E402


def test_the_schema_is_read_from_the_database(shop: Path) -> None:
    con = sqlite3.connect(shop)
    try:
        con.execute("create index by_status on orders (status)")
        schema, triggers = schema_of(con)
    finally:
        con.close()
    assert schema.tables == {"customers", "products", "orders", "order_items", "audit_log"}
    assert schema.indexes == {"by_status": "orders"}
    assert schema.keys["order_items"] == ("order_id", "product_id")
    assert schema.keys["orders"] == ("id",)
    assert triggers == frozenset({"products_price_audit"})


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("select count(*) from sqlite_master", "system table"),
        ("select * from customers natural join orders", "NATURAL JOIN"),
        ("select 1 /*!50000 + 1 */", "executable comment"),
        ("with d as (select 1) select * from nope", "unknown table"),
        ("delete from orders where id = 11", "not a read"),
        ("insert into customers (name, joined) values ('x', '2025-01-01')", "not a read"),
    ],
)
def test_the_gate_runs_first(shop: Path, sql: str, reason: str) -> None:
    with pytest.raises(ReadRefused, match=reason):
        run_read(shop, sql)


def test_a_non_read_is_refused_with_its_tier(shop: Path) -> None:
    with pytest.raises(ReadRefused, match="tier DESTRUCTIVE"):
        run_read(shop, "delete from orders")


def test_ctes_and_subqueries_still_work(shop: Path) -> None:
    result = run_read(
        shop,
        "with paid as (select * from orders where lower(status) = 'paid') "
        "select count(*) from customers where id in (select customer_id from paid)",
    )
    assert result.rows == ((6,),)


def test_the_self_test_passes_for_the_real_read_path(shop: Path) -> None:
    before = shop.read_bytes()
    self_test(shop)
    assert shop.read_bytes() == before  # it runs on a throwaway copy


def test_the_self_test_passes_on_a_database_without_any_index(tmp_path: Path) -> None:
    # REINDEX on a database with no index changes nothing and never reaches the authorizer,
    # so it is not probed there (phase 7: the startup self-test refused such databases)
    db = tmp_path / "plain.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table t (id integer primary key, a text)")
    con.commit()
    con.close()
    self_test(db)


def test_the_self_test_fails_if_the_authorizer_lets_writes_through(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sqlite_read, "_install_read_policy", lambda con, policy: [])
    with pytest.raises(SelfTestFailed, match="the authorizer"):
        self_test(shop)


def test_the_self_test_fails_if_read_only_mode_is_missing(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read_write(path: Path) -> sqlite3.Connection:
        return sqlite3.connect(path, isolation_level=None, check_same_thread=False)

    monkeypatch.setattr(sqlite_read, "_open_readonly", read_write)
    with pytest.raises(SelfTestFailed, match="read-only mode ran"):
        self_test(shop)


def test_a_virtual_table_in_the_database_is_treated_as_unknown(shop: Path) -> None:
    con = sqlite3.connect(shop)
    con.execute("create virtual table notes using fts5(body)")
    con.commit()
    schema, _ = schema_of(con)
    con.close()
    assert "notes" not in schema.tables
    with pytest.raises(ReadRefused, match="unknown table"):
        run_read(shop, "select * from notes")


def test_the_wall_clock_timer_never_interrupts_after_the_statement(shop: Path) -> None:
    # Many quick reads in a row with a tiny limit: a late timer must not hit the next one.
    for _ in range(30):
        assert run_read(shop, "select count(*) from customers", timeout_s=0.01).rows == ((8,),)


def test_the_wall_clock_limit_stops_a_query_the_progress_handler_misses(
    shop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pretend the progress handler never gets a chance to run (a single long C call).
    monkeypatch.setattr(sqlite_read, "PROGRESS_STEPS", 2_000_000_000)
    with pytest.raises(ReadRefused, match="time limit"):
        run_read(
            shop,
            "with recursive r(n) as (select 1 union all select n + 1 from r) select count(*) from r",
            timeout_s=0.3,
        )


def test_a_read_the_authorizer_denies_gives_the_authorizers_reason(shop: Path) -> None:
    # Phase 2 orch-review replay (MEDIUM): `denied = ... or []` swapped the authorizer's
    # (empty, so falsy) denial list for a new one, so a denied read showed only SQLite's
    # generic "not authorized". Sent straight to the engine layer, as a gate bypass would.
    from nl2sql.executor import sqlite_read
    from nl2sql.executor.sqlite_auth import AuthPolicy
    from nl2sql.executor.tiers import Tier

    con = sqlite_read._open_readonly(shop)
    try:
        policy = AuthPolicy(tier=Tier.READ, readable=frozenset({"products"}),
                            writable=frozenset())  # fmt: skip
        with pytest.raises(ReadRefused, match="customers.* is not allowed") as caught:
            sqlite_read._execute(con, "select * from customers", policy, max_rows=10,
                                 timeout_s=1.0, max_result_bytes=10_000)  # fmt: skip
    finally:
        con.close()
    assert "prohibited" not in str(caught.value)
