"""Schema-constrained decoding (phase 9 slice 9.4, PLAN §6 stretch goal 3): while the model
writes, a prefix is allowed only if it can still become one of the three actions and, after
"SQL:", every word is a keyword, a function, a schema name, a number or an alias the query
defined. Clarify and refuse must stay available."""

from nl2sql.constrained import SqlConstraint

C = SqlConstraint(["customers", "id", "name", "city", "orders", "customer_id", "total"])


def test_the_three_actions_stay_open() -> None:
    for prefix in ("", "S", "SQL", "SQL:", "C", "CLARIFY:", "REFUSE", "REFUSE: no such data"):
        assert C.ok(prefix), prefix
    assert C.ok("CLARIFY: which city, anything goes here?")
    assert not C.ok("SELECT")  # the contract needs a prefix first
    assert not C.ok("Sure")


def test_schema_names_keywords_and_functions_pass() -> None:
    assert C.ok("SQL: SELECT count(*) FROM customers WHERE city = 'Leeds'")
    assert C.ok("SQL: SELECT c.name, SUM(o.total) FROM customers AS c JOIN orders AS o ON "
                "o.customer_id = c.id GROUP BY c.name ORDER BY 2 DESC LIMIT 3")  # fmt: skip
    assert C.ok("SQL: SELECT name FROM customers c WHERE c.id > 10")  # alias without AS
    assert C.ok("SQL: SELECT count(*) AS n FROM orders")


def test_an_unknown_word_is_refused() -> None:
    assert not C.ok("SQL: SELECT email FROM customers")
    assert not C.ok("SQL: SELECT name FROM clients ")
    assert not C.ok("SQL: SELECT emai")  # a prefix of nothing allowed


def test_a_word_in_progress_must_be_a_prefix_of_something_allowed() -> None:
    assert C.ok("SQL: SELECT na")
    assert C.ok("SQL: SELECT name FROM cust")
    assert C.ok("SQL: SELECT name FROM customers AS anything_at_all")  # a new alias
    assert not C.ok("SQL: SELECT name FROM xqz")  # short words like xq could be an alias


def test_quoted_text_and_numbers_are_free() -> None:
    assert C.ok("SQL: SELECT name FROM customers WHERE city = 'Anything Goes 42")
    assert C.ok('SQL: SELECT name FROM customers WHERE city = "x y z" AND id > 3.5')
    assert C.ok("SQL: SELECT name FROM customers WHERE city = 'it''s'")
    assert C.ok("SQL: SELECT name FROM customers WHERE id > 1e3")


def test_case_is_ignored() -> None:
    assert C.ok("SQL: select NAME from Customers")


def test_the_constraint_for_a_database_knows_its_names(tmp_path: object) -> None:
    from pathlib import Path

    from nl2sql.constrained import for_database

    from .data.conftest import build

    db = build(Path(str(tmp_path)) / "d.sqlite", ["create table pets (pet_id int, kind text)"])
    c = for_database(db)
    assert c.ok("SQL: SELECT kind FROM pets WHERE pet_id = 1")
    assert not c.ok("SQL: SELECT colour FROM pets")


def test_schema_statements_may_name_new_things() -> None:
    """Slice 9.4 v1 lost 5 development writes: CREATE and ALTER introduce new names (an index,
    a column), so they are not constrained; the gate and the dry run still judge them."""
    assert C.ok("SQL: CREATE INDEX idx_customers_city ON customers (city)")
    assert C.ok("SQL: ALTER TABLE orders RENAME COLUMN total TO amount_total")
    assert C.ok("SQL: CREATE TABLE rooms (id INTEGER PRIMARY KEY, label TEXT)")
    assert C.ok("SQL: alter table customers add column phone text")
    assert not C.ok("SQL: UPDATE clients SET name = 'x'")  # other writes stay constrained
