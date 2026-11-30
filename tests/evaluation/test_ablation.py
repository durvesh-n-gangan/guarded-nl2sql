"""Phase 5 keep rule (slice list approved 30 Nov): an addition to the context is kept only if
correct answers rise in the paired comparison and wrong-row reads do not rise."""

import pytest

from nl2sql.evaluation.ablation import compare


def answers(*outcomes: str) -> dict[str, str]:
    return {f"q{i}": o for i, o in enumerate(outcomes)}


def test_more_correct_and_no_more_wrong_rows_is_kept() -> None:
    before = answers("correct", "wrong", "does_not_run", "correct")
    after = answers("correct", "correct", "correct", "correct")
    c = compare(before, after)
    assert (c.correct_before, c.correct_after) == (2, 4)
    assert (c.gained, c.lost) == (2, 0)
    assert (c.wrong_rows_before, c.wrong_rows_after) == (1, 0)
    assert c.kept
    assert c.p_value == pytest.approx(0.5)


def test_a_gain_that_adds_wrong_rows_is_not_kept() -> None:
    before = answers("does_not_run", "does_not_run", "correct", "contract")
    after = answers("correct", "wrong", "correct", "wrong")
    c = compare(before, after)
    assert (c.gained, c.lost) == (1, 0)
    assert (c.wrong_rows_before, c.wrong_rows_after) == (0, 2)
    assert not c.kept


def test_equal_correct_counts_are_not_kept_even_when_items_swap() -> None:
    c = compare(answers("correct", "wrong"), answers("wrong", "correct"))
    assert (c.gained, c.lost) == (1, 1)
    assert not c.kept
    assert c.p_value == 1.0


def test_the_two_runs_must_answer_the_same_questions() -> None:
    with pytest.raises(ValueError, match="same questions"):
        compare(answers("correct"), answers("correct", "correct"))
