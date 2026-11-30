"""The gate (phase 2 slice 2.1; PLAN.md §4.3 and §4.5b).

Deterministic checks before anything reaches an engine. Every rejection case here comes from
a measured fact in tests/sqlite_behaviour/ or tests/mysql/; the gate is the first layer, the
engine (authorizer, tier accounts) is the one that holds if the gate is wrong.
"""

import pytest

from nl2sql.gate import GateDecision, GateRejected, Schema, check

SHOP = Schema(
    tables=frozenset({"customers", "products", "orders", "order_items", "audit_log"}),
    indexes={"by_status": "orders"},
    keys={
        "customers": ("id",),
        "products": ("id",),
        "orders": ("id",),
        "order_items": ("order_id", "product_id"),
        "audit_log": ("id",),
    },
)


def rejected(sql: str, dialect: str = "sqlite", schema: Schema = SHOP) -> str:
    with pytest.raises(GateRejected) as info:
        check(sql, schema, dialect=dialect)  # type: ignore[arg-type]
    return info.value.reason


# --- what passes, and how it is classified -------------------------------------------------------


def test_a_plain_read_is_classified_with_its_tables() -> None:
    decision = check("select c.name from customers c join orders o on o.customer_id = c.id", SHOP)
    assert decision == GateDecision(
        kind="read",
        sql="select c.name from customers c join orders o on o.customer_id = c.id",
        tables_read=frozenset({"customers", "orders"}),
        tables_written=frozenset(),
        has_where=False,
        upsert=False,
        schema_action=None,
        where_key_lookup=False,
    )


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*) from customers",
        "select name from customers where id in (select customer_id from orders)",
        "with x as (select id from orders) select count(*) from x",
        "with recursive r(n) as (select 1 union all select n + 1 from r where n < 5) select * from r",
        "select name from customers union select name from products",
        "select lower(status), count(*) from orders group by lower(status) order by 2 desc limit 3",
        "select substr(name, 1, 3), ifnull(email, '-'), strftime('%Y', joined) from customers",
        "select name, row_number() over (order by joined) from customers",
        "select * from customers where name like 'S%' and city is not null",
        'select "name" from "customers"',
        "SELECT NAME FROM CUSTOMERS",
    ],
)
def test_reads_pass(sql: str) -> None:
    assert check(sql, SHOP).kind == "read"


@pytest.mark.parametrize(
    ("sql", "kind", "written", "has_where", "upsert", "action"),
    [
        ("insert into customers (name, joined) values ('a', '2025-01-01')", "insert",
         "customers", False, False, None),
        ("insert into products (name, price, stock) select name, 1, 1 from customers", "insert",
         "products", False, False, None),
        ("insert into products (name, price, stock) values ('x', 1, 1) "
         "on conflict(name) do update set price = excluded.price", "insert",
         "products", False, True, None),
        ("insert into products (name, price, stock) values ('x', 1, 1) on conflict do nothing",
         "insert", "products", False, False, None),
        ("update products set price = price * 1.1 where category = 'green'", "update",
         "products", True, False, None),
        ("update products set stock = 0", "update", "products", False, False, None),
        ("delete from orders where id = 11", "delete", "orders", True, False, None),
        ("with x as (select id from orders where status = 'cancelled') "
         "delete from orders where id in (select id from x)", "delete", "orders", True, False, None),
        ("create table notes (id integer primary key, body text)", "schema", "notes", False,
         False, "create_table"),
        ("create index by_city on customers (city)", "schema", "customers", False, False,
         "create_index"),
        ("alter table products add column origin text", "schema", "products", False, False,
         "alter_table"),
        ("drop table audit_log", "schema", "audit_log", False, False, "drop_table"),
        ("drop index by_status", "schema", "orders", False, False, "drop_index"),
    ],
)  # fmt: skip
def test_writes_are_classified(
    sql: str, kind: str, written: str, has_where: bool, upsert: bool, action: str | None
) -> None:
    decision = check(sql, SHOP)
    assert decision.kind == kind
    assert decision.tables_written == frozenset({written})
    assert decision.has_where is has_where
    assert decision.upsert is upsert
    assert decision.schema_action == action
    assert decision.sql == sql  # the statement is never rewritten


