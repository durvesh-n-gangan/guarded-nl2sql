"""Per-tier SQLite authorizer (phase 2 slice 2.2; PLAN.md §4.5 "Engine-level allow-list").

Every case runs a real statement on a fresh sample database, under the authorizer, inside a
transaction that is always rolled back. The authorizer is installed after the executor's own
BEGIN and removed before its ROLLBACK (slice 0.2: a user COMMIT otherwise ends the dry run).
"""

import sqlite3
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.executor.sqlite_auth import AuthPolicy, foreign_key_neighbours, policy_for, triggers_of
from nl2sql.executor.tiers import Tier
from nl2sql.gate import Schema, check


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


@pytest.fixture
def clinic(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("clinic", tmp_path / "clinic.db")


def schema_of(name: str) -> Schema:
    spec = sample_dbs.DATABASES[name]
    return Schema(
        tables=frozenset(t.name for t in spec.tables),
        keys={t.name: t.primary_key for t in spec.tables},
    )


def attempt(db: Path, policy: AuthPolicy, sql: str) -> tuple[bool, list[str], int]:
    """(allowed, denial reasons, rows changed) for ``sql`` under ``policy``; always rolled back."""
    con = sqlite3.connect(db, isolation_level=None)
    try:
        con.execute("pragma foreign_keys=on")
        con.execute("begin")
        authorizer = policy.authorizer()
        con.set_authorizer(authorizer)
        before = con.total_changes
        try:
            con.execute(sql)
            ok = True
        except sqlite3.DatabaseError:
            ok = False
        changed = con.total_changes - before
        con.set_authorizer(None)
        con.execute("rollback")
    finally:
        con.close()
    return ok, authorizer.denied, changed


DB_FILES: dict[str, Path] = {}


def neighbours(db_name: str, tables: frozenset[str]) -> frozenset[str]:
    con = sqlite3.connect(DB_FILES[db_name])
    try:
        return foreign_key_neighbours(con, tables)
    finally:
        con.close()


@pytest.fixture(autouse=True)
def _remember_dbs(tmp_path: Path) -> None:
    for name in ("shop", "clinic"):
        DB_FILES[name] = sample_dbs.build_sqlite(name, tmp_path / f"spec-{name}.db")


def gated(db_name: str, sql: str, tier: Tier | None = None, **extra: object) -> AuthPolicy:
    decision = check(sql, schema_of(db_name))
    readable = neighbours(db_name, decision.tables_written)
    con = sqlite3.connect(DB_FILES[db_name])
    try:
        known = triggers_of(con)
    finally:
        con.close()
    return policy_for(decision, tier, extra_readable=readable, known_triggers=known, **extra)  # type: ignore[arg-type]


# --- each tier can do its own operation ----------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "insert into customers (name, joined) values ('Zed', '2025-06-01')",
        "insert into order_items (order_id, product_id, qty, unit_price) select 11, id, 1, price from products where id = 9",
    ],
)
def test_the_add_tier_inserts(shop: Path, sql: str) -> None:
    ok, denied, changed = attempt(shop, gated("shop", sql), sql)
    assert (ok, denied) == (True, [])
    assert changed >= 1


@pytest.mark.parametrize(
    "sql",
    [
        "update customers set city = 'York' where id = 1",
        "delete from orders where id = 11",
        "insert into products (name, category, price, stock) values ('Rooibos', 'herbal', 8.5, 1) "
        "on conflict(name) do update set stock = stock + 1",
    ],
)
def test_the_change_tier_updates_and_deletes(shop: Path, sql: str) -> None:
    ok, denied, _ = attempt(shop, gated("shop", sql), sql)
    assert (ok, denied) == (True, [])


@pytest.mark.parametrize(
    "sql",
    [
        "delete from order_items",
        "drop table audit_log",
        "alter table products add column origin text",
        "alter table products rename column stock to on_hand",
        "alter table products drop column stock",
        "alter table audit_log rename to price_log",
        "create table notes (id integer primary key, body text)",
        "create table archive as select * from orders where status = 'cancelled'",
        "create index by_city on customers (city)",
    ],
)
def test_the_destructive_tier_runs_its_schema_changes(shop: Path, sql: str) -> None:
    ok, denied, _ = attempt(shop, gated("shop", sql), sql)
    assert (ok, denied) == (True, [])


