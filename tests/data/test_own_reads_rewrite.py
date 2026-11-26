"""Rewriting the unnatural questions of the kept own reads (slice 4.8; user, 27 Nov: "Rewrite
questions first"), with a scripted fake teacher.

The gold never changes. A flagged question gets new wording only if the candidate passes the
same lint, states every value, and a round trip through the executor returns the gold result
and not a naive one. A hard-flagged example with no accepted candidate is dropped; a soft one
keeps its question.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from nl2sql.data.own_reads_rewrite import (
    HARD,
    apply_rewrites,
    load_decisions,
    question_problems,
    rewrite,
)
from nl2sql.data.records import Example

from .conftest import build
from .test_own_reads import SHOP

ANTI = (
    "SELECT name FROM customers WHERE NOT EXISTS(SELECT 1 FROM orders "
    "WHERE orders.customer_id = customers.id AND orders.total = 30)"
)
ANTI_NAIVE = (
    "SELECT DISTINCT customers.name FROM customers JOIN orders "
    "ON orders.customer_id = customers.id WHERE NOT orders.total = 30"
)
LEFT = (
    "SELECT c.name, count(o.id) FROM customers AS c LEFT JOIN orders AS o "
    "ON o.customer_id = c.id GROUP BY c.id"
)
LEFT_NAIVE = (
    "SELECT c.name, count(o.id) FROM customers AS c JOIN orders AS o "
    "ON o.customer_id = c.id GROUP BY c.id"
)


@pytest.mark.parametrize(
    ("question", "problem"),
    [
        ("Which customers never ordered in 'York'?", "quoted value"),
        ("Which customers have no order with customer_id 3?", "identifier"),
        ("Which institutions never had an author with authID 51?", "identifier"),
        ("Which games did the student with StuID 1001 play?", "identifier"),
        ("What is the share of orders as a decimal?", "decimal cue"),
        ("How many activities does the faculty member with ID 1082 do?", "id number"),
        ("For each customer, show the count of orders, even those without any.", "template"),
    ],
)
def test_the_lint_names_each_problem(question: str, problem: str) -> None:
    assert problem in question_problems(question)


@pytest.mark.parametrize(
    "question",
    [
        "Which customers have never placed an order of 30?",
        "What are the names of people's friends who don't live in York?",
        "List every customer with how many orders they placed, showing 0 for none.",
        "Which iPhone models are sold in every market?",
    ],
)
def test_a_natural_question_has_no_problem(question: str) -> None:
    assert question_problems(question) == ()


def test_only_the_template_is_soft() -> None:
    assert "template" not in HARD
    assert {"quoted value", "identifier", "decimal cue", "id number"} <= HARD


class Rewriter:
    """Rewrite candidates in order, and round trips by question."""

    def __init__(self, candidates: list[str], back: dict[str, str]):
        self.candidates, self.back = list(candidates), back
        self.systems: list[str] = []

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        self.systems.append(system)
        if "reword" in system:
            return self.candidates.pop(0) if self.candidates else ""
        question = user.rsplit("Request: ", 1)[1].strip()
        return self.back.get(question, "SQL: SELECT 1")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    build(tmp_path / "data" / "dbs" / "shop" / "shop.sqlite", SHOP)
    return tmp_path / "data"


def _example(example_id: str, question: str, pattern: str = "anti_join") -> Example:
    target, naive = (ANTI, ANTI_NAIVE) if pattern == "anti_join" else (LEFT, LEFT_NAIVE)
    return Example(id=example_id, source="own-read", db_id="shop", db_path="dbs/shop/shop.sqlite",
                   question=question, category="read", action="sql", target=target,
                   meta={"pattern": pattern, "naive": [naive], "round_trip_sql": target})  # fmt: skip


QUOTED = "Which customers never placed an order with a total of '30'?"
GOOD = "Which customers have never placed an order totalling 30?"


def _run(root: Path, teacher: Rewriter, examples: list[Example]) -> dict[str, dict[str, Any]]:
    out = root / "work" / "rewrite.jsonl"
    rewrite(teacher, examples, root, out, candidates=3)
    return load_decisions(out)[1]


def test_an_unflagged_question_is_left_alone_without_asking(root: Path) -> None:
    teacher = Rewriter([], {})
    rows = _run(root, teacher, [_example("a", GOOD)])
    assert rows["a"]["status"] == "unflagged"
    assert teacher.systems == []


def test_a_flagged_question_is_rewritten_when_the_round_trip_gives_the_gold(root: Path) -> None:
    teacher = Rewriter([GOOD], {GOOD: f"SQL: {ANTI}"})
    rows = _run(root, teacher, [_example("a", QUOTED)])
    assert rows["a"]["status"] == "rewritten"
    assert rows["a"]["question"] == GOOD
    assert rows["a"]["problems"] == ["quoted value"]


def test_a_candidate_with_a_problem_or_a_lost_value_is_refused(root: Path) -> None:
    lost = "Which customers have never placed a big order?"
    teacher = Rewriter([QUOTED, lost, GOOD], {lost: f"SQL: {ANTI}", GOOD: f"SQL: {ANTI}"})
    rows = _run(root, teacher, [_example("a", QUOTED)])
    assert rows["a"]["status"] == "rewritten"
    assert [t["reason"] for t in rows["a"]["tried"]] == ["lint: quoted value", "values not in question", "accepted"]  # fmt: skip


def test_a_round_trip_that_gives_the_naive_result_is_refused(root: Path) -> None:
    teacher = Rewriter([GOOD], {GOOD: f"SQL: {ANTI_NAIVE}"})
    rows = _run(root, teacher, [_example("a", QUOTED)])
    assert rows["a"]["status"] == "dropped"
    assert rows["a"]["tried"][0]["reason"] == "round trip gives the naive result"


def test_sql_words_and_unrunnable_round_trips_are_refused(root: Path) -> None:
    null = "Which customers whose order total is not null never spent 30?"
    teacher = Rewriter([null, GOOD], {GOOD: "SQL: DROP TABLE orders"})
    rows = _run(root, teacher, [_example("a", QUOTED)])
    assert [t["reason"] for t in rows["a"]["tried"]] == ["question uses SQL words", "round trip differs"]  # fmt: skip


def test_a_soft_flagged_question_keeps_its_wording_when_no_candidate_passes(root: Path) -> None:
    soft = "For each customer, show the name and the count of orders, even those without any."
    teacher = Rewriter([], {})
    rows = _run(root, teacher, [_example("b", soft, "left_join_count")])
    assert rows["b"]["status"] == "kept"
    assert "show 0" in teacher.systems[0] or "zero" in teacher.systems[0]


def test_rewriting_resumes_without_asking_again(root: Path) -> None:
    teacher = Rewriter([GOOD], {GOOD: f"SQL: {ANTI}"})
    _run(root, teacher, [_example("a", QUOTED)])
    again = Rewriter([], {})
    rows = _run(root, again, [_example("a", QUOTED)])
    assert rows["a"]["status"] == "rewritten"
    assert again.systems == []


SOFT_NEW = "How many orders has each customer placed? Show 0 for those with none."


def _accepted(example_id: str, question: str, problems: list[str], back: str) -> dict[str, Any]:
    return {"id": example_id, "status": "rewritten", "question": question, "problems": problems,
            "round_trip_sql": back,
            "tried": [{"question": question, "reason": "accepted", "round_trip_sql": back}]}  # fmt: skip


def test_apply_rewrites_replaces_reverts_and_drops(root: Path) -> None:
    examples = [_example("a", QUOTED), _example("b", QUOTED), _example("c", GOOD),
                _example("d", "For each customer, the count, even those without any.", "left_join_count"),
                _example("e", QUOTED)]  # fmt: skip
    rows = {
        "a": _accepted("a", GOOD, ["quoted value"], ANTI),
        "b": {"id": "b", "status": "dropped", "problems": ["quoted value"]},
        "c": {"id": "c", "status": "unflagged", "problems": []},
        "d": _accepted("d", SOFT_NEW, ["template"], LEFT),
        "e": _accepted("e", GOOD, ["quoted value"], ANTI),
    }  # fmt: skip
    review = {"d": "meaning: changed", "e": "meaning: changed"}
    kept, dropped = apply_rewrites(examples, rows, review)
    by_id = {e.id: e for e in kept}
    assert set(by_id) == {"a", "c", "d"}
    assert by_id["a"].question == GOOD
    assert by_id["a"].meta["original_question"] == QUOTED
    assert by_id["a"].target == ANTI  # the gold never changes
    assert by_id["d"].question == examples[3].question  # soft: back to the old wording
    assert by_id["d"].meta["rejected_rewrite"] == SOFT_NEW
    assert {d.id: d.reason for d in dropped} == {
        "b": "no accepted rewrite",
        "e": "review: meaning: changed",
    }


def test_apply_rewrites_refuses_a_missing_decision_or_an_unknown_review_id(root: Path) -> None:
    with pytest.raises(ValueError, match="no rewrite decision"):
        apply_rewrites([_example("a", QUOTED)], {}, {})
    rows = {"a": {"id": "a", "status": "unflagged", "problems": []}}
    with pytest.raises(ValueError, match="not rewritten"):
        apply_rewrites([_example("a", QUOTED)], rows, {"a": "meaning: changed"})


def test_a_quoted_reply_loses_only_a_matched_pair_of_quotes(root: Path) -> None:
    # stripping quote characters from the ends turned "in 'AKW'" into "in 'AKW", which the
    # quote lint no longer saw (mle-reviewer)
    stray = "Which customers never placed an order with a total of '30'"
    wrapped = f'"{GOOD}"'
    teacher = Rewriter([stray, wrapped], {GOOD: f"SQL: {ANTI}"})
    rows = _run(root, teacher, [_example("a", QUOTED)])
    assert rows["a"]["tried"][0]["reason"] == "lint: quoted value"
    assert rows["a"]["question"] == GOOD


def test_an_identifier_shaped_value_from_the_query_is_not_flagged() -> None:
    question = "Which shops never sold anything to McDonald?"
    assert question_problems(question) == ("identifier",)
    assert question_problems(question, ["McDonald"]) == ()


def test_a_cache_written_under_other_settings_is_refused(root: Path) -> None:
    out = root / "work" / "rewrite.jsonl"
    rewrite(Rewriter([], {}), [_example("c", GOOD)], root, out, config={"teacher": "a"})
    with pytest.raises(ValueError, match="other settings"):
        rewrite(Rewriter([], {}), [_example("c", GOOD)], root, out, config={"teacher": "b"})
    with pytest.raises(ValueError, match="unknown ids"):
        rewrite(Rewriter([], {}), [_example("z", GOOD)], root, out, config={"teacher": "a"})


def test_a_torn_last_line_is_cut_and_redone(root: Path) -> None:
    out = root / "work" / "rewrite.jsonl"
    rewrite(Rewriter([], {}), [_example("c", GOOD)], root, out)
    with out.open("a") as f:
        f.write('{"id": "a", "sta')
    teacher = Rewriter([GOOD], {GOOD: f"SQL: {ANTI}"})
    rewrite(teacher, [_example("c", GOOD), _example("a", QUOTED)], root, out)
    assert load_decisions(out)[1]["a"]["status"] == "rewritten"


def test_a_question_whose_gold_is_empty_is_dropped_without_asking(root: Path) -> None:
    empty = ANTI.replace("= 30", "= 999").replace("NOT EXISTS", "EXISTS")
    example = Example.from_dict({**json.loads(_example("a", QUOTED).to_json()), "target": empty})
    teacher = Rewriter([GOOD], {})
    rows = _run(root, teacher, [example])
    assert (rows["a"]["status"], rows["a"]["why"]) == ("dropped", "empty gold")
    assert teacher.systems == []


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ({"id": "a", "status": "rewriten", "problems": []}, "unknown status"),
        (
            {**_accepted("a", GOOD, ["quoted value"], ANTI), "question": "Other?"},
            "not the accepted",
        ),
        (_accepted("a", QUOTED, ["quoted value"], ANTI), "fails the lint"),
    ],
)
def test_apply_rewrites_checks_each_decision_again(
    root: Path, row: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        apply_rewrites([_example("a", QUOTED)], {"a": row}, {})