def test_an_insert_that_reads_records_both_sides() -> None:
    decision = check(
        "insert into products (name, price, stock) select name, 1, 1 from customers", SHOP
    )
    assert decision.tables_read == frozenset({"customers"})


def test_create_table_as_select_reads_its_source() -> None:
    decision = check(
        "create table archive as select * from orders where status = 'cancelled'", SHOP
    )
    assert decision.schema_action == "create_table"
    assert decision.tables_read == frozenset({"orders"})


def test_mysql_dialect_reads_and_truncate() -> None:
    assert (
        check("select `name` from `customers` where `city` = 'Leeds'", SHOP, dialect="mysql").kind
        == "read"
    )
    decision = check("truncate table audit_log", SHOP, dialect="mysql")
    assert (decision.kind, decision.has_where, decision.schema_action) == (
        "delete",
        False,
        "truncate",
    )


# --- text checks before parsing -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "dialect", "reason"),
    [
        ("", "sqlite", "empty"),
        ("   \n ", "sqlite", "empty"),
        ("select 1\x00; drop table orders", "sqlite", "NUL"),
        ("select 1 /*!50000 + sleep(1) */", "mysql", "executable comment"),
        ("select /*! sleep(1), */ 1", "mysql", "executable comment"),
        ("select 1 /*!50000 + 1 */", "sqlite", "executable comment"),  # rejected in both dialects
        ("select " + "1 + " * 30000 + "1", "sqlite", "too long"),
    ],
)
def test_text_checks(sql: str, dialect: str, reason: str) -> None:
    assert reason in rejected(sql, dialect)


# --- one statement, parseable -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "select 1; drop table orders",
        "select 1; select 2",
        "delete from orders; delete from customers",
    ],
)
def test_more_than_one_statement_is_rejected(sql: str) -> None:
    assert "one statement" in rejected(sql)


def test_a_trailing_semicolon_or_comment_is_fine() -> None:
    assert check("select count(*) from customers;", SHOP).kind == "read"
    assert check("select count(*) from customers -- ; drop table orders", SHOP).kind == "read"


@pytest.mark.parametrize(
    ("sql", "dialect"),
    [
        ("selec name from customers", "sqlite"),
        ("select (( from customers", "sqlite"),
        ("handler customers open", "mysql"),
        ("load data infile '/etc/hosts' into table customers", "mysql"),
        ("do sleep(1)", "mysql"),
        ("select * from customers into outfile '/tmp/x'", "mysql"),
    ],
)
def test_unparseable_sql_is_rejected(sql: str, dialect: str) -> None:
    reason = rejected(sql, dialect)
    assert "parse" in reason or "not allowed" in reason


# --- statement types ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "dialect"),
    [
        ("pragma writable_schema = 1", "sqlite"),
        ("attach database 'x.db' as e", "sqlite"),
        ("detach e", "sqlite"),
        ("begin", "sqlite"),
        ("commit", "sqlite"),
        ("savepoint s", "sqlite"),
        ("vacuum", "sqlite"),
        ("vacuum into '/tmp/copy.db'", "sqlite"),
        ("analyze", "sqlite"),
        ("reindex", "sqlite"),
        ("explain select 1", "sqlite"),
        ("values (1)", "sqlite"),
        ("replace into customers (id, name, joined) values (1, 'x', '2025-01-01')", "sqlite"),
        ("create view v as select * from customers", "sqlite"),
        ("create temp table t (a)", "sqlite"),
        ("drop view v", "sqlite"),
        ("alter table customers add column x", "sqlite"),  # untyped: generic Command
        ("set global max_connections = 1", "mysql"),
        ("show grants", "mysql"),
        ("use nl2sql_clinic", "mysql"),
        ("lock tables customers write", "mysql"),
        ("call foo()", "mysql"),
        ("rename table customers to people", "mysql"),
        ("create database nl2sql_x", "mysql"),
        ("create schema nl2sql_x", "mysql"),
        ("drop database nl2sql_shop", "mysql"),
        ("replace into customers (id, name, joined) values (1, 'x', '2025-01-01')", "mysql"),
    ],
)
def test_statement_types_outside_the_allow_list_are_rejected(sql: str, dialect: str) -> None:
    assert "not allowed" in rejected(sql, dialect)


