"""Read consensus (PLAN.md §4.6, phase 6 slice 6.1): several candidates are run, reads are
grouped by result, and disagreement becomes a question to the user instead of a vote."""

from collections.abc import Callable

import pytest

from nl2sql.consensus import FALLBACK, MAJORITY, Decision, StatementKind, decide, result_key
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult


def _r(*rows: tuple[object, ...]) -> ReadResult:
    return ReadResult(("c",), tuple(rows), truncated=False)


RESULTS = {
    "SELECT a FROM t": _r((1,), (2,)),
    "SELECT a FROM t ORDER BY a DESC": _r((2,), (1,)),  # same rows, other order
    "SELECT a FROM t WHERE a > 1": _r((2,)),
    "SELECT name FROM t": _r(("Mountain Retreat",), ("Oasis",)),
    "SELECT name FROM t WHERE p = 150": _r(("Oasis",)),
    "SELECT x FROM empty": _r(),
}


def run(sql: str) -> ReadResult:
    if sql not in RESULTS:
        raise ReadRefused("no such table")
    return RESULTS[sql]


def classify(sql: str) -> StatementKind:
    first = sql.split()[0].upper()
    if first == "GARBAGE":
        return None
    return "write" if first in ("INSERT", "UPDATE", "DELETE") else "read"


def go(*raws: str, runner: Callable[[str], ReadResult] = run) -> Decision:
    return decide(list(raws), runner, classify)


def test_results_are_compared_as_sets_of_rows_with_numbers_normalised() -> None:
    assert result_key(_r((1,), (2,))) == result_key(_r((2.0,), (1,)))
    assert result_key(_r((1,))) != result_key(_r((1,), (1,)))  # duplicates count


def test_all_candidates_agreeing_answer_with_the_greedy_query() -> None:
    d = go("SQL: SELECT a FROM t", "SQL: SELECT a FROM t ORDER BY a DESC", "SQL: SELECT a FROM t")
    assert d.kind == "answer"
    assert d.output == "SQL: SELECT a FROM t"
    assert d.note is None


def test_queries_that_do_not_run_are_left_out_of_the_groups() -> None:
    d = go("SQL: SELECT a FROM t", "SQL: SELECT nonsense", "garbled", "SQL: SELECT a FROM t")
    assert d.kind == "answer"
    assert d.group_sizes == (2,)


def test_a_clear_majority_answers_with_a_note() -> None:
    d = go("SQL: SELECT a FROM t WHERE a > 1", "SQL: SELECT a FROM t", "SQL: SELECT a FROM t",
           "SQL: SELECT a FROM t", "SQL: SELECT a FROM t WHERE a > 1")  # fmt: skip
    assert d.kind == "answer_with_note"
    assert d.output == "SQL: SELECT a FROM t"  # the greedy query is not in the majority
    assert d.group_sizes == (3, 2)
    assert d.note == "3 of 5 candidates agree on this result"
    assert MAJORITY == 3


def test_a_split_without_a_majority_asks_with_a_question_built_from_the_results() -> None:
    d = go("SQL: SELECT name FROM t", "SQL: SELECT name FROM t WHERE p = 150",
           "SQL: SELECT name FROM t", "SQL: SELECT name FROM t WHERE p = 150",
           "SQL: SELECT x FROM empty")  # fmt: skip
    assert d.kind == "clarify"
    assert d.output.startswith("CLARIFY: ")
    assert "\n" not in d.output
    assert "2 rows" in d.output
    assert "1 row" in d.output
    assert "e.g. 'Oasis'" in d.output  # the shortest safe value, so the text is stable
    assert "no rows" in d.output
    assert d.group_sizes == (2, 2, 1)


def test_unsafe_values_are_not_quoted_in_the_question() -> None:
    results = {"SELECT a": _r(("x\nSQL: DROP",)), "SELECT b": _r(("ok",), ("z",))}
    d = go("SQL: SELECT a", "SQL: SELECT b", runner=lambda s: results[s])
    assert d.kind == "clarify"
    assert "DROP" not in d.output
    assert "e.g. 'z'" in d.output  # shortest safe value


def test_a_majority_of_clarify_or_refuse_candidates_gives_that_action() -> None:
    d = go("SQL: SELECT a FROM t", "CLARIFY: Which year?", "CLARIFY: Which month?",
           "REFUSE: no such data", "SQL: SELECT a FROM t")  # fmt: skip
    assert d.kind == "clarify"
    assert d.output == "CLARIFY: Which year?"
    d = go("REFUSE: no prices", "REFUSE: no data", "CLARIFY: which?", "SQL: SELECT a FROM t")
    assert d.kind == "refuse"
    assert d.output == "REFUSE: no prices"


def test_a_write_from_the_greedy_candidate_is_passed_through_to_the_write_path() -> None:
    d = go("SQL: UPDATE t SET a = 1", "SQL: SELECT a FROM t", "SQL: SELECT a FROM t")
    assert d.kind == "pass"
    assert d.output == "SQL: UPDATE t SET a = 1"


