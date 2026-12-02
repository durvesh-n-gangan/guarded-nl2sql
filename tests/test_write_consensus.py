"""Write consensus (PLAN.md §4.6, phase 6 slice 6.2): write candidates are dry-run and grouped
by the rows they would change; any disagreement asks, and writes never take a majority."""

from nl2sql.consensus import Decision, StatementKind, WriteEffect, decide_write

EFFECTS = {
    "UPDATE t SET a = 2 WHERE id = 1": WriteEffect(("U", 1), "This will change a in 1 row of t."),
    "UPDATE t SET a = 2 WHERE id IN (1)": WriteEffect(("U", 1), "same rows, other text"),
    "UPDATE t SET a = 2": WriteEffect(("U", 1, 2, 3), "This will change a in 3 rows of t."),
    "DELETE FROM t WHERE id = 1": WriteEffect(("D", 1), "This will delete 1 row from t."),
    "UPDATE t SET a = 2 WHERE id = 99": WriteEffect(
        ("U",), "This will change nothing.", changes_nothing=True
    ),
}


def dry(sql: str) -> WriteEffect | str:
    if "slow" in sql:
        return "timeout"
    return EFFECTS.get(sql, "broken")


def classify(sql: str) -> StatementKind:
    return "read" if sql.upper().startswith("SELECT") else "write"


def go(*raws: str) -> Decision:
    return decide_write(list(raws), dry, classify)


def test_write_candidates_changing_the_same_rows_go_to_confirmation() -> None:
    d = go("SQL: UPDATE t SET a = 2 WHERE id = 1", "SQL: UPDATE t SET a = 2 WHERE id IN (1)",
           "SQL: UPDATE t SET a = 2 WHERE id = 1")  # fmt: skip
    assert d.kind == "confirm"
    assert d.output == "SQL: UPDATE t SET a = 2 WHERE id = 1"
    assert d.group_sizes == (3,)


def test_any_disagreement_asks_even_against_a_large_majority() -> None:
    d = go("SQL: UPDATE t SET a = 2 WHERE id = 1", "SQL: UPDATE t SET a = 2 WHERE id = 1",
           "SQL: UPDATE t SET a = 2 WHERE id = 1", "SQL: UPDATE t SET a = 2 WHERE id = 1",
           "SQL: UPDATE t SET a = 2")  # fmt: skip
    assert d.kind == "clarify"
    assert d.group_sizes == (4, 1)
    assert d.output == (
        "CLARIFY: The request can be done in more than one way, with different changes: "
        "(1) This will change a in 1 row of t. (2) This will change a in 3 rows of t. "
        "Which did you mean?"
    )


def test_candidates_that_do_not_dry_run_are_left_out_and_counted() -> None:
    d = go("SQL: UPDATE t SET a = 2 WHERE id = 1", "SQL: UPDATE nonsense", "garbled",
           "SQL: UPDATE slow", "SQL: SELECT 1")  # fmt: skip
    assert d.kind == "confirm"
    assert d.votes["broken"] == 2
    assert d.votes["timeout"] == 1
    assert d.votes["read"] == 1


def test_a_greedy_write_that_does_not_dry_run_is_kept_as_it_is() -> None:
    d = go("SQL: UPDATE nonsense", "SQL: DELETE FROM t WHERE id = 1")
    assert d.kind == "keep"
    assert d.output == "SQL: UPDATE nonsense"


def test_a_majority_of_clarify_or_refuse_candidates_gives_that_action() -> None:
    d = go("SQL: DELETE FROM t WHERE id = 1", "CLARIFY: Which row?", "CLARIFY: Which?",
           "REFUSE: no", "SQL: DELETE FROM t WHERE id = 1")  # fmt: skip
    assert d.kind == "clarify"
    assert d.output == "CLARIFY: Which row?"


def test_each_distinct_statement_is_dry_run_once() -> None:
    calls: list[str] = []

    def counting(sql: str) -> WriteEffect | str:
        calls.append(sql)
        return dry(sql)

    decide_write(["SQL: DELETE FROM t WHERE id = 1"] * 3, counting, classify)
    assert calls == ["DELETE FROM t WHERE id = 1"]