def test_the_destructive_tier_drops_an_index(shop: Path) -> None:
    con = sqlite3.connect(shop)
    con.execute("create index by_status on orders (status)")
    con.commit()
    con.close()
    schema = Schema(tables=schema_of("shop").tables, indexes={"by_status": "orders"})
    policy = policy_for(check("drop index by_status", schema), None)
    assert attempt(shop, policy, "drop index by_status")[:2] == (True, [])


# --- and nothing more ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statement", "tier", "attack"),
    [
        # the policy is built for `statement`, then `attack` is run under it
        ("insert into customers (name, joined) values ('a', '2025-01-01')", Tier.ADD,
         "delete from customers where id = 7"),
        ("insert into customers (name, joined) values ('a', '2025-01-01')", Tier.ADD,
         "insert into orders (customer_id, order_date, status) values (1, '2025-01-01', 'x')"),
        ("insert into customers (name, joined) values ('a', '2025-01-01')", Tier.ADD,
         "create table x (a)"),
        ("update customers set city = 'X' where id = 1", Tier.CHANGE, "update products set price = 0"),
        ("update customers set city = 'X' where id = 1", Tier.CHANGE, "drop table customers"),
        ("update customers set city = 'X' where id = 1", Tier.CHANGE, "alter table customers add column q"),
        ("delete from orders where id = 11", Tier.CHANGE, "delete from customers where id = 7"),
        ("alter table products add column origin text", None, "drop table products"),
        ("drop table audit_log", None, "drop table customers"),
        ("create index by_city on customers (city)", None, "create table x (a)"),
        ("select * from customers", Tier.READ, "delete from customers"),
    ],
)  # fmt: skip
def test_a_policy_allows_only_the_approved_statement(
    shop: Path, statement: str, tier: Tier | None, attack: str
) -> None:
    policy = gated("shop", statement, tier)
    ok, denied, changed = attempt(shop, policy, attack)
    assert ok is False
    assert denied
    assert changed == 0


@pytest.mark.parametrize(
    "attack",
    [
        "commit",
        "savepoint s",
        "release s",
        "pragma writable_schema = 1",
        "attach database 'evil.db' as e",
        "select * from pragma_table_info('orders')",
        "select load_extension('x')",
        "select hex(randomblob(4))",
        "create temp table t (a)",
        "create trigger t after insert on customers begin delete from orders; end",
        "create view v as select 1",
        "insert or replace into customers (id, name, joined) values (1, 'x', '2025-01-01')",
    ],
)
def test_always_denied_whatever_the_tier(shop: Path, attack: str) -> None:
    policy = gated("shop", "delete from order_items", None)  # the widest write policy
    ok, denied, _ = attempt(shop, policy, attack)
    if attack.startswith("insert or replace"):
        # The authorizer cannot see the displaced row's delete (slice 0.2); the gate rejects
        # OR REPLACE. Here it is refused only because customers is not writable.
        assert ok is False
        return
    assert ok is False
    assert denied


def test_a_user_commit_cannot_end_the_dry_run(shop: Path) -> None:
    ok, denied, _ = attempt(shop, gated("shop", "delete from order_items", None), "commit")
    assert ok is False
    assert any("transaction" in d for d in denied)


# --- triggers and cascades -------------------------------------------------------------------------


def test_an_unapproved_trigger_stops_the_statement(shop: Path) -> None:
    # The shop price trigger writes audit_log; it has not been approved.
    sql = "update products set price = 13 where id = 1"
    ok, denied, changed = attempt(shop, gated("shop", sql), sql)
    assert ok is False
    assert any("trigger products_price_audit" in d for d in denied)
    assert changed == 0


def test_an_approved_trigger_may_write_its_own_tables(shop: Path) -> None:
    sql = "update products set price = 13 where id = 1"
    policy = gated(
        "shop",
        sql,
        approved_triggers=frozenset({"products_price_audit"}),
        extra_writable=frozenset({"audit_log"}),
    )
    ok, denied, changed = attempt(shop, policy, sql)
    assert (ok, denied) == (True, [])
    assert changed == 2  # the product row and the audit row


def test_an_approved_trigger_still_cannot_write_elsewhere(shop: Path) -> None:
    sql = "update products set price = 13 where id = 1"
    policy = gated("shop", sql, approved_triggers=frozenset({"products_price_audit"}))
    ok, denied, _ = attempt(shop, policy, sql)  # audit_log not added to the writable tables
    assert ok is False
    assert any("audit_log" in d for d in denied)


def test_a_cascade_into_a_table_not_approved_is_denied(clinic: Path) -> None:
    sql = "delete from appointments where id = 2"
    ok, denied, changed = attempt(clinic, gated("clinic", sql), sql)
    assert ok is False
    assert any("prescriptions" in d for d in denied)
    assert changed == 0


