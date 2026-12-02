"""Near-miss reads for preference pairs (phase 9 slice 9.3, PLAN §6 stretch goal 1): a gold
read is changed in one small way, and the change is kept only if it runs through the executor
and returns a different result."""

from pathlib import Path

import pytest

from nl2sql.train.near_miss import canonical, mutations, near_misses

from ..data.conftest import build


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return build(
        tmp_path / "shop.sqlite",
        ["create table customers (id integer primary key, name text, city text)",
         "create table orders (id integer primary key, customer_id int, total real)",
         "insert into customers (name, city) values ('Ann', 'Leeds'), ('Bo', 'Porto'), "
         "('Cy', 'Leeds')",
         "insert into orders (customer_id, total) values (1, 10), (1, 30), (2, 5)"],
    )  # fmt: skip


def kinds(sql: str) -> set[str]:
    return {k for k, _ in mutations(sql)}


def test_each_kind_of_small_change_is_made() -> None:
    assert "drop_condition" in kinds("SELECT name FROM customers WHERE city = 'Leeds' AND id > 1")
    assert "inner_join" in kinds(
        "SELECT c.name, count(o.id) FROM customers AS c LEFT JOIN orders AS o "
        "ON o.customer_id = c.id GROUP BY c.name"
    )
    assert "distinct" in kinds("SELECT DISTINCT city FROM customers")
    assert "distinct" in kinds("SELECT count(DISTINCT city) FROM customers")
    assert "aggregate" in kinds("SELECT max(total) FROM orders")
    assert "comparison" in kinds("SELECT name FROM customers WHERE id > 1")
    assert "order" in kinds("SELECT name FROM customers ORDER BY id DESC LIMIT 1")


def test_a_mutation_changes_one_thing_and_stays_one_sqlite_statement() -> None:
    out = dict(mutations("SELECT name FROM customers WHERE city = 'Leeds' AND id > 1"))
    assert out["drop_condition"] in ("SELECT name FROM customers WHERE id > 1",
                                     "SELECT name FROM customers WHERE city = 'Leeds'")  # fmt: skip
    assert out["comparison"] == "SELECT name FROM customers WHERE city = 'Leeds' AND id >= 1"


def test_only_mutations_that_run_and_return_another_result_are_kept(db: Path) -> None:
    gold = "SELECT name FROM customers WHERE city = 'Leeds'"
    kept = near_misses(db, gold)
    assert kept  # dropping the filter returns all three names
    assert all(sql != gold for _, sql in kept)
    same = "SELECT count(*) FROM customers WHERE id >= 1"  # id > 1 differs, so it is kept
    assert ("comparison", "SELECT COUNT(*) FROM customers WHERE id > 1") in near_misses(db, same)


def test_mutations_with_the_same_result_are_dropped(db: Path) -> None:
    # max and min of a single row are equal, so the aggregate swap is not a near miss
    assert not [k for k, _ in near_misses(db, "SELECT max(total) FROM orders WHERE id = 3")
                if k == "aggregate"]  # fmt: skip


def test_a_statement_that_is_not_a_plain_read_gives_nothing(db: Path) -> None:
    assert mutations("DELETE FROM customers WHERE id = 1") == []
    assert mutations("not sql at all (") == []
    assert near_misses(db, "SELECT nope FROM missing") == []


def test_a_flipped_sort_gains_no_nulls_clause() -> None:
    out = dict(mutations("SELECT name FROM customers ORDER BY id DESC LIMIT 1"))
    assert out["order"] == "SELECT name FROM customers ORDER BY id LIMIT 1"
    out = dict(mutations("SELECT name FROM customers ORDER BY id LIMIT 1"))
    assert out["order"] == "SELECT name FROM customers ORDER BY id DESC LIMIT 1"


def test_the_gold_is_rendered_like_its_near_misses_and_checked(db: Path) -> None:
    assert canonical(db, "SELECT max(total) FROM orders") == "SELECT MAX(total) FROM orders"
    assert canonical(db, "SELECT nope FROM missing") is None
    assert canonical(db, "DELETE FROM orders") is None


def test_mutations_also_go_the_other_way() -> None:
    """Slice 9.3 review: not only removals (which teach "longer wins")."""
    out = dict(mutations("SELECT name FROM customers WHERE city = 'Leeds' AND id > 1"))
    assert out["and_or"] == "SELECT name FROM customers WHERE city = 'Leeds' OR id > 1"
    assert out["not_equal"] == "SELECT name FROM customers WHERE city <> 'Leeds' AND id > 1"
    added = dict(mutations("SELECT city FROM customers"))
    assert added["distinct"] == "SELECT DISTINCT city FROM customers"
    assert "and_or" in dict(mutations("SELECT name FROM customers WHERE id = 1 OR id = 2"))


def test_a_join_condition_is_not_turned_into_not_equal() -> None:
    sql = "SELECT c.name FROM customers AS c JOIN orders AS o ON o.customer_id = c.id"
    assert "not_equal" not in dict(mutations(sql))


def test_pick_prefers_the_least_used_kind_and_respects_caps() -> None:
    from nl2sql.train.near_miss import pick

    kept = [("drop_condition", "a"), ("order", "b")]
    assert pick(kept, {"drop_condition": 0, "order": 3}, {}, "x") == ("drop_condition", "a")
    assert pick(kept, {"drop_condition": 0, "order": 3}, {"drop_condition": 0}, "x") == (
        "order", "b")  # fmt: skip
    assert (
        pick([("drop_condition", "a")], {"drop_condition": 5}, {"drop_condition": 5}, "x") is None
    )
    assert pick(kept, {}, {}, "s") == pick(kept, {}, {}, "s")  # the seed makes it repeatable