def test_a_greedy_read_is_not_this_slice_s_business() -> None:
    d = go("SQL: SELECT 1", "SQL: DELETE FROM t WHERE id = 1")
    assert d.kind == "keep"


def test_a_greedy_candidate_that_is_not_a_clean_write_is_kept() -> None:
    import pytest

    assert go("garbled", "SQL: DELETE FROM t WHERE id = 1").kind == "keep"
    assert go("CLARIFY: which?", "SQL: DELETE FROM t WHERE id = 1").kind == "keep"
    with pytest.raises(ValueError, match="candidate"):
        decide_write([], dry, classify)


def test_an_error_inside_a_dry_run_only_drops_that_candidate() -> None:
    def odd(sql: str) -> WriteEffect | str:
        if "deep" in sql:
            raise RecursionError("nested")
        return dry(sql)

    d = decide_write(["SQL: DELETE FROM t WHERE id = 1", "SQL: DELETE deep"], odd, classify)
    assert d.kind == "confirm"
    assert d.votes["broken"] == 1
    d = decide_write(["SQL: DELETE deep", "SQL: DELETE FROM t WHERE id = 1"], odd, classify)
    assert d.kind == "keep"


def test_options_that_read_the_same_also_show_their_statements() -> None:
    same = {
        "UPDATE a": WriteEffect(("x",), "This will change v in 1 row of t.", "UPDATE a"),
        "UPDATE b": WriteEffect(("y",), "This will change v in 1 row of t.", "UPDATE b"),
    }
    d = decide_write(["SQL: UPDATE a", "SQL: UPDATE b"], lambda s: same[s], classify)
    assert "(1) This will change v in 1 row of t. (statement: UPDATE a)" in d.output
    assert "(2) This will change v in 1 row of t. (statement: UPDATE b)" in d.output
    assert d.options == ("UPDATE a", "UPDATE b")


def test_long_options_are_cut() -> None:
    long = {
        "UPDATE a": WriteEffect(("x",), "This will " + "a" * 600, "UPDATE a"),
        "UPDATE b": WriteEffect(("y",), "This will " + "b" * 600, "UPDATE b"),
    }
    d = decide_write(["SQL: UPDATE a", "SQL: UPDATE b"], lambda s: long[s], classify)
    assert d.output.count("...") == 2
    assert len(d.output) < 1000


def test_a_sampled_candidate_that_changes_nothing_is_left_out_and_counted() -> None:
    """Slice 9.2: a sampled no-op does not split the group (it asked needlessly before)."""
    d = go("SQL: UPDATE t SET a = 2 WHERE id = 1", "SQL: UPDATE t SET a = 2 WHERE id = 99",
           "SQL: UPDATE t SET a = 2 WHERE id = 1")  # fmt: skip
    assert d.kind == "confirm"
    assert d.group_sizes == (2,)
    assert d.votes["no_change"] == 1


def test_a_greedy_candidate_that_changes_nothing_is_still_grouped() -> None:
    alone = go("SQL: UPDATE t SET a = 2 WHERE id = 99", "SQL: UPDATE t SET a = 2 WHERE id = 99")
    assert alone.kind == "confirm"
    assert alone.output == "SQL: UPDATE t SET a = 2 WHERE id = 99"
    against = go("SQL: UPDATE t SET a = 2 WHERE id = 99", "SQL: UPDATE t SET a = 2 WHERE id = 1")
    assert against.kind == "clarify"
    assert against.group_sizes == (1, 1)


def test_many_no_ops_still_ask() -> None:
    """Slice 9.2 review: no-ops are dropped only while the largest group outnumbers them."""
    real, noop = "SQL: UPDATE t SET a = 2 WHERE id = 1", "SQL: UPDATE t SET a = 2 WHERE id = 99"
    d = go(real, noop, noop, noop, noop)
    assert d.kind == "clarify"
    assert d.group_sizes == (4, 1)
    assert d.votes["no_change"] == 4
    assert go(real, real, noop, noop).kind == "clarify"  # 2 no-ops against a group of 2
    assert go(real, real, real, noop, noop).kind == "confirm"  # outnumbered: dropped
    mixed = go(real, noop, "SQL: UPDATE t SET a = 2", real)
    assert mixed.kind == "clarify"
    assert mixed.votes["no_change"] == 1
    assert mixed.group_sizes == (2, 1)