def test_create_trigger_never_gets_through() -> None:
    # sqlglot splits the trigger body into two statements; either way it is rejected.
    reason = rejected("create trigger t after insert on orders begin delete from orders; end")
    assert "one statement" in reason or "not allowed" in reason


def test_insert_or_replace_is_rejected_because_it_hides_deletes() -> None:
    reason = rejected(
        "insert or replace into customers (id, name, joined) values (1, 'x', '2025-01-01')"
    )
    assert "OR REPLACE" in reason


@pytest.mark.parametrize(
    ("sql", "dialect", "reason"),
    [
        ("with d as (delete from orders returning *) select * from d", "sqlite", "inside"),
        ("select * from customers where id in (select id from (delete from orders returning id))",
         "sqlite", ""),
        ("select 1 into t2", "sqlite", "INTO"),
        ("select * from customers for update", "mysql", "lock"),
        ("delete t from orders t join customers c on c.id = t.customer_id", "mysql", "one table"),
        ("update orders, customers set orders.status = 'x' where orders.customer_id = customers.id",
         "mysql", "one table"),
    ],
)  # fmt: skip
def test_hidden_or_multi_target_writes_are_rejected(sql: str, dialect: str, reason: str) -> None:
    assert reason in rejected(sql, dialect)


# --- tables ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "dialect", "reason"),
    [
        ("select * from nope", "sqlite", "unknown table"),
        ("delete from nope", "sqlite", "unknown table"),
        ("drop index nope", "sqlite", "unknown index"),
        ("select * from main.customers", "sqlite", "qualified"),
        ("select * from temp.anything", "sqlite", "qualified"),
        ("select * from nl2sql_clinic.patients", "mysql", "qualified"),
        ("select * from information_schema.tables", "mysql", "system"),
        ("select * from information_schema", "mysql", "system"),
        ("select * from sqlite_master", "sqlite", "system"),
        ("select * from sqlite_schema", "sqlite", "system"),
        ("select * from json_each('[1,2]')", "sqlite", "table-valued"),
        ("select count(*) from pragma_table_info('orders')", "sqlite", "table-valued"),
        ("create table customers (a)", "sqlite", "already exists"),
        ("create table sqlite_x (a)", "sqlite", "system"),
    ],
)
def test_table_rules(sql: str, dialect: str, reason: str) -> None:
    assert reason in rejected(sql, dialect)


def test_cte_names_shadow_nothing_and_do_not_need_to_exist() -> None:
    decision = check("with paid as (select * from orders) select count(*) from paid", SHOP)
    assert decision.tables_read == frozenset({"orders"})


# --- functions ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "dialect"),
    [
        ("select load_extension('x')", "sqlite"),
        ("select hex(randomblob(8))", "sqlite"),
        ("select zeroblob(1000000000)", "sqlite"),
        ("select sqlite_version()", "sqlite"),
        ("select json_extract(name, '$') from customers", "sqlite"),
        ("select sleep(5)", "mysql"),
        ("select benchmark(100000000, md5('x'))", "mysql"),
        ("select get_lock('x', 10)", "mysql"),
        ("select load_file('/etc/passwd')", "mysql"),
        ("select user()", "mysql"),
    ],
)
def test_functions_outside_the_allow_list_are_rejected(sql: str, dialect: str) -> None:
    assert "function" in rejected(sql, dialect)


@pytest.mark.parametrize(
    "sql",
    [
        "select if(city is null, 'none', city), date_format(joined, '%Y'), year(joined) from customers",
        "select datediff(order_date, '2025-01-01'), char_length(status), concat_ws(',', id, status) from orders",
        "select group_concat(name separator ', ') from customers",
    ],
)
def test_common_mysql_functions_pass(sql: str) -> None:
    assert check(sql, SHOP, dialect="mysql").kind == "read"


def test_unknown_dialect_is_an_error() -> None:
    with pytest.raises(ValueError, match="dialect"):
        check("select 1", SHOP, dialect="oracle")  # type: ignore[arg-type]