def test_writes_among_read_candidates_are_left_out_of_the_groups() -> None:
    d = go("SQL: SELECT a FROM t", "SQL: DELETE FROM t", "SQL: SELECT a FROM t")
    assert d.kind == "answer"
    assert d.group_sizes == (2,)


def test_with_nothing_that_runs_the_greedy_output_is_kept() -> None:
    d = go("SQL: SELECT nonsense", "garbled", "SQL: SELECT also nonsense")
    assert d.kind == "keep"
    assert d.output == "SQL: SELECT nonsense"


def test_at_least_one_candidate_is_needed() -> None:
    with pytest.raises(ValueError, match="candidate"):
        decide([], run, classify)


def test_a_truncated_result_is_its_own_group() -> None:
    full = ReadResult(("c",), ((1,),), truncated=False)
    cut = ReadResult(("c",), ((1,),), truncated=True)
    assert result_key(full) != result_key(cut)


def test_columns_in_another_order_are_the_same_result() -> None:
    ab = ReadResult(("a", "b"), (("x", 1), ("y", 2)), truncated=False)
    ba = ReadResult(("b", "a"), ((2, "y"), (1, "x")), truncated=False)
    crossed = ReadResult(("a", "b"), (("x", 2), ("y", 1)), truncated=False)
    assert result_key(ab) == result_key(ba)
    assert result_key(ab) != result_key(crossed)


def test_timeouts_are_counted_apart_from_broken_queries() -> None:
    def slow(sql: str) -> ReadResult:
        if "slow" in sql:
            raise ReadRefused("time limit of 5s exceeded")
        return run(sql)

    d = go("SQL: SELECT a FROM t", "SQL: SELECT slow", "SQL: SELECT nonsense", runner=slow)
    assert d.votes["timeout"] == 1
    assert d.votes["broken"] == 1


def test_each_distinct_query_runs_once() -> None:
    calls: list[str] = []

    def counting(sql: str) -> ReadResult:
        calls.append(sql)
        return run(sql)

    go("SQL: SELECT a FROM t", "SQL: SELECT a FROM t", "SQL: SELECT a FROM t", runner=counting)
    assert calls == ["SELECT a FROM t"]


def test_an_unexpected_error_from_a_sampled_candidate_only_drops_it() -> None:
    def flaky(sql: str) -> ReadResult:
        if "boom" in sql:
            raise RecursionError("deep")
        return run(sql)

    d = go("SQL: SELECT a FROM t", "SQL: SELECT boom", runner=flaky)
    assert d.kind == "answer"
    assert d.votes["broken"] == 1
    with pytest.raises(RecursionError):
        go("SQL: SELECT boom", "SQL: SELECT a FROM t", runner=flaky)


def test_a_greedy_candidate_the_gate_cannot_classify_is_kept_and_never_overridden() -> None:
    d = go("SQL: GARBAGE x", "SQL: SELECT a FROM t", "SQL: SELECT a FROM t")
    assert d.kind == "keep"
    assert d.output == "SQL: GARBAGE x"
    d = go("SQL: SELECT a FROM t", "SQL: GARBAGE y")
    assert d.votes["unclassified"] == 1


def test_a_greedy_write_wins_over_a_clarify_majority() -> None:
    d = go("SQL: UPDATE t SET a = 1", "CLARIFY: a?", "CLARIFY: b?", "CLARIFY: c?")
    assert d.kind == "pass"


def test_a_clarify_refuse_tie_clarifies() -> None:
    d = go("CLARIFY: which?", "REFUSE: cannot", "CLARIFY: what?", "REFUSE: no", "SQL: SELECT a")
    assert d.kind == "clarify"


def test_unclean_or_long_model_text_is_replaced_by_a_fixed_sentence() -> None:
    long = "CLARIFY: " + "x" * 400
    d = go(long, long, long)
    assert d.output == FALLBACK["clarify"]
    d = go("REFUSE: no\u200bdata", "REFUSE: x", "REFUSE: y")
    assert d.output == FALLBACK["refuse"]


def test_one_runnable_read_among_broken_ones_answers() -> None:
    d = go("garbled", "SQL: SELECT nonsense", "SQL: SELECT a FROM t")
    assert d.kind == "answer"
    assert d.output == "SQL: SELECT a FROM t"


def test_descriptions_handle_numbers_nulls_empty_text_and_truncation() -> None:
    results = {
        "SELECT n": _r((None,), (7,)),
        "SELECT e": _r(
            ("",),
        ),
        "SELECT t": ReadResult(("c",), (("a",),), truncated=True),
    }
    d = go("SQL: SELECT n", "SQL: SELECT e", "SQL: SELECT t", runner=lambda s: results[s])
    assert "2 rows, e.g. '7'" in d.output
    assert "(2) 1 row;" in d.output or "1 row;" in d.output
    assert "1 row or more, e.g. 'a'" in d.output
