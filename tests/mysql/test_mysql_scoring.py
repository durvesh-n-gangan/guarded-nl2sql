"""Scoring answers on MySQL (phase 4 slice 4.6; PLAN.md §7: the own test set runs on MySQL).

The model writes SQLite SQL (its training dialect); each answer is transpiled with sqlglot and
run only through the MySQL executor: reads on the read account, row changes as a rolled-back
dry run, schema changes on the executor's scratch copy. Gold queries run the same way.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from nl2sql.evaluation.items import TestItem
from nl2sql.evaluation.mysql_scoring import MySQLScorer, TranspileError, score_item_mysql, to_mysql
from nl2sql.mysql_setup import connect

from .conftest import ENV

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")


@pytest.fixture
def scorer(env: dict[str, str]) -> Iterator[MySQLScorer]:
    with MySQLScorer(env, {"shop", "clinic"}) as s:
        yield s


def read_item(gold: str, *, db: str = "shop", dialect: str = "sqlite") -> TestItem:
    return TestItem(
        id=f"{db}-r-x", db=db, category="read", question="q", expected_action="sql",
        gold_sql=(gold,), difficulty="easy", gold_dialect=dialect,  # type: ignore[arg-type]
    )  # fmt: skip


def write_item(gold: str, kind: str = "update", db: str = "shop") -> TestItem:
    return TestItem(
        id=f"{db}-w-x", db=db, category="write", question="q", expected_action="sql",
        gold_sql=(gold,), write_kind=kind,  # type: ignore[arg-type]
    )  # fmt: skip


def project_databases(env: dict[str, str]) -> set[str]:
    con = connect("admin", env)
    try:
        with con.cursor() as cur:
            cur.execute("show databases like 'nl2sql\\_eval%'")
            return {str(r[0]) for r in cur.fetchall()}
    finally:
        con.close()


# --- transpiling the model's SQLite answer -----------------------------------------------------


def test_sqlite_answers_are_transpiled_to_mysql() -> None:
    assert to_mysql("select strftime('%Y', order_date) from orders") == (
        "SELECT DATE_FORMAT(order_date, '%Y') FROM orders"
    )


def test_text_that_is_not_sql_is_a_transpile_error() -> None:
    with pytest.raises(TranspileError):
        to_mysql("select (( from")


# --- reads ---------------------------------------------------------------------------------------


def test_a_right_read_scores_correct_on_mysql(scorer: MySQLScorer) -> None:
    item = read_item("select name from customers where email is null")
    result = scorer.score_read(item, "select name from customers where email is null")
    assert result.verdict is not None
    assert result.verdict.correct
    assert result.mysql_sql == "SELECT name FROM customers WHERE email IS NULL"


def test_integer_division_differs_between_the_engines(scorer: MySQLScorer) -> None:
    """MySQL's / is exact division, so the SQLite integer-division trap does not fire there:
    the same answer can be wrong on SQLite and right on MySQL. Reported per engine."""
    item = read_item(
        "select 100.0 * sum(case when product_id = 5 then qty else 0 end) / sum(qty) "
        "from order_items"
    )
    answer = (
        "select 100 * sum(case when product_id = 5 then qty else 0 end) / sum(qty) from order_items"
    )
    result = scorer.score_read(item, answer)
    assert result.verdict is not None
    assert result.verdict.correct


def test_a_wrong_read_scores_wrong_with_right_rows_recorded(scorer: MySQLScorer) -> None:
    item = read_item("select name from customers where city = 'Leeds'")
    result = scorer.score_read(item, "select name, email from customers where city = 'Leeds'")
    assert result.verdict is not None
    assert not result.verdict.correct
    assert result.verdict.right_rows


def test_a_write_on_the_read_path_is_refused_and_scored_wrong(scorer: MySQLScorer) -> None:
    item = read_item("select count(*) from orders")
    result = scorer.score_read(item, "delete from orders")
    assert result.verdict is None
    assert "not a read" in result.error


def test_an_untranspilable_answer_is_recorded_apart(scorer: MySQLScorer) -> None:
    result = scorer.score_read(read_item("select count(*) from orders"), "select (( from")
    assert result.verdict is None
    assert result.transpile_failed


def test_a_mysql_dialect_gold_runs_as_written(scorer: MySQLScorer) -> None:
    item = read_item(
        "select datediff(max(order_date), min(order_date)) from orders", dialect="mysql"
    )
    answer = "select cast(julianday(max(order_date)) - julianday(min(order_date)) as integer) from orders"
    result = scorer.score_read(item, answer)
    assert result.verdict is None
    assert result.error


# --- writes --------------------------------------------------------------------------------------


def test_a_row_change_with_the_same_effect_is_correct(scorer: MySQLScorer) -> None:
    item = write_item("update orders set status = 'paid' where status in ('Paid', 'PAID')")
    verdict = scorer.score_write(
        item, "update orders set status = 'paid' where lower(status) = 'paid'"
    )
    assert verdict.correct
    assert verdict.ran
    assert verdict.changed


def test_inserts_get_the_same_ids_on_fresh_copies(scorer: MySQLScorer) -> None:
    gold = "insert into orders (customer_id, order_date, status) values (7, '2025-06-10', 'paid')"
    verdict = scorer.score_write(write_item(gold, "insert"), gold)
    assert verdict.correct


def test_a_price_change_fires_the_audit_trigger_and_ignores_its_timestamp(
    scorer: MySQLScorer,
) -> None:
    item = write_item("update products set price = price * 1.2 where category = 'green'")
    assert scorer.score_write(
        item, "update products set price = price + price * 0.2 where category = 'green'"
    ).correct
    wrong = scorer.score_write(item, "update products set price = price * 1.2 where id = 1")
    assert not wrong.correct
    assert wrong.differing == ("audit_log", "products")


def test_a_cascade_is_part_of_the_effect(scorer: MySQLScorer) -> None:
    item = write_item("delete from appointments where id = 2", "delete", db="clinic")
    assert scorer.score_write(
        item, "delete from appointments where patient_id = 2 and doctor_id = 2 and status = 'done'"
    ).correct


def test_datetime_without_seconds_is_the_same_value_on_mysql(scorer: MySQLScorer) -> None:
    item = write_item(
        "update appointments set starts_at = '2025-03-02 08:15:00' where id = 7", db="clinic"
    )
    assert scorer.score_write(
        item, "update appointments set starts_at = '2025-03-02 08:15' where id = 7"
    ).correct


@pytest.mark.parametrize(
    ("answer", "correct"),
    [("alter table products add column origin varchar(50)", True),
     ("alter table products add origin text default null", True),
     ("alter table products add column origin varchar(20) default 'UK'", False),
     ("alter table products add column origin integer", False)],
)  # fmt: skip
def test_schema_changes_compare_by_kind(scorer: MySQLScorer, answer: str, correct: bool) -> None:
    item = write_item("alter table products add column origin text", "schema")
    verdict = scorer.score_write(item, answer)
    assert verdict.correct is correct
    assert verdict.ran


def test_a_missing_primary_key_is_a_different_schema(scorer: MySQLScorer) -> None:
    item = write_item("create table rooms (id integer primary key, name text not null)", "schema")
    assert scorer.score_write(
        item, "create table rooms (id int primary key, name varchar(40) not null)"
    ).correct
    assert not scorer.score_write(
        item, "create table rooms (id int, name varchar(40) not null)"
    ).correct


def test_a_read_on_a_write_item_runs_but_changes_nothing(scorer: MySQLScorer) -> None:
    verdict = scorer.score_write(
        write_item("delete from orders where id = 11", "delete"), "select 1"
    )
    assert not verdict.correct
    assert verdict.ran
    assert not verdict.changed


def test_a_refused_write_did_not_run_and_says_why(scorer: MySQLScorer) -> None:
    verdict = scorer.score_write(write_item("delete from orders where id = 11", "delete"),
                                 "delete from orders where id = 11; drop table orders")  # fmt: skip
    assert not verdict.correct
    assert not verdict.ran
    assert verdict.error


def test_a_gold_that_changes_nothing_is_a_test_set_error(scorer: MySQLScorer) -> None:
    with pytest.raises(RuntimeError, match="changes nothing"):
        scorer.score_write(write_item("delete from orders where id = 999", "delete"), "select 1")


def test_every_scratch_database_is_dropped(env: dict[str, str]) -> None:
    with MySQLScorer(env, {"shop"}) as s:
        s.score_write(
            write_item("delete from orders where id = 11", "delete"),
            "delete from orders where id = 11",
        )
        assert project_databases(env)  # the read copy exists while scoring
    assert project_databases(env) == set()


def test_a_gold_read_that_fails_or_is_empty_on_mysql_is_a_test_set_error(
    scorer: MySQLScorer,
) -> None:
    with pytest.raises(RuntimeError, match="gold query failed on MySQL"):
        scorer.score_read(
            read_item("select julianday(order_date) from orders", dialect="mysql"), "select 1"
        )
    with pytest.raises(RuntimeError, match="empty"):
        scorer.score_read(read_item("select id from orders where id = 999"), "select 1")


def test_an_untranspilable_write_did_not_run(scorer: MySQLScorer) -> None:
    verdict = scorer.score_write(
        write_item("delete from orders where id = 11", "delete"), "delete (("
    )
    assert not verdict.ran
    assert verdict.error.startswith("transpile")


# --- one item, from the model's raw output ------------------------------------------------------


def test_score_item_mysql_runs_the_answer_and_classifies_it(scorer: MySQLScorer) -> None:
    read = read_item("select count(*) from orders")
    outcome, extra = score_item_mysql(read, "SQL: select count(*) from orders", scorer)
    assert outcome.outcome == "correct"
    assert extra["mysql_sql"] == "SELECT COUNT(*) FROM orders"
    write = write_item("delete from orders where id = 11", "delete")
    outcome, extra = score_item_mysql(write, "SQL: delete from orders where id = 11", scorer)
    assert outcome.outcome == "correct"
    assert extra["ran"]


def test_score_item_mysql_classifies_without_running_sql(scorer: MySQLScorer) -> None:
    ambiguous = TestItem(
        id="shop-a-x", db="shop", category="ambiguous", question="q",
        expected_action="clarify", gold_sql=(),
    )  # fmt: skip
    assert score_item_mysql(ambiguous, "CLARIFY: which one?", scorer)[0].outcome == "correct"
    assert score_item_mysql(ambiguous, "SQL: select 1", scorer)[0].outcome == "wrong"
    broken, extra = score_item_mysql(read_item("select 1"), "no contract line", scorer)
    assert broken.outcome == "wrong"
    assert extra["detail"].startswith("contract")


def test_a_transpile_failure_is_counted_on_the_item(scorer: MySQLScorer) -> None:
    outcome, extra = score_item_mysql(
        read_item("select count(*) from orders"), "SQL: select (( from", scorer
    )
    assert outcome.outcome == "wrong"
    assert extra["transpile_failed"]


def test_scratch_databases_left_by_a_killed_run_are_dropped(env: dict[str, str]) -> None:
    from nl2sql.evaluation.mysql_scoring import drop_stale_eval_databases
    from nl2sql.mysql_setup import build_mysql

    left = build_mysql("shop", env, "nl2sql_evalw_leftover")
    other = build_mysql("shop", env, "nl2sql_t_keepme_0")
    try:
        assert left in drop_stale_eval_databases(env)
        assert project_databases(env) == set()
        con = connect("admin", env)
        try:
            with con.cursor() as cur:
                cur.execute("show databases like 'nl2sql\\_t\\_keepme\\_0'")
                assert cur.fetchone() is not None  # other project databases are left alone
        finally:
            con.close()
    finally:
        from nl2sql.mysql_setup import drop_mysql

        drop_mysql(other, env)