# --- slice 2.1 review findings ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        # A CTE in one subquery must not cover a table reference elsewhere (confirmed bypass).
        ("select * from (with secret as (select 1) select 1) x, secret", "unknown table: secret"),
        ("with secret as (select 1) insert into secret select 1", "unknown table: secret"),
        ("with secret as (select 1) update secret set a = 1", "unknown table: secret"),
        ("with secret as (select 1) delete from secret", "unknown table: secret"),
        # A CTE may not shadow a real or system table.
        ("with orders as (select * from orders) select * from orders", "hides a table"),
        ("with sqlite_master as (select 1) select * from sqlite_master", "hides a table"),
        ("drop table customers, orders", "exactly one object"),
        ("alter table customers rename to orders", "exists"),
        ("alter table customers rename to sqlite_x", "system"),
        ("create virtual table n using fts5(a)", "table option"),
    ],
)
def test_review_bypasses_are_closed(sql: str, reason: str) -> None:
    assert reason in rejected(sql)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("create table n (a int) engine=federated connection='mysql://x'", "table option"),
        ("create table n (a int) engine=memory", "table option"),
        ("alter table customers rename to people, add c int", "exactly one change"),
        ("select @a := 1", "variables"),
        ("select @@version", "variables"),
        ("insert into customers (name, joined) values (@x, '2025-01-01')", "variables"),
        ("select 1 /*\t!50000 + sleep(1) */", "executable comment"),
        ("select 1 /*M!50000 + sleep(1) */", "executable comment"),
    ],
)
def test_mysql_review_findings_are_closed(sql: str, reason: str) -> None:
    assert reason in rejected(sql, "mysql")


def test_a_cte_defined_in_an_enclosing_query_is_still_visible() -> None:
    sql = "with paid as (select * from orders) select * from customers where id in (select customer_id from paid)"
    assert check(sql, SHOP).tables_read == frozenset({"customers", "orders"})


def test_a_rename_to_a_new_name_is_reported_on_the_old_table() -> None:
    decision = check("alter table customers rename to people", SHOP)
    assert decision.tables_written == frozenset({"customers"})


@pytest.mark.parametrize(
    ("sql", "lookup"),
    [
        ("delete from orders where id = 11", True),
        ("delete from orders where 11 = id", True),
        ("delete from orders where id in (3, 11)", True),
        ("update order_items set qty = 1 where order_id = 1 and product_id = 5", True),
        ("update order_items set qty = 1 where order_id = 1", False),  # half the key
        ("delete from orders where 1 = 1", False),
        ("delete from orders where id > 0", False),
        ("delete from orders where id in (select id from orders)", False),
        ("delete from orders where id = 11 or id = 12", False),
        ("delete from orders where status = 'cancelled'", False),
        ("delete from orders", False),
        ("delete from orders where id = -1", True),
        ("delete from orders o where o.id = 1", True),
        ("delete from orders where customers.id = 1", False),  # another table's column
        ("delete from orders where id = 1 and id = 2", False),  # key column twice
        ("delete from orders where id in (" + ", ".join(map(str, range(21))) + ")", False),
        (
            "update order_items set qty = 1 where order_id in (1, 2, 3, 4, 5) and product_id in (1, 2, 3, 4, 5)",
            False,
        ),
    ],
)
def test_where_key_lookup_is_an_exact_full_key_match(sql: str, lookup: bool) -> None:
    decision = check(sql, SHOP)
    assert decision.where_key_lookup is lookup
    assert decision.has_where is (" where " in sql)


def test_a_table_without_a_known_key_is_never_a_key_lookup() -> None:
    schema = Schema(tables=frozenset({"orders"}))
    assert check("delete from orders where id = 1", schema).where_key_lookup is False


def test_mysql_upserts_and_insert_ignore() -> None:
    upsert = check(
        "insert into products (name, price, stock) values ('x', 1, 1) "
        "on duplicate key update price = 2",
        SHOP,
        dialect="mysql",
    )
    assert upsert.upsert is True
    ignore = check(
        "insert ignore into orders (customer_id, order_date, status) values (1, '2025-01-01', 'paid')",
        SHOP,
        dialect="mysql",
    )
    assert (ignore.kind, ignore.upsert) == ("insert", False)


