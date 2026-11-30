"""Checks for silent wrong answers on reads (PLAN.md §4.8, phase 6 slice 6.4). Each is a
heuristic that adds a warning or an alternative answer; none blocks an answer, and each says
whether it fired, stayed quiet, did not apply, or could not run its own query."""

from pathlib import Path

import pytest

from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read
from nl2sql.read_checks import (
    Check,
    check_all,
    counting_alternative,
    fan_out,
    missing_filters,
    open_choices,
    rows_check,
    ties_alternative,
)

from .data.conftest import build


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return build(
        tmp_path / "shop.sqlite",
        ["create table customers (id integer primary key, name text)",
         "create table orders (id integer primary key, customer_id integer, total real)",
         "create table items (id integer primary key, order_id integer, qty integer)",
         "create table scores (id integer primary key, score integer)",
         "insert into customers values (1, 'Ann'), (2, 'Bo'), (3, 'Cy')",
         "insert into orders values (1, 1, 10), (2, 1, 20), (3, 2, 5)",
         "insert into items values (1, 1, 1), (2, 1, 2), (3, 2, 1), (4, 3, 4)",
         "insert into scores values (1, 9), (2, 9), (3, 5)"],
    )  # fmt: skip


def runner(db: Path):  # type: ignore[no-untyped-def]
    def run(sql: str) -> ReadResult:
        return run_read(db, sql)

    return run


def refused(sql: str) -> ReadResult:
    raise ReadRefused("no")


def _r(n: int, truncated: bool = False) -> ReadResult:
    return ReadResult(("c",), tuple((i,) for i in range(n)), truncated=truncated)


def test_rows_check() -> None:
    assert rows_check("Which customers are from Mars?", _r(0)).note == "the query returned no rows"
    assert rows_check("How many orders are there?", _r(3)).status == "fired"
    assert rows_check("What is the average total?", _r(1)) == Check("quiet")
    assert rows_check("List the customers.", _r(3)) == Check("quiet")
    assert rows_check("How many orders does each customer have?", _r(3)) == Check("quiet")
    assert rows_check("How many orders by Smith?", _r(2)).status == "fired"
    assert rows_check("List all", _r(5, truncated=True)).status == "fired"


def test_quoted_values_and_numbers_missing_from_the_sql_are_found() -> None:
    sql = "SELECT name FROM customers WHERE city = 'Paris'"
    assert missing_filters("Customers in 'Paris' who joined after 2019", sql) == ["2019"]
    assert missing_filters('Customers in "Lyon"', sql) == ["Lyon"]
    assert missing_filters("Top 5 customers", "SELECT name FROM c LIMIT 5") == []
    assert missing_filters("Orders over 12.5", "SELECT * FROM o WHERE total > 12.50") == []
    assert missing_filters("Customers in paris", sql) == []  # unquoted words are not checked


def test_apostrophes_thousands_percentages_and_full_stops() -> None:
    q = "What are the customers' names and the owner's city?"
    assert missing_filters(q, "SELECT name FROM customers") == []
    assert missing_filters("Patients of Dr. O'Brien", "SELECT 1") == []
    assert missing_filters("Find 'O'Brien'", "SELECT * FROM p WHERE n = 'O''Brien'") == []
    assert missing_filters("Orders over 1,000", "SELECT * FROM o WHERE total > 1000") == []
    assert missing_filters("Over 50% done", "SELECT * FROM t WHERE p > 0.5") == []
    assert missing_filters("Orders in 2020.", "SELECT * FROM o") == ["2020"]


def test_a_sum_over_a_join_that_repeats_rows_fires(shop: Path) -> None:
    run = runner(shop)
    multiplied = "SELECT sum(o.total) FROM orders AS o JOIN items AS i ON i.order_id = o.id"
    assert fan_out(multiplied, run) == Check(
        "fired", "rows of orders are counted more than once by the join"
    )
    plain = "SELECT sum(o.total) FROM orders AS o JOIN customers AS c ON c.id = o.customer_id"
    assert fan_out(plain, run) == Check("quiet")
    left = "SELECT sum(o.total) FROM customers AS c LEFT JOIN orders AS o ON o.customer_id = c.id"
    assert fan_out(left, run) == Check("quiet")  # Cy has no orders: padding is not fan-out
    assert fan_out("SELECT sum(total) FROM orders", run) == Check("n/a")  # no join
    assert fan_out("SELECT sum(total) FROM orders JOIN items ON items.order_id = orders.id",
                   run) == Check("n/a")  # unqualified column  # fmt: skip
    assert fan_out(multiplied, refused) == Check("failed")
    assert fan_out("SELEC broken", run) == Check("n/a")


