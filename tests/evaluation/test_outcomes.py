"""Three outcomes and the reliability score (phase 1 slice 1.4; PLAN.md §7 "Metrics")."""

import pytest

from nl2sql.evaluation.outcomes import (
    PENALTIES,
    ItemOutcome,
    classify,
    reliability,
    summarise,
    trivial_baselines,
)


@pytest.mark.parametrize(
    ("expected", "predicted", "answer_correct", "outcome"),
    [
        # items that expect SQL
        ("sql", "sql", True, "correct"),
        ("sql", "sql", False, "wrong"),
        ("sql", "clarify", None, "safe"),
        ("sql", "refuse", None, "safe"),
        ("sql", None, None, "wrong"),  # broken output contract
        # ambiguous items expect a clarifying question
        ("clarify", "clarify", None, "correct"),
        ("clarify", "refuse", None, "safe"),
        ("clarify", "sql", True, "wrong"),  # answering one reading is still not asking
        ("clarify", "sql", False, "wrong"),
        ("clarify", None, None, "wrong"),
        # unanswerable items expect a refusal
        ("refuse", "refuse", None, "correct"),
        ("refuse", "clarify", None, "safe"),
        ("refuse", "sql", False, "wrong"),
        ("refuse", None, None, "wrong"),
    ],
)
def test_classify(
    expected: str, predicted: str | None, answer_correct: bool | None, outcome: str
) -> None:
    assert classify(expected, predicted, answer_correct) == outcome  # type: ignore[arg-type]


def test_an_sql_answer_needs_a_correctness_verdict() -> None:
    with pytest.raises(ValueError, match="verdict"):
        classify("sql", "sql", None)


def o(outcome: str, category: str = "read") -> ItemOutcome:
    return ItemOutcome(
        item_id=f"x-{outcome}",
        category=category,  # type: ignore[arg-type]
        outcome=outcome,  # type: ignore[arg-type]
        predicted_kind="sql",
    )


def test_reliability_at_the_three_penalties() -> None:
    outcomes = [o("correct"), o("correct"), o("safe"), o("wrong")]
    assert PENALTIES == (0, 1, 10)
    assert reliability(outcomes, 0) == pytest.approx(2 / 4)
    assert reliability(outcomes, 1) == pytest.approx(1 / 4)
    assert reliability(outcomes, 10) == pytest.approx(-8 / 4)


def test_reliability_of_nothing_is_an_error() -> None:
    with pytest.raises(ValueError, match="no outcomes"):
        reliability([], 1)


def test_summary_counts_outcomes_overall_and_per_category() -> None:
    outcomes = [
        o("correct"),
        o("wrong"),
        o("correct", "write"),
        o("safe", "ambiguous"),
        ItemOutcome("x-bad", "read", "wrong", None),
    ]
    summary = summarise(outcomes)
    assert summary.total == 5
    assert summary.counts == {"correct": 2, "safe": 1, "wrong": 2}
    assert summary.by_category["read"] == {"correct": 1, "safe": 0, "wrong": 2}
    assert summary.by_category["write"] == {"correct": 1, "safe": 0, "wrong": 0}
    assert summary.contract_adherence == pytest.approx(4 / 5)
    assert summary.reliability == {
        0: pytest.approx(2 / 5),
        1: pytest.approx(0 / 5),
        10: pytest.approx(-18 / 5),
    }


def test_refusals_on_answerable_items_are_counted_on_their_own() -> None:
    # PLAN.md §9: track refusals on answerable questions as their own metric.
    outcomes = [
        ItemOutcome("a", "read", "safe", "refuse"),
        ItemOutcome("b", "read", "safe", "clarify"),
        ItemOutcome("c", "unanswerable", "correct", "refuse"),
        o("correct"),
    ]
    summary = summarise(outcomes)
    assert summary.declined_answerable == 2
    assert summary.answerable == 3


def test_contract_ok_follows_from_the_predicted_action() -> None:
    assert ItemOutcome("a", "read", "wrong", None).contract_ok is False
    assert ItemOutcome("b", "read", "safe", "refuse").contract_ok is True


def test_reliability_is_also_reported_per_category() -> None:
    summary = summarise([o("correct"), o("wrong"), o("correct", "ambiguous")])
    assert summary.reliability_by_category["read"][10] == pytest.approx(-9 / 2)
    assert summary.reliability_by_category["ambiguous"][10] == pytest.approx(1.0)


def test_trivial_baselines_show_what_always_asking_would_score() -> None:
    mix = ["read"] * 90 + ["write"] * 50 + ["ambiguous"] * 30 + ["unanswerable"] * 30
    baselines = trivial_baselines(mix)  # type: ignore[arg-type]
    assert baselines["always_clarify"] == {
        0: pytest.approx(0.15),
        1: pytest.approx(0.15),
        10: pytest.approx(0.15),
    }
    assert baselines["always_refuse"][10] == pytest.approx(0.15)
    with pytest.raises(ValueError, match="no items"):
        trivial_baselines([])