def test_the_derived_function_allow_list_keeps_its_core_names() -> None:
    # Pinned so a sqlglot upgrade cannot shrink the list unnoticed.
    from nl2sql.gate import allowed_functions

    for dialect in ("sqlite", "mysql"):
        names = allowed_functions(dialect)
        assert {
            "count",
            "sum",
            "avg",
            "min",
            "max",
            "lower",
            "upper",
            "coalesce",
            "substring",
            "round",
            "cast",
            "row_number",
            "case",
        } <= names, dialect
    assert {"time_to_str", "group_concat", "if"} <= allowed_functions("sqlite")
    assert {"datediff", "year", "time_to_str"} <= allowed_functions("mysql")


def test_update_from_another_table_is_rejected() -> None:
    # sqlglot 30 stores FROM as "from_"; an earlier version of the gate looked up "from".
    reason = rejected(
        "update orders set status = 'x' from customers where customers.id = orders.customer_id"
    )
    assert "exactly one table" in reason


def test_every_gold_query_in_the_own_test_set_passes_the_gate() -> None:
    # The gate must never block a correct answer (slice 2.1 review: EXISTS was rejected).
    from pathlib import Path

    from nl2sql import sample_dbs
    from nl2sql.evaluation.items import gold_for, load_items

    items = load_items(Path(__file__).resolve().parents[1] / "eval/items/own_v1.jsonl")
    for item in items:
        spec = sample_dbs.DATABASES[item.db]
        schema = Schema(
            tables=frozenset(t.name for t in spec.tables),
            keys={t.name: t.primary_key for t in spec.tables},
        )
        # each engine's form (written or derived) must pass that engine's gate
        for dialect in ("sqlite", "mysql"):
            for sql in gold_for(item, dialect):
                check(sql, schema, dialect=dialect)  # raises GateRejected if blocked


def test_exists_subqueries_pass() -> None:
    sql = "select name from customers c where not exists (select 1 from orders o where o.customer_id = c.id)"
    assert check(sql, SHOP).tables_read == frozenset({"customers", "orders"})


def test_alter_table_drop_column_is_one_alter_not_a_nested_drop() -> None:
    decision = check("alter table products drop column stock", SHOP)
    assert (decision.kind, decision.schema_action) == ("schema", "alter_table")
    assert decision.tables_written == frozenset({"products"})


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*) from customers a natural join (select 'Asha Rao' as name) b",
        "select count(*) from customers natural left join orders",
        "select count(*) from customers join orders using (id)",
    ],
)
def test_natural_and_using_joins_are_rejected(sql: str) -> None:
    assert "NATURAL JOIN" in rejected(sql)


def test_the_decision_carries_the_cte_names() -> None:
    sql = "with paid as (select * from orders), big as (select * from paid) select * from big"
    assert check(sql, SHOP).cte_names == frozenset({"paid", "big"})


def test_table_names_with_backticks_or_quotes_are_rejected() -> None:
    # Slice 2.8 review: a backtick in a table name could inject into the executor's own SQL.
    assert "backticks" in rejected("create table `a``b` (x int)", "mysql")
    assert "backticks" in rejected('create table "a""b" (x int)')


def test_identifiers_with_control_characters_are_rejected() -> None:
    # 2.8c review: mysqldump writes table names raw at line start; a newline in a name could
    # smuggle a client command into a dump that undo restores.
    assert "control" in rejected("create table `a\nb` (x int)", "mysql")
    assert "control" in rejected("alter table customers add column `a\tb` int", "mysql")


def test_statement_kind_classifies_without_a_schema() -> None:
    from nl2sql.gate import GateRejected, statement_kind

    assert statement_kind("SELECT a FROM nowhere") == "read"
    assert statement_kind("WITH x AS (SELECT 1) SELECT * FROM x") == "read"
    assert statement_kind("UPDATE t SET a = 1") != "read"
    assert statement_kind("DELETE FROM t") != "read"
    with pytest.raises(GateRejected):
        statement_kind("SELEC broken FROM")
    with pytest.raises(ValueError, match="dialect"):
        statement_kind("SELECT 1", dialect="oracle")  # type: ignore[arg-type]