def test_counting_rows_over_a_join_gets_a_distinct_alternative() -> None:
    sql = "SELECT count(*) FROM customers AS c JOIN orders AS o ON o.customer_id = c.id"
    alt = counting_alternative(sql)
    assert alt is not None
    assert "COUNT(DISTINCT c.rowid)" in alt
    assert counting_alternative("SELECT count(*) FROM customers") is None
    sub = "SELECT count(*) FROM (SELECT id FROM orders) AS a JOIN orders AS b ON a.id = b.id"
    assert counting_alternative(sub) is None  # derived table first: no rowid in scope


def test_a_limit_cut_off_gets_an_alternative_with_every_tie() -> None:
    sql = "SELECT id FROM scores ORDER BY score DESC LIMIT 1"
    alt = ties_alternative(sql)
    assert alt is not None
    assert "RANK()" in alt.upper()
    assert ties_alternative("SELECT id FROM scores LIMIT 1") is None  # no order
    assert ties_alternative("SELECT id FROM scores ORDER BY random() LIMIT 1") is None
    assert ties_alternative("SELECT id FROM scores ORDER BY 3 LIMIT 1") is None
    assert ties_alternative("SELECT a FROM t ORDER BY a LIMIT 1 OFFSET 2") is None
    assert ties_alternative("SELECT DISTINCT a FROM t ORDER BY a LIMIT 1") is None


def test_open_choices_fire_only_when_the_answers_differ(shop: Path) -> None:
    run = runner(shop)
    counted = "SELECT count(*) FROM customers AS c JOIN orders AS o ON o.customer_id = c.id"
    assert open_choices("How many customers ordered?", counted, run) == Check(
        "fired", "counting distinct customers instead of joined rows gives 2, not 3"
    )
    assert open_choices("Show the joined rows", counted, run) == Check("n/a")  # no count words
    unique = "SELECT count(*) FROM orders AS o JOIN customers AS c ON c.id = o.customer_id"
    assert open_choices("How many orders?", unique, run) == Check("quiet")
    grouped = ("SELECT c.name, count(*) FROM customers AS c JOIN items AS i ON i.id > 0 "
               "GROUP BY c.name")  # fmt: skip
    assert open_choices("How many items per customer?", grouped, run).status == "fired"
    assert open_choices("How many?", counted, refused) == Check("failed")


def test_ties_are_found_through_aliases_and_ordinals(shop: Path) -> None:
    run = runner(shop)
    note = "including every row tied at the cut-off gives 2 rows, not 1"
    for sql in ("SELECT id FROM scores ORDER BY score DESC LIMIT 1",
                "SELECT id, score AS s FROM scores ORDER BY s DESC LIMIT 1",
                "SELECT id, score FROM scores ORDER BY 2 DESC LIMIT 1"):  # fmt: skip
        assert open_choices("Who scored best?", sql, run) == Check("fired", note)
    assert open_choices("Who?", "SELECT id FROM scores ORDER BY id LIMIT 1", run) == Check("quiet")
    assert open_choices("Who?", "SELECT id FROM scores ORDER BY score LIMIT 1", refused) == Check(
        "failed"
    )


def test_check_all_runs_every_check(shop: Path) -> None:
    run = runner(shop)
    sql = "SELECT id FROM scores ORDER BY score DESC LIMIT 1"
    checks = check_all("Who scored best in 2020?", sql, run(sql), run)
    assert set(checks) == {"rows", "filter coverage", "fan-out", "open choices"}
    assert checks["filter coverage"].status == "fired"
    assert checks["fan-out"] == Check("n/a")
