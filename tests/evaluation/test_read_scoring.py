"""Read scoring (phase 1 slice 1.2; PLAN.md §7 "Metrics").

Execution accuracy compares normalised result sets, accepts more than one gold answer, and
reports wrong rows separately from wrong columns.
"""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.evaluation.items import TestItem
from nl2sql.evaluation.scoring import ReadVerdict, compare_read, normalise_value, score_read
from nl2sql.executor.sqlite_read import ReadResult


def res(columns: tuple[str, ...], *rows: tuple[object, ...], truncated: bool = False) -> ReadResult:
    return ReadResult(columns=columns, rows=tuple(rows), truncated=truncated)


# --- value normalisation ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (12.5, Decimal("12.50")),
        (8, 8.0),
        (Decimal("8.00"), 8),
        (0.1 + 0.2, 0.3),
        (dt.date(2024, 2, 29), "2024-02-29"),
        (dt.datetime(2025, 2, 1, 0, 0, 0), "2025-02-01 00:00:00"),
        (True, 1),
        (None, None),
        (float("inf"), Decimal("Infinity")),
        (1e22, Decimal("10000000000000000000000")),
        (sum([0.1] * 10), 1),
        (b"\x00\xff", bytearray(b"\x00\xff")),
    ],
)
def test_equal_values_normalise_equal(a: object, b: object) -> None:
    assert normalise_value(a) == normalise_value(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Paid", "paid"),  # case is data, not formatting
        (12.5, 12.51),
        (1e-7, 0),
        (None, 0),
        (None, ""),
        ("1", 1),
        (float("inf"), float("-inf")),
        (b"1", "1"),
        (object, "object"),
    ],
)
def test_different_values_stay_different(a: object, b: object) -> None:
    assert normalise_value(a) != normalise_value(b)


# --- result comparison -------------------------------------------------------------------------

GOLD = res(("id", "name"), (2, "Sam Lee"), (6, "Lena Vogel"))


def test_same_rows_in_another_order_are_correct_unless_order_matters() -> None:
    pred = res(("id", "name"), (6, "Lena Vogel"), (2, "Sam Lee"))
    assert compare_read(pred, [GOLD]) == ReadVerdict(correct=True, right_rows=True, matched_gold=0)
    assert compare_read(pred, [GOLD], order_matters=True).correct is False


def test_column_order_and_column_names_do_not_matter() -> None:
    pred = res(("customer", "cid"), ("Sam Lee", 2), ("Lena Vogel", 6))
    assert compare_read(pred, [GOLD]).correct is True


def test_duplicates_count() -> None:
    gold = res(("name",), ("Sam Lee",), ("Sam Lee",))
    assert compare_read(res(("name",), ("Sam Lee",)), [gold]).correct is False
    assert compare_read(res(("name",), ("Sam Lee",), ("Sam Lee",)), [gold]).correct is True


def test_extra_column_is_wrong_but_has_the_right_rows() -> None:
    pred = res(("id", "name", "city"), (2, "Sam Lee", "Leeds"), (6, "Lena Vogel", "Leeds"))
    assert compare_read(pred, [GOLD]) == ReadVerdict(
        correct=False, right_rows=True, matched_gold=None
    )


def test_missing_column_is_wrong_but_has_the_right_rows() -> None:
    pred = res(("name",), ("Sam Lee",), ("Lena Vogel",))
    assert compare_read(pred, [GOLD]) == ReadVerdict(
        correct=False, right_rows=True, matched_gold=None
    )


def test_a_missing_row_is_wrong_rows() -> None:
    pred = res(("id", "name"), (2, "Sam Lee"))
    assert compare_read(pred, [GOLD]) == ReadVerdict(
        correct=False, right_rows=False, matched_gold=None
    )


def test_any_accepted_gold_answer_counts_and_is_reported() -> None:
    other = res(("name",), ("Sam Lee",), ("Lena Vogel",))
    pred = res(("n",), ("Lena Vogel",), ("Sam Lee",))
    assert compare_read(pred, [GOLD, other]) == ReadVerdict(
        correct=True, right_rows=True, matched_gold=1
    )


def test_a_truncated_prediction_is_never_correct() -> None:
    pred = res(("id", "name"), (2, "Sam Lee"), (6, "Lena Vogel"), truncated=True)
    assert compare_read(pred, [GOLD]) == ReadVerdict(
        correct=False, right_rows=False, matched_gold=None
    )


