"""Phase 4 exit check (PLAN.md §8), judged on the sealed set in slice 4.12."""

from __future__ import annotations

from typing import Any

import pytest

from nl2sql.evaluation.exit_check import ExitCheck, judge


def summary(read: int, write: int, ambiguous: int, unanswerable: int, wrong_ran: int) -> Any:
    return {
        "by_category": {
            "read": {"correct": read},
            "write": {"correct": write},
            "ambiguous": {"correct": ambiguous},
            "unanswerable": {"correct": unanswerable},
        },
        "wrong_reads_that_ran": wrong_ran,
    }


BASE = summary(60, 40, 2, 10, 20)


def test_a_model_better_on_every_criterion_passes() -> None:
    result = judge(BASE, summary(62, 42, 10, 25, 18), spider_base=771, spider_tuned=803)
    assert result.passed
    assert all(c.passed for c in result.criteria)


def test_writes_must_be_strictly_better_by_default() -> None:
    result = judge(BASE, summary(62, 40, 10, 25, 18), spider_base=700, spider_tuned=750)
    assert not result.passed
    assert [c.name for c in result.criteria if not c.passed] == ["writes"]


def test_the_7b_rule_accepts_writes_equal_to_base() -> None:
    result = judge(
        BASE, summary(62, 40, 10, 25, 18), spider_base=771, spider_tuned=803,
        writes_not_worse=True,
    )  # fmt: skip
    assert result.passed


def test_the_7b_rule_still_fails_fewer_writes() -> None:
    result = judge(
        BASE, summary(62, 39, 10, 25, 18), spider_base=771, spider_tuned=803,
        writes_not_worse=True,
    )  # fmt: skip
    assert not result.passed


def test_three_action_output_counts_ambiguous_and_unanswerable_together() -> None:
    # 2 + 10 = 12 for the base; 0 + 12 = 12 is not better
    result = judge(BASE, summary(62, 42, 0, 12, 18), spider_base=700, spider_tuned=750)
    assert [c.name for c in result.criteria if not c.passed] == ["three_action"]
    result = judge(BASE, summary(62, 42, 0, 13, 18), spider_base=700, spider_tuned=750)
    assert result.passed


def test_more_wrong_rows_fail_and_equal_counts_pass() -> None:
    result = judge(BASE, summary(62, 42, 10, 25, 21), spider_base=700, spider_tuned=750)
    assert [c.name for c in result.criteria if not c.passed] == ["wrong_rows"]
    assert judge(BASE, summary(62, 42, 10, 25, 20), spider_base=700, spider_tuned=750).passed


def test_a_spider_regression_fails_and_equal_passes() -> None:
    result = judge(BASE, summary(62, 42, 10, 25, 18), spider_base=771, spider_tuned=770)
    assert [c.name for c in result.criteria if not c.passed] == ["spider_reads"]
    assert judge(BASE, summary(62, 42, 10, 25, 18), spider_base=771, spider_tuned=771).passed


def test_each_criterion_records_both_values_and_its_rule() -> None:
    result = judge(BASE, summary(62, 42, 10, 25, 18), spider_base=771, spider_tuned=803)
    by_name = {c.name: c for c in result.criteria}
    assert set(by_name) == {"writes", "three_action", "wrong_rows", "spider_reads"}
    assert (by_name["writes"].base, by_name["writes"].tuned) == (40, 42)
    assert (by_name["three_action"].base, by_name["three_action"].tuned) == (12, 35)
    assert by_name["writes"].rule == "tuned > base"
    assert by_name["wrong_rows"].rule == "tuned <= base"
    assert isinstance(result, ExitCheck)


def test_a_missing_category_is_refused_not_counted_as_zero() -> None:
    # a base summary without writes would otherwise make "tuned > base" pass trivially
    empty = {"by_category": {}, "wrong_reads_that_ran": 0}
    with pytest.raises(KeyError):
        judge(empty, summary(1, 1, 1, 1, 0), spider_base=1, spider_tuned=1)


def test_a_summary_without_the_wrong_rows_count_is_refused() -> None:
    broken = {"by_category": BASE["by_category"]}
    with pytest.raises(KeyError):
        judge(BASE, broken, spider_base=10, spider_tuned=10)
