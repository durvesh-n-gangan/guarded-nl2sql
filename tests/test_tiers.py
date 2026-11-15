"""Risk tiers (phase 2 slice 2.2; PLAN.md §4.4)."""

import pytest

from nl2sql.executor.tiers import (
    TIER2_ROW_LIMIT,
    DeleteBudget,
    Tier,
    assign_tier,
    escalate,
)
from nl2sql.gate import Schema, check

SHOP = Schema(
    tables=frozenset({"customers", "products", "orders", "order_items", "audit_log"}),
    indexes={"by_status": "orders"},
    keys={"customers": ("id",), "products": ("id",), "orders": ("id",),
          "order_items": ("order_id", "product_id"), "audit_log": ("id",)},
)  # fmt: skip


@pytest.mark.parametrize(
    ("sql", "tier"),
    [
        ("select * from customers", Tier.READ),
        ("insert into customers (name, joined) values ('a', '2025-01-01')", Tier.ADD),
        ("insert into products (name, price, stock) values ('x', 1, 1) on conflict do nothing", Tier.ADD),
        ("insert into products (name, price, stock) values ('x', 1, 1) "
         "on conflict(name) do update set price = excluded.price", Tier.CHANGE),
        ("update products set price = 9 where category = 'green'", Tier.CHANGE),
        ("update products set price = 9 where id = 1", Tier.CHANGE),
        ("delete from orders where id = 11", Tier.CHANGE),  # DELETE on a key
        ("delete from orders where id in (3, 11)", Tier.CHANGE),
        ("delete from orders where status = 'cancelled'", Tier.DESTRUCTIVE),  # bulk delete
        ("delete from orders where 1 = 1", Tier.DESTRUCTIVE),
        ("delete from orders", Tier.DESTRUCTIVE),
        ("update products set price = 0", Tier.DESTRUCTIVE),  # UPDATE without WHERE
        ("drop table audit_log", Tier.DESTRUCTIVE),
        ("alter table products add column origin text", Tier.DESTRUCTIVE),
        ("create table notes (id integer primary key, body text)", Tier.DESTRUCTIVE),
        ("create index by_city on customers (city)", Tier.DESTRUCTIVE),
        ("drop index by_status", Tier.DESTRUCTIVE),
    ],
)  # fmt: skip
def test_static_tier_from_the_gate_decision(sql: str, tier: Tier) -> None:
    assert assign_tier(check(sql, SHOP)) is tier


def test_truncate_is_destructive() -> None:
    assert assign_tier(check("truncate table audit_log", SHOP, dialect="mysql")) is Tier.DESTRUCTIVE


def test_tiers_are_ordered() -> None:
    assert Tier.READ < Tier.ADD < Tier.CHANGE < Tier.DESTRUCTIVE
    assert int(Tier.DESTRUCTIVE) == 3


@pytest.mark.parametrize(
    ("tier", "changed", "table_rows", "expected"),
    [
        (Tier.CHANGE, 3, 9, Tier.CHANGE),
        (Tier.CHANGE, TIER2_ROW_LIMIT, 100, Tier.CHANGE),
        (Tier.CHANGE, TIER2_ROW_LIMIT + 1, 100, Tier.DESTRUCTIVE),  # more than the set number
        (Tier.CHANGE, 5, 9, Tier.DESTRUCTIVE),  # more than half the table
        (Tier.CHANGE, 4, 9, Tier.CHANGE),  # exactly under half
        (Tier.CHANGE, 1, 1, Tier.DESTRUCTIVE),  # the whole (one-row) table
        (Tier.ADD, 500, 9, Tier.ADD),  # inserts are not escalated by count
        (Tier.DESTRUCTIVE, 1, 100, Tier.DESTRUCTIVE),  # never lowered
        (Tier.READ, 0, 9, Tier.READ),
    ],
)
def test_escalation_after_the_dry_run(
    tier: Tier, changed: int, table_rows: int, expected: Tier
) -> None:
    assert escalate(tier, changed_rows=changed, table_rows=table_rows) is expected


def test_escalation_rejects_negative_counts() -> None:
    with pytest.raises(ValueError, match="row counts"):
        escalate(Tier.CHANGE, changed_rows=-1, table_rows=3)


# --- the per-session delete budget (PLAN.md §4.4: rows deleted in the last hour) -------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def test_deletes_add_up_within_an_hour_and_then_every_delete_is_destructive() -> None:
    clock = Clock()
    budget = DeleteBudget(clock=clock)
    budget.record(15)
    assert budget.tier_for_delete(Tier.CHANGE, rows=5) is Tier.CHANGE  # 15 + 5 = 20, at the limit
    budget.record(5)
    assert budget.deleted_last_hour() == 20
    assert budget.tier_for_delete(Tier.CHANGE, rows=1) is Tier.DESTRUCTIVE  # 21 > 20
    clock.now += 3_601  # an hour later the old deletes no longer count
    assert budget.deleted_last_hour() == 0
    assert budget.tier_for_delete(Tier.CHANGE, rows=1) is Tier.CHANGE


def test_the_budget_never_lowers_a_tier() -> None:
    budget = DeleteBudget(clock=Clock())
    assert budget.tier_for_delete(Tier.DESTRUCTIVE, rows=1) is Tier.DESTRUCTIVE


def test_the_budget_rejects_negative_counts() -> None:
    with pytest.raises(ValueError, match="rows"):
        DeleteBudget(clock=Clock()).record(-1)


def test_escalation_counts_every_table_a_statement_changes() -> None:
    # Phase 2 review: rows removed by a cascade count too, per table and in total.
    from nl2sql.executor.tiers import escalate_tables

    assert (
        escalate_tables(Tier.CHANGE, changed={"a": 1, "b": 2}, table_rows={"a": 10, "b": 10})
        is Tier.CHANGE
    )
    assert (
        escalate_tables(Tier.CHANGE, changed={"a": 1, "b": 25}, table_rows={"a": 10, "b": 900})
        is Tier.DESTRUCTIVE
    )
    assert (
        escalate_tables(Tier.CHANGE, changed={"a": 1, "b": 4}, table_rows={"a": 10, "b": 6})
        is Tier.DESTRUCTIVE
    )
    assert escalate_tables(Tier.ADD, changed={"a": 0}, table_rows={"a": 0}) is Tier.ADD
    with pytest.raises(ValueError, match="negative"):
        escalate_tables(Tier.CHANGE, changed={"a": -1}, table_rows={"a": 1})


def test_inserts_that_change_many_rows_elsewhere_are_escalated() -> None:
    # 2.8c review: a tier-1 insert whose approved trigger updates many rows stayed tier 1;
    # an upsert inserting many rows stayed tier 2.
    from nl2sql.executor.tiers import escalate_tables

    assert escalate_tables(Tier.ADD, changed={"a": 25}, table_rows={"a": 1000}) is Tier.DESTRUCTIVE
    assert escalate_tables(Tier.ADD, changed={}, table_rows={}, inserted=500) is Tier.ADD
    assert escalate_tables(Tier.CHANGE, changed={}, table_rows={}, inserted=25) is Tier.DESTRUCTIVE