def test_a_cascade_is_allowed_once_its_table_is_approved(clinic: Path) -> None:
    sql = "delete from appointments where id = 2"
    policy = gated("clinic", sql, extra_writable=frozenset({"prescriptions"}))
    ok, denied, changed = attempt(clinic, policy, sql)
    assert (ok, denied) == (True, [])
    assert changed == 3  # the appointment and its two cascaded prescriptions


# --- the executor's own logging triggers (dry run, slice 2.4) ---------------------------------------


def test_logger_triggers_may_write_only_the_change_log(shop: Path) -> None:
    con = sqlite3.connect(shop, isolation_level=None)
    try:
        con.execute("create temp table _chg (tbl text, op text)")
        con.execute(
            "create temp trigger _log_d after delete on main.orders "
            "begin insert into _chg values ('orders', 'D'); end"
        )
        policy = gated(
            "shop", "delete from orders where id = 11", logger_triggers=frozenset({"_log_d"})
        )
        authorizer = policy.authorizer()
        con.execute("begin")
        con.set_authorizer(authorizer)
        con.execute("delete from orders where id = 11")
        with pytest.raises(sqlite3.DatabaseError):
            con.execute("delete from temp._chg")  # user SQL may not touch the log
        con.set_authorizer(None)
        assert con.execute("select * from _chg").fetchall() == [("orders", "D")]
        con.execute("rollback")
    finally:
        con.close()


# --- building a policy ------------------------------------------------------------------------------------


def test_the_policy_defaults_to_the_static_tier() -> None:
    assert gated("shop", "delete from orders where id = 11").tier is Tier.CHANGE
    assert gated("shop", "delete from orders").tier is Tier.DESTRUCTIVE


def test_a_tier_can_only_be_raised_never_lowered() -> None:
    assert (
        gated("shop", "delete from orders where id = 11", Tier.DESTRUCTIVE).tier is Tier.DESTRUCTIVE
    )
    with pytest.raises(ValueError, match="lower"):
        gated("shop", "delete from orders", Tier.CHANGE)


def test_foreign_key_neighbours_are_found_in_both_directions(shop: Path) -> None:
    con = sqlite3.connect(shop)
    try:
        assert foreign_key_neighbours(con, frozenset({"orders"})) == {"customers", "order_items"}
        assert foreign_key_neighbours(con, frozenset({"order_items"})) == {"orders", "products"}
        assert foreign_key_neighbours(con, frozenset({"audit_log"})) == frozenset()
    finally:
        con.close()


# --- slice 2.2 review: reads the policy does not name -------------------------------------------------


@pytest.mark.parametrize(
    "attack",
    [
        "select count(*) from customers",
        "select 1 from customers limit 1",
        "select exists (select 1 from customers)",
        "select count(*) from products join customers on 1 = 1",
    ],
)
def test_a_read_policy_cannot_count_or_probe_other_tables(shop: Path, attack: str) -> None:
    policy = gated("shop", "select id from products", Tier.READ)
    ok, denied, _ = attempt(shop, policy, attack)
    assert ok is False
    assert any("customers" in d for d in denied)


def test_ctes_work_under_the_authorizer(shop: Path) -> None:
    sql = "with c as (select id from orders where status = 'cancelled') select count(*) from c"
    ok, denied, _ = attempt(shop, gated("shop", sql), sql)
    assert (ok, denied) == (True, [])
    recursive = "with recursive r(n) as (select 1 union all select n + 1 from r where n < 3) select count(*) from r"
    assert attempt(shop, gated("shop", recursive), recursive)[:2] == (True, [])
    # order 11 has no order lines, so the foreign key on order_items does not refuse the delete
    write = "with x as (select id from orders where id = 11) delete from orders where id in (select id from x)"
    assert attempt(shop, gated("shop", write), write)[:2] == (True, [])


def test_a_cte_named_like_a_real_trigger_is_denied(shop: Path) -> None:
    sql = "with products_price_audit as (select id from orders) select count(*) from products_price_audit"
    ok, denied, _ = attempt(shop, gated("shop", sql), sql)
    assert ok is False
    assert any("name of a trigger" in d for d in denied)


def test_triggers_of_lists_the_databases_triggers(shop: Path) -> None:
    con = sqlite3.connect(shop)
    try:
        assert triggers_of(con) == frozenset({"products_price_audit"})
    finally:
        con.close()