def test_empty_results_match_each_other_in_the_pure_comparison() -> None:
    # gold_results() refuses empty gold, so this never reaches a reported score.
    assert compare_read(res(("id",)), [res(("x",))]).correct is True
    assert compare_read(res(("id",)), [res(("x",))]).right_rows is True
    assert compare_read(res(("id",)), [GOLD]).right_rows is False


def test_a_narrower_prediction_matching_only_by_content_is_not_right_rows() -> None:
    gold = res(("name", "status"), ("Ann", "paid"), ("Bob", "paid"))
    by_content = res(("s",), ("paid",), ("paid",))
    by_name = res(("STATUS",), ("paid",), ("paid",))
    assert compare_read(by_content, [gold]).right_rows is False
    assert compare_read(by_name, [gold]).right_rows is True
    prefixed = res(("orders.status",), ("paid",), ("paid",))
    assert compare_read(prefixed, [gold]).right_rows is True


def test_a_wide_prediction_with_extra_columns_beyond_the_permutation_limit() -> None:
    cols = tuple(f"c{i}" for i in range(10))
    pred = res(cols, tuple(range(10)))
    assert compare_read(pred, [res(("c0",), (0,))]).right_rows is False


def test_duplicate_or_unknown_names_cannot_be_aligned() -> None:
    gold = res(("name", "status"), ("Ann", "paid"))
    assert compare_read(res(("status", "status2"), ("paid", "x")), [gold]).right_rows is False


def test_decimal_and_float_results_from_two_engines_match() -> None:
    sqlite_style = res(("total",), (37.5,))
    mysql_style = res(("total",), (Decimal("37.50"),))
    assert compare_read(sqlite_style, [mysql_style]).correct is True


def test_compare_needs_at_least_one_gold_result() -> None:
    with pytest.raises(ValueError, match="gold"):
        compare_read(GOLD, [])


def test_very_wide_results_compare_columns_in_order_only() -> None:
    cols = tuple(f"c{i}" for i in range(12))
    row = tuple(range(12))
    assert compare_read(res(cols, row), [res(cols, row)]).correct is True
    assert compare_read(res(cols, row[::-1]), [res(cols, row)]).correct is False


# --- scoring an item against the database ------------------------------------------------------


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


def item(*gold: str, order_matters: bool = False) -> TestItem:
    return TestItem(
        id="shop-r-x",
        db="shop",
        category="read",
        question="q",
        expected_action="sql",
        gold_sql=gold,
        difficulty="easy",
        order_matters=order_matters,
    )


def test_score_read_runs_gold_through_the_read_path_and_compares(shop: Path) -> None:
    pred = res(("count",), (8,))
    assert score_read(item("select count(*) from customers"), pred, shop).correct is True


def test_score_read_catches_the_case_only_status_trap(shop: Path) -> None:
    gold = item("select count(*) from orders where lower(status) = 'paid'")
    naive = res(("n",), (6,))  # status = 'paid' misses 'Paid' and 'PAID'
    assert score_read(gold, naive, shop).correct is False


def test_score_read_fails_loudly_if_a_gold_query_does_not_run(shop: Path) -> None:
    with pytest.raises(RuntimeError, match="gold query failed"):
        score_read(item("select nope from customers"), res(("x",)), shop)


def test_score_read_refuses_gold_with_an_empty_result(shop: Path) -> None:
    with pytest.raises(RuntimeError, match="gold result is empty"):
        score_read(item("select id from customers where city = 'Atlantis'"), res(("id",)), shop)


def test_a_mysql_dialect_gold_is_scored_on_sqlite_through_its_derived_form(
    tmp_path: Path,
) -> None:
    db = sample_dbs.build_sqlite("makerspace", tmp_path / "m.db")
    item = TestItem(
        id="maker-r-x", db="makerspace", category="read", question="q", expected_action="sql",
        gold_sql=("select m.id, datediff(min(b.day), m.joined) from members m "
                  "join bookings b on b.member_id = m.id group by m.id, m.joined",),
        difficulty="hard", gold_dialect="mysql",
    )  # fmt: skip
    predicted = ReadResult(
        columns=("id", "days"),
        rows=((1, 359), (2, 518), (3, 338), (4, 136), (6, 20)),
        truncated=False,
    )
    assert score_read(item, predicted, db).correct
