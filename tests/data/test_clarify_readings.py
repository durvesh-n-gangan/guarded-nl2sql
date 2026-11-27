"""Clarify v3 (slice 4.9, PLAN.md §5 mix change step 3): ambiguous questions whose two readings
both run and differ, with a scripted fake teacher.

A group is kept only if both readings are reads that run through the executor, return rows and
differ; each specific question round-trips to its own reading and not the other; the vague
question passes the lint (no cue phrase, no column names, no SQL words). A kept group gives one
clarify example and two contrast reads. The teacher's own answer to the vague question is
recorded, never used to keep or drop.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nl2sql.data.clarify_readings import (
    SOURCE,
    Proposal,
    check_group,
    column_phrases,
    cue_problem,
    distinct_only,
    generate,
    names_both,
    numeric_facts,
    parse_proposals,
    threshold_problem,
    tie_at_top,
)
from nl2sql.data.records import Example
from nl2sql.data.schema_text import read_schema, render

from .conftest import build
from .test_own_reads import SHOP

A_SQL = "SELECT id FROM orders WHERE total >= 30"
B_SQL = "SELECT id FROM orders WHERE items >= 3"
GOOD = Proposal(
    question="Which orders are large?",
    a_question="Which orders have a total of at least 30?",
    a_sql=A_SQL,
    b_question="Which orders have at least 3 items?",
    b_sql=B_SQL,
    clarify="Large by total amount or by number of items?",
)


def block(p: Proposal) -> str:
    return (
        f"QUESTION: {p.question}\nREADING A: {p.a_question}\nSQL A: {p.a_sql}\n"
        f"READING B: {p.b_question}\nSQL B: {p.b_sql}\nCLARIFY: {p.clarify}\n"
    )


class Teacher:
    """Proposes scripted blocks; answers round trips by question; answers the run-time prompt
    (the self-check) with ``check``."""

    def __init__(
        self,
        proposals: list[Proposal] | None = None,
        answers: dict[str, str] | None = None,
        check: str = "CLARIFY: Which one?",
        judge: str = "ASK",
    ) -> None:
        self.proposals = proposals if proposals is not None else [GOOD]
        self.answers = (
            answers if answers is not None else {GOOD.a_question: A_SQL, GOOD.b_question: B_SQL}
        )
        self.check = check
        self.judge = judge
        self.calls: list[str] = []

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        if "two readings" in system:
            self.calls.append("propose")
            return "\n".join(block(p) for p in self.proposals)
        if "careful analyst" in system:
            self.calls.append("judge")
            return self.judge
        if "Request: " in user:
            self.calls.append("round trip")
            sql = self.answers.get(user.rsplit("Request: ", 1)[-1])
            return f"SQL: {sql}" if sql else "SQL: SELECT 1"
        self.calls.append("check")
        return self.check


@pytest.fixture
def root(tmp_path: Path) -> Path:
    build(tmp_path / "data" / "spider" / "database" / "shop" / "shop.sqlite", SHOP)
    return tmp_path / "data"


@pytest.fixture
def db(root: Path) -> Path:
    return root / "spider" / "database" / "shop" / "shop.sqlite"


def run(
    teacher: Teacher, db: Path, root: Path, p: Proposal = GOOD, kind: str = "threshold"
) -> object:
    schema = render(read_schema(db))
    return check_group(teacher, db, root, schema, p, "clarread-shop-threshold-0", kind,
                       set(), seed=0)  # fmt: skip


def _reason(out: object) -> str:
    assert not isinstance(out, list), out
    return str(out.reason)  # type: ignore[attr-defined]


def test_parse_proposals_reads_complete_blocks_only() -> None:
    text = block(GOOD) + "QUESTION: half a block\nREADING A: x\n" + block(GOOD)
    assert parse_proposals(text) == [GOOD, GOOD]


@pytest.mark.parametrize(
    "question",
    [
        "Which customers live in that city?",
        "Which orders are above a certain total?",
        "Show the orders for some specific customer.",
        "Which orders are above a given amount?",
        "Which orders belong to a particular customer?",
    ],
)
def test_cue_phrases_are_flagged(question: str) -> None:
    assert cue_problem(question) is not None


@pytest.mark.parametrize(
    "question", ["Which orders are large?", "Which customers have orders that were placed early?"]
)
def test_plain_vague_questions_pass_the_cue_lint(question: str) -> None:
    assert cue_problem(question) is None


def test_a_kept_group_gives_one_clarify_and_two_contrast_reads(db: Path, root: Path) -> None:
    out = run(Teacher(), db, root)
    assert isinstance(out, list)
    clarify, a, b = out
    assert all(isinstance(e, Example) for e in out)
    assert (clarify.category, clarify.action) == ("clarify", "clarify")
    assert clarify.question == GOOD.question
    assert clarify.target == GOOD.clarify
    assert clarify.meta["check_kind"] == "clarify"
    assert clarify.meta["kind"] == "threshold"
    assert clarify.meta["reading_questions"] == [GOOD.a_question, GOOD.b_question]
    assert (a.category, a.action, a.question) == ("read", "sql", GOOD.a_question)
    assert (b.question, b.meta["role"]) == (GOOD.b_question, "b")
    assert {e.meta["group"] for e in out} == {"clarread-shop-threshold-0"}
    assert {e.source for e in out} == {SOURCE}
    assert [e.id for e in out] == [f"clarread-shop-threshold-0-{r}" for r in ("c", "a", "b")]
    assert a.used_tables == ("orders",)
    assert a.db_path == "spider/database/shop/shop.sqlite"


def test_the_self_check_is_recorded_not_used(db: Path, root: Path) -> None:
    out = run(Teacher(check="SQL: SELECT id FROM orders"), db, root)
    assert isinstance(out, list)
    assert out[0].meta["check_kind"] == "sql"


def test_a_broken_self_check_is_recorded_as_such(db: Path, root: Path) -> None:
    out = run(Teacher(check="I think it is fine"), db, root)
    assert isinstance(out, list)
    assert out[0].meta["check_kind"] == "contract broken"


def test_readings_with_the_same_result_are_dropped(db: Path, root: Path) -> None:
    same = Proposal(GOOD.question, GOOD.a_question, A_SQL, "Which orders total more than 29?",
                    "SELECT id FROM orders WHERE total > 29",
                    "A total of at least 30, or more than 29?")  # fmt: skip
    teacher = Teacher([same], {same.a_question: A_SQL, same.b_question: same.b_sql})
    assert _reason(run(teacher, db, root, same)) == "readings give the same result"


def test_a_reading_that_does_not_run_is_dropped(db: Path, root: Path) -> None:
    bad = Proposal(GOOD.question, GOOD.a_question, "SELECT nope FROM orders", GOOD.b_question,
                   B_SQL, GOOD.clarify)  # fmt: skip
    assert _reason(run(Teacher([bad]), db, root, bad)).startswith("reading a:")


def test_an_empty_reading_is_dropped(db: Path, root: Path) -> None:
    empty = Proposal(GOOD.question, "Which orders have a total of at least 99?",
                     "SELECT id FROM orders WHERE total >= 99", GOOD.b_question, B_SQL,
                     GOOD.clarify)  # fmt: skip
    assert _reason(run(Teacher([empty]), db, root, empty)) == "reading a: empty result"


def test_a_write_reading_is_dropped(db: Path, root: Path) -> None:
    write = Proposal(GOOD.question, GOOD.a_question, "DELETE FROM orders WHERE total >= 30",
                     GOOD.b_question, B_SQL, GOOD.clarify)  # fmt: skip
    assert _reason(run(Teacher([write]), db, root, write)).startswith("reading a:")


def test_select_star_reading_is_dropped(db: Path, root: Path) -> None:
    star = Proposal(GOOD.question, GOOD.a_question, "SELECT * FROM orders WHERE total >= 30",
                    GOOD.b_question, B_SQL, GOOD.clarify)  # fmt: skip
    assert _reason(run(Teacher([star]), db, root, star)) == "reading a: select star"


def test_a_wrong_habit_reading_is_dropped(db: Path, root: Path) -> None:
    habit = Proposal(GOOD.question, "What is the largest order number?",
                     "SELECT max(id) FROM orders", GOOD.b_question, B_SQL,
                     GOOD.clarify)  # fmt: skip
    assert _reason(run(Teacher([habit]), db, root, habit)).startswith("reading a: aggregate")


def test_a_round_trip_that_gives_the_other_reading_is_dropped(db: Path, root: Path) -> None:
    teacher = Teacher(answers={GOOD.a_question: B_SQL, GOOD.b_question: B_SQL})
    assert _reason(run(teacher, db, root)) == "round trip of reading a gives the other reading"


def test_a_round_trip_that_differs_is_dropped(db: Path, root: Path) -> None:
    teacher = Teacher(answers={GOOD.a_question: A_SQL})
    assert _reason(run(teacher, db, root)) == "round trip of reading b differs"


def test_a_round_trip_that_does_not_run_is_dropped(db: Path, root: Path) -> None:
    teacher = Teacher(answers={GOOD.a_question: "SELECT nope FROM orders"})
    assert _reason(run(teacher, db, root)) == "round trip of reading a differs"


def test_values_must_be_stated_in_the_specific_question(db: Path, root: Path) -> None:
    vague_a = Proposal(GOOD.question, "Which orders have a big total?", A_SQL,
                       GOOD.b_question, B_SQL, GOOD.clarify)  # fmt: skip
    assert _reason(run(Teacher([vague_a]), db, root, vague_a)) == "reading a: values not stated"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"question": "Which orders are above a certain total?"}, "cue phrase"),
        ({"question": "Which orders have a large customer_id?"}, "lint: identifier"),
        ({"question": "Select the large orders from the table"}, "SQL words"),
        ({"clarify": "Do you mean SELECT id FROM orders WHERE total >= 30?"}, "clarify rejected"),
        ({"clarify": "Large by total amount or by number of items."}, "clarify rejected"),
        ({"question": "Which orders have a total of at least 30?"}, "vague question too close"),
        ({"question": "Which orders are large? " + "Please answer " * 12}, "vague question long"),
        ({"b_question": "Which orders have item count of at least 3 FROM the list?"}, "reading b"),
    ],
)
def test_text_problems_drop_the_group(
    db: Path, root: Path, change: dict[str, str], reason: str
) -> None:
    p = Proposal(**{**GOOD.__dict__, **change})
    assert _reason(run(Teacher([p]), db, root, p)).startswith(reason)


def test_a_repeated_question_is_dropped(db: Path, root: Path) -> None:
    schema = render(read_schema(db))
    seen: set[str] = set()
    first = check_group(Teacher(), db, root, schema, GOOD, "g0", "threshold", seen, seed=0)
    assert isinstance(first, list)
    again = check_group(Teacher(), db, root, schema, GOOD, "g1", "threshold", seen, seed=0)
    assert _reason(again) == "duplicate"


OTHER = Proposal(
    "Which orders are big?",
    "Which orders have a total of at least 20?",
    "SELECT id FROM orders WHERE total >= 20",
    "Which orders have 3 or more items?",
    "SELECT id FROM orders WHERE items >= 3",
    "Big by total or by items?",
)
BOTH = {GOOD.a_question: A_SQL, GOOD.b_question: B_SQL,
        OTHER.a_question: OTHER.a_sql, OTHER.b_question: OTHER.b_sql}  # fmt: skip


def test_generate_caps_per_database_and_resumes(db: Path, root: Path, tmp_path: Path) -> None:
    out = tmp_path / "work" / "clarify_readings_raw.jsonl"
    progress = generate(Teacher([GOOD, OTHER], BOTH), [db], root, out, target_per_kind=10,
                        per_database=1, kinds=("threshold",), config={"teacher": "fake"})  # fmt: skip
    assert progress["groups"] == 1
    assert progress["by_kind"] == {"threshold": 1}
    assert len(out.read_text().splitlines()) == 3
    again = Teacher([GOOD, OTHER], BOTH)
    progress2 = generate(again, [db], root, out, target_per_kind=10, per_database=1,
                         kinds=("threshold",), config={"teacher": "fake"})  # fmt: skip
    assert again.calls == []
    assert progress2["groups"] == 1
    assert progress2["config"] == progress["config"]


def test_generate_records_drops(db: Path, root: Path, tmp_path: Path) -> None:
    out = tmp_path / "work" / "raw.jsonl"
    teacher = Teacher([GOOD, GOOD], BOTH)  # the second is a duplicate
    progress = generate(teacher, [db], root, out, target_per_kind=10, kinds=("threshold",),
                        config={})  # fmt: skip
    assert progress["dropped"] == {"duplicate": 1}
    assert out.with_name("raw_dropped.jsonl").exists()


def test_generate_stops_at_the_target(db: Path, root: Path, tmp_path: Path) -> None:
    other = root / "spider" / "database" / "shop2" / "shop2.sqlite"
    build(other, SHOP)
    teacher = Teacher()
    generate(teacher, [db, other], root, tmp_path / "work" / "raw.jsonl", target_per_kind=1,
             kinds=("threshold",), config={})  # fmt: skip
    assert teacher.calls.count("propose") == 1  # the first database fills the kind


def test_generate_refuses_a_cache_from_another_config(db: Path, root: Path, tmp_path: Path) -> None:
    out = tmp_path / "work" / "raw.jsonl"
    generate(Teacher(), [db], root, out, target_per_kind=5, kinds=("threshold",),
             config={"teacher": "a"})  # fmt: skip
    with pytest.raises(ValueError, match="another config"):
        generate(Teacher(), [db], root, out, target_per_kind=5, kinds=("threshold",),
                 config={"teacher": "b"})  # fmt: skip


def test_generate_cuts_a_torn_tail_and_drops_a_partial_group(
    db: Path, root: Path, tmp_path: Path
) -> None:
    out = tmp_path / "work" / "raw.jsonl"
    generate(Teacher(), [db], root, out, target_per_kind=5, kinds=("threshold",), config={})
    lines = out.read_text().splitlines()
    out.write_text("\n".join(lines[:2]) + "\n" + lines[2][:20])  # stopped mid-group
    out.with_name("raw_progress.txt").write_text("")
    progress = generate(Teacher(), [db], root, out, target_per_kind=5, kinds=("threshold",),
                        config={})  # fmt: skip
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert progress["groups"] == 1
    assert [r["meta"]["role"] for r in rows] == ["clarify", "a", "b"]


def test_generate_skips_after_the_time_limit(db: Path, root: Path, tmp_path: Path) -> None:
    teacher = Teacher()
    progress = generate(teacher, [db], root, tmp_path / "w" / "raw.jsonl", target_per_kind=5,
                        kinds=("threshold",), config={}, max_seconds=0.0)  # fmt: skip
    assert teacher.calls == []
    assert progress["stopped_at_time_limit"] is True


def test_numeric_facts_give_range_and_average_of_non_key_numbers(db: Path) -> None:
    facts = numeric_facts(db).splitlines()
    assert "orders.total: 4 values, from 12 to 30, quartiles 20 / 30 / 30, average 23.0" in facts
    assert not any(line.startswith(("orders.id", "customers.")) for line in facts)


def test_the_proposal_prompt_carries_the_numeric_facts(
    db: Path, root: Path, tmp_path: Path
) -> None:
    seen: list[str] = []

    class Spy(Teacher):
        def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
            if "two readings" in system:
                seen.append(user)
            return super().chat(system, user, temperature=temperature, seed=seed)

    generate(Spy(), [db], root, tmp_path / "w" / "raw.jsonl", target_per_kind=1,
             kinds=("threshold",), config={})  # fmt: skip
    assert "Numeric columns:" in seen[0]
    assert "orders.items: 4 values, from 2 to 4" in seen[0]


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("SELECT count(*) FROM orders", "SELECT count(DISTINCT customer_id) FROM orders", False),
        ("SELECT count(customer_id) FROM orders", "SELECT count(DISTINCT customer_id) FROM orders",
         True),
        ("SELECT customer_id FROM orders", "SELECT DISTINCT customer_id FROM orders", True),
        ("SELECT id FROM orders WHERE total >= 30", "SELECT id FROM orders WHERE items >= 3", False),
        ("SELECT (", "SELECT 1", True),
    ],
)  # fmt: skip
def test_distinct_only_pairs(a: str, b: str, expected: bool) -> None:
    assert distinct_only(a, b) is expected


def test_a_distinct_only_pair_is_dropped(db: Path, root: Path) -> None:
    pair = Proposal("Which customers ordered?", "Which customers placed orders, one row per order?",
                    "SELECT customer_id FROM orders", "Which customers placed orders, each once?",
                    "SELECT DISTINCT customer_id FROM orders",
                    "One row per order, or each customer once?")  # fmt: skip
    assert _reason(run(Teacher([pair]), db, root, pair)) == "readings differ only by DISTINCT"


def test_a_resumed_unit_that_proposes_again_keeps_both_groups(
    db: Path, root: Path, tmp_path: Path
) -> None:
    out = tmp_path / "work" / "raw.jsonl"
    generate(Teacher([GOOD], BOTH), [db], root, out, target_per_kind=5, kinds=("threshold",),
             config={})  # fmt: skip
    out.with_name("raw_progress.txt").write_text("")  # stopped before the unit was recorded
    progress = generate(Teacher([OTHER], BOTH), [db], root, out, target_per_kind=5,
                        kinds=("threshold",), config={})  # fmt: skip
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert progress["groups"] == 2
    assert len({r["meta"]["group"] for r in rows}) == 2
    assert len(rows) == 6


@pytest.mark.parametrize(("judge", "reason"), [("ANSWER", "answer"), ("Maybe.", "unclear")])
def test_the_judge_must_say_ask(db: Path, root: Path, judge: str, reason: str) -> None:
    assert _reason(run(Teacher(judge=judge), db, root)) == f"judge says {reason}"


def test_the_judge_reply_may_carry_punctuation(db: Path, root: Path) -> None:
    assert isinstance(run(Teacher(judge="ASK."), db, root), list)


def test_the_clarify_must_name_what_sets_each_reading_apart(db: Path, root: Path) -> None:
    assert names_both(GOOD)
    vague = Proposal(**{**GOOD.__dict__, "clarify": "Can you be more specific about it?"})
    assert not names_both(vague)
    assert _reason(run(Teacher([vague]), db, root, vague)) == "clarify does not name the choice"


def test_numeric_facts_skip_foreign_keys(db: Path) -> None:
    assert "customer_id" not in numeric_facts(db)


def _pair(a_q: str, a_sql: str, b_q: str, b_sql: str, question: str = "Which orders are large?",
          clarify: str = "Total of 25, or total of 15, or items?") -> tuple[Proposal, Teacher]:  # fmt: skip
    p = Proposal(question, a_q, a_sql, b_q, b_sql, clarify)
    return p, Teacher([p], {a_q: a_sql, b_q: b_sql})


@pytest.mark.parametrize(
    ("a", "b", "problem"),
    [
        ("SELECT id FROM orders WHERE total > 19", "SELECT id FROM orders WHERE total > 21", None),
        ("SELECT count(*) FROM orders GROUP BY customer_id HAVING count(*) > 2",
         "SELECT count(*) FROM orders GROUP BY customer_id HAVING count(*) > 3",
         "cut-offs too close"),
        ("SELECT id FROM orders WHERE total > 15 LIMIT 5",
         "SELECT id FROM orders WHERE total > 25 LIMIT 5", None),
        ("SELECT id FROM orders WHERE total > 15", "SELECT id FROM orders WHERE total > 15 + 10",
         "cut-off not readable"),
        ("SELECT id FROM orders WHERE total BETWEEN 15 AND 25",
         "SELECT id FROM orders WHERE total BETWEEN 15 AND 31", None),
        ("SELECT id FROM orders WHERE total > -5", "SELECT id FROM orders WHERE total > 0",
         "cut-off 0 or 1"),
        ("SELECT id FROM orders WHERE total > 25", "SELECT id FROM orders WHERE total > 15", None),
        ("SELECT id FROM orders WHERE items > 1", "SELECT id FROM orders WHERE total > 15",
         "cut-off 0 or 1"),
        ("SELECT id FROM orders WHERE total > 19", "SELECT id FROM orders WHERE items > 2", None),
        ("SELECT (", "SELECT 1", "cut-offs unreadable"),
    ],
)  # fmt: skip
def test_threshold_cut_offs(db: Path, a: str, b: str, problem: str | None) -> None:
    assert threshold_problem(db, a, b) == problem


def test_readings_one_row_apart_drop_the_group(db: Path, root: Path) -> None:
    p, teacher = _pair("Which orders have a total above 19?", "SELECT id FROM orders WHERE total > 19",
                       "Which orders have a total above 21?", "SELECT id FROM orders WHERE total > 21",
                       clarify="A total above 19, or above 21?")  # fmt: skip
    assert _reason(run(teacher, db, root, p)) == "readings one row apart"


def test_cut_offs_with_few_values_between_are_too_close(tmp_path: Path) -> None:
    db = build(tmp_path / "n.sqlite", ["create table t (id integer primary key, size integer)",
               "insert into t (size) values " + ", ".join(f"({i})" for i in range(2, 42))])  # fmt: skip
    near = threshold_problem(
        db, "SELECT id FROM t WHERE size > 20", "SELECT id FROM t WHERE size > 22"
    )
    far = threshold_problem(
        db, "SELECT id FROM t WHERE size > 10", "SELECT id FROM t WHERE size > 30"
    )
    assert (near, far) == ("cut-offs too close", None)


def test_a_threshold_reading_matching_every_row_is_dropped(db: Path, root: Path) -> None:
    p, teacher = _pair("Which orders have a total of at least 12?",
                       "SELECT id FROM orders WHERE total >= 12",
                       "Which orders have a total of at least 30?", A_SQL,
                       clarify="A total of at least 12, or at least 30?")  # fmt: skip
    assert _reason(run(teacher, db, root, p)) == "reading a: matches every row"


def test_a_threshold_reading_with_one_row_is_dropped(db: Path, root: Path) -> None:
    p, teacher = _pair(GOOD.a_question, A_SQL, "Which orders have at least 4 items?",
                       "SELECT id FROM orders WHERE items >= 4",
                       clarify="A total of 30, or 4 items?")  # fmt: skip
    assert _reason(run(teacher, db, root, p)) == "reading b: too few rows"


SPENT = (
    "SELECT c.name FROM customers AS c JOIN orders AS o ON o.customer_id = c.id "
    "GROUP BY c.id ORDER BY sum(o.total) DESC LIMIT 1"
)
COUNTED = (
    "SELECT c.name FROM customers AS c JOIN orders AS o ON o.customer_id = c.id "
    "GROUP BY c.id ORDER BY count(*) DESC LIMIT 1"
)


@pytest.mark.parametrize(
    ("sql", "tied"),
    [
        (SPENT, False),
        (COUNTED, True),  # Ann and Cy have 2 orders each
        ("SELECT c.name, count(*) AS n FROM customers AS c JOIN orders AS o "
         "ON o.customer_id = c.id GROUP BY c.id ORDER BY n DESC LIMIT 1", True),
        ("SELECT id FROM orders ORDER BY total DESC", False),
        ("SELECT id FROM orders WHERE total > 1", False),
        ("SELECT id FROM orders ORDER BY nope DESC LIMIT 1", True),
        ("SELECT (", True),
        ("SELECT 1 UNION SELECT 2", False),
        ("SELECT c.name, count(*) FROM customers AS c JOIN orders AS o "
         "ON o.customer_id = c.id GROUP BY c.id ORDER BY 2 DESC LIMIT 1", True),
        ("SELECT c.name, sum(o.total) FROM customers AS c JOIN orders AS o "
         "ON o.customer_id = c.id GROUP BY c.id ORDER BY 2 DESC LIMIT 1", False),
        ("SELECT id FROM orders ORDER BY 5 LIMIT 1", True),
        ("SELECT DISTINCT items FROM orders ORDER BY items DESC LIMIT 1", False),
        ("SELECT DISTINCT customer_id FROM orders ORDER BY total DESC LIMIT 1", True),
    ],
)  # fmt: skip
def test_tie_at_top(db: Path, sql: str, tied: bool) -> None:
    assert tie_at_top(db, sql) is tied


def test_a_tied_measure_reading_is_dropped(db: Path, root: Path) -> None:
    p, teacher = _pair("Which customer has the most orders?", COUNTED,
                       "Which customer spent the most in total?", SPENT,
                       question="Who is the top customer?",
                       clarify="Top by number of orders, or by money spent?")  # fmt: skip
    assert _reason(run(teacher, db, root, p, kind="measure")) == "reading a: tie at the top"


def test_column_phrases_split_snake_and_camel_case(db: Path) -> None:
    assert "placed at" in column_phrases(db)
    assert "customer id" in column_phrases(db)


def test_a_column_name_in_the_question_drops_the_group(db: Path, root: Path) -> None:
    p = Proposal(**{**GOOD.__dict__, "question": "Which orders were placed at a late hour?"})
    assert _reason(run(Teacher([p]), db, root, p)) == "column name in question: placed at"


@pytest.mark.parametrize(
    ("a_q", "b_q", "clarify", "ok"),
    [
        ("Which event has the highest percentage of successful launches?",
         "Which event has the most successful launches?",
         "Highest success rate by percentage, or by number of successful launches?", True),
        (GOOD.a_question, GOOD.b_question, "Can you be more specific?", False),
        (GOOD.a_question, GOOD.b_question, "Do you mean a total of at least 30?", False),
    ],
)  # fmt: skip
def test_names_both_counts_word_forms(a_q: str, b_q: str, clarify: str, ok: bool) -> None:
    assert names_both(Proposal("Which events are best?", a_q, "x", b_q, "y", clarify)) is ok


def test_plural_and_acronym_column_phrases(tmp_path: Path) -> None:
    db = build(tmp_path / "c.sqlite", ["create table p (id integer primary key, Launch_Year int,"
                                       " HTTPServer text)"])  # fmt: skip
    assert column_phrases(db) == ["http server", "launch year"]


def test_a_plural_column_phrase_drops_the_group(tmp_path: Path) -> None:
    db = build(tmp_path / "data" / "s" / "s.sqlite", SHOP)
    p = Proposal(**{**GOOD.__dict__, "question": "Which orders have late placed ats?"})
    out = run(Teacher([p]), db, tmp_path / "data", p)
    assert _reason(out) == "column name in question: placed at"


def test_an_aggregate_threshold_reading_may_be_one_row(db: Path, root: Path) -> None:
    p, teacher = _pair("How many orders have a total of at least 30?",
                       "SELECT count(*) FROM orders WHERE total >= 30",
                       "How many orders have a total of at least 15?",
                       "SELECT count(*) FROM orders WHERE total >= 15",
                       question="How many orders are large?",
                       clarify="A total of at least 30, or at least 15?")  # fmt: skip
    assert isinstance(run(teacher, db, root, p), list)


def test_measure_gets_two_proposal_rounds(db: Path, root: Path, tmp_path: Path) -> None:
    teacher = Teacher([])
    progress = generate(teacher, [db], root, tmp_path / "w" / "raw.jsonl", target_per_kind=5,
                        kinds=("measure", "threshold"), config={})  # fmt: skip
    assert teacher.calls.count("propose") == 3
    assert progress["units_done"] == 3
