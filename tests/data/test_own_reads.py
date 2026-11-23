"""Own read examples for patterns round 1 lacked, statement first (PLAN.md §5 mix change,
step 2; slice 4.8), with a scripted fake teacher.

The teacher proposes the correct query; the naive variant is derived from it mechanically, so
a different result is due to the pattern and nothing else. An example is kept only if every
naive variant runs and gives a different result through the executor, and a round trip from
the question gives the correct result (not the naive one).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nl2sql.data.own_reads import PATTERNS, generate, naive_variants, verify_read
from nl2sql.data.records import load_jsonl

from .conftest import build

SHOP = [
    "create table customers (id integer primary key, name text, city text)",
    "create table orders (id integer primary key, customer_id integer references customers(id),"
    " total integer, items integer, placed_at text)",
    "insert into customers values (1, 'Ann', 'Leeds'), (2, 'Bob', null), (3, 'Cy', 'York'), "
    "(4, 'Di', 'York')",
    "insert into orders values (1, 1, 30, 4, '2025-03-01 09:00:00'), "
    "(2, 1, 20, 3, '2025-03-02 18:30:00'), (3, 3, 30, 2, '2025-03-02 10:00:00'), "
    "(4, 3, 12, 3, '2025-03-04 08:00:00')",
]

LEFT = (
    "SELECT c.name, count(o.id) FROM customers AS c LEFT JOIN orders AS o "
    "ON o.customer_id = c.id GROUP BY c.id"
)
NULLS = "SELECT city, count(*) FROM customers WHERE city IS NOT NULL GROUP BY city"
RATIO = "SELECT id, CAST(total AS REAL) / items FROM orders"
TIES = "SELECT id FROM orders WHERE total = (SELECT max(total) FROM orders)"
ANTI = (
    "SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders WHERE total = 30)"
)
DATES = "SELECT id FROM orders WHERE placed_at >= '2025-03-01' AND placed_at < '2025-03-03'"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    build(tmp_path / "data" / "dbs" / "shop" / "shop.sqlite", SHOP)
    return tmp_path / "data"


@pytest.fixture
def shop(root: Path) -> Path:
    return root / "dbs" / "shop" / "shop.sqlite"


# --- naive variants, derived from the correct query ----------------------------------------


def test_left_join_count_has_two_naive_variants() -> None:
    inner, star = naive_variants("left_join_count", LEFT)
    assert "LEFT" not in inner.upper()
    assert "COUNT(o.id)" in inner
    assert "LEFT JOIN" in star
    assert "COUNT(*)" in star


def test_null_filter_naive_drops_the_null_test() -> None:
    (naive,) = naive_variants("null_filter", NULLS)
    assert "NULL" not in naive.upper()
    assert "GROUP BY city" in naive


def test_ratio_naive_divides_integers() -> None:
    (naive,) = naive_variants("ratio", RATIO)
    assert naive == "SELECT id, total / items FROM orders"
    (times,) = naive_variants("ratio", "SELECT total * 1.0 / items FROM orders")
    assert times == "SELECT total / items FROM orders"


def test_ties_naive_takes_one_row() -> None:
    (naive,) = naive_variants("ties", TIES)
    assert naive == "SELECT id FROM orders ORDER BY total DESC LIMIT 1"
    (low,) = naive_variants(
        "ties", "SELECT id FROM orders WHERE total = (SELECT min(total) FROM orders)"
    )
    assert low.endswith("ORDER BY total ASC LIMIT 1")


def test_anti_join_naive_joins_and_negates_the_condition() -> None:
    (naive,) = naive_variants("anti_join", ANTI)
    # the outer table's columns are qualified, so the joined table cannot make them ambiguous
    assert naive.startswith(
        "SELECT DISTINCT customers.name FROM customers JOIN orders AS anti_t "
        "ON customers.id = anti_t.customer_id"
    )
    assert "NOT anti_t.total = 30" in naive


def test_date_range_naive_ends_on_the_last_day_without_its_times() -> None:
    (naive,) = naive_variants("date_range", DATES)
    assert "placed_at <= '2025-03-02'" in naive
    assert "'2025-03-03'" not in naive


@pytest.mark.parametrize(
    ("pattern", "sql"),
    [
        ("left_join_count", "SELECT c.name, count(*) FROM customers AS c JOIN orders AS o ON o.customer_id = c.id GROUP BY c.id"),
        ("left_join_count", "SELECT c.name FROM customers AS c LEFT JOIN orders AS o ON o.customer_id = c.id"),
        ("null_filter", "SELECT city FROM customers"),
        ("ratio", "SELECT total / items FROM orders"),
        ("ties", "SELECT id FROM orders ORDER BY total DESC LIMIT 1"),
        ("anti_join", "SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)"),
        ("date_range", "SELECT id FROM orders WHERE placed_at >= '2025-03-01 10:00:00' AND placed_at < '2025-03-03'"),
    ],
)  # fmt: skip
def test_a_query_without_the_pattern_has_no_naive_variant(pattern: str, sql: str) -> None:
    assert naive_variants(pattern, sql) == []


def test_every_pattern_has_teacher_instructions() -> None:
    assert set(PATTERNS) == {"left_join_count", "null_filter", "ratio", "ties", "anti_join",
                             "date_range"}  # fmt: skip
    for spec in PATTERNS.values():
        assert spec.instruction
        assert spec.question_hint


# --- verification through the executor --------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "sql"),
    [("left_join_count", LEFT), ("null_filter", NULLS), ("ratio", RATIO), ("ties", TIES),
     ("anti_join", ANTI), ("date_range", DATES)],
)  # fmt: skip
def test_each_pattern_is_kept_when_the_naive_result_differs(
    shop: Path, pattern: str, sql: str
) -> None:
    verified = verify_read(shop, sql, pattern)
    assert not isinstance(verified, str), verified
    assert verified.result.rows
    assert len(verified.naive) == len(naive_variants(pattern, sql))


def test_naive_with_the_same_result_is_dropped(shop: Path) -> None:
    same = "SELECT id FROM orders WHERE items = (SELECT max(items) FROM orders)"  # no tie
    assert verify_read(shop, same, "ties") == "naive gives the same result"


def test_an_empty_result_is_dropped(shop: Path) -> None:
    empty = "SELECT city FROM customers WHERE city IS NULL AND name = 'Zed'"
    assert verify_read(shop, empty, "null_filter") == "empty result"


def test_a_write_is_not_a_read(shop: Path) -> None:
    assert str(verify_read(shop, "DELETE FROM orders WHERE id = 1", "ties")).startswith(
        ("gate", "not a read", "does not run")
    )


def test_a_query_without_the_pattern_is_dropped(shop: Path) -> None:
    assert verify_read(shop, "SELECT name FROM customers", "ties") == "not the pattern"


def test_a_query_that_does_not_run_is_dropped(shop: Path) -> None:
    assert str(
        verify_read(shop, "SELECT nope FROM customers WHERE city IS NULL", "null_filter")
    ).startswith(("normalise", "does not run"))


# --- generation with a scripted teacher ------------------------------------------------------


class ScriptedTeacher:
    """Answers by prompt kind: proposals, questions, round trips."""

    def __init__(self, proposals: list[str], questions: dict[str, str], back: dict[str, str]):
        self.proposals, self.questions, self.back = proposals, questions, back
        self.systems: list[str] = []

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        self.systems.append(system)
        if "propose" in system:
            return "\n".join(f"SQL: {p}" for p in self.proposals)
        if "user's question" in system:
            sql = user.rsplit("SQL: ", 1)[1].strip()
            return self.questions.get(sql, "Show something.")
        question = user.rsplit("Request: ", 1)[1].strip()
        return self.back.get(question, "SQL: SELECT 1")


TIES_Q = "Which orders have the highest total? List every order tied for it."


def run(root: Path, teacher: ScriptedTeacher, pattern: str) -> dict[str, object]:
    return generate(teacher, [root / "dbs/shop/shop.sqlite"], root, root / "out" / "reads.jsonl",
                    target_per_pattern=5, patterns=[pattern], rounds=1)  # fmt: skip


def test_a_good_example_is_kept_with_its_naive_variants(root: Path) -> None:
    teacher = ScriptedTeacher([TIES], {TIES: TIES_Q}, {TIES_Q: f"SQL: {TIES}"})
    report = run(root, teacher, "ties")
    (kept,) = load_jsonl(root / "out" / "reads.jsonl")
    assert report["kept"] == 1
    assert kept.source == "own-read"
    assert kept.category == "read"
    assert kept.question == TIES_Q
    assert kept.db_path == "dbs/shop/shop.sqlite"
    assert kept.meta["pattern"] == "ties"
    assert kept.meta["naive"] == ["SELECT id FROM orders ORDER BY total DESC LIMIT 1"]
    assert kept.used_tables == ("orders",)
    # the question prompt carries the pattern's hint
    assert any(PATTERNS["ties"].question_hint in s for s in teacher.systems)


def test_a_round_trip_that_gives_the_naive_result_is_dropped_as_such(root: Path) -> None:
    q = "Which order has the highest total?"
    teacher = ScriptedTeacher([TIES], {TIES: q},
                              {q: "SQL: SELECT id FROM orders ORDER BY total DESC LIMIT 1"})  # fmt: skip
    report = run(root, teacher, "ties")
    assert report["kept"] == 0
    assert report["dropped"] == {"round trip gives the naive result": 1}


def test_a_round_trip_that_differs_otherwise_is_dropped(root: Path) -> None:
    teacher = ScriptedTeacher([TIES], {TIES: TIES_Q}, {TIES_Q: "SQL: SELECT id FROM orders"})
    assert run(root, teacher, "ties")["dropped"] == {"round trip differs": 1}


def test_values_must_be_stated_in_the_question(root: Path) -> None:
    q = "Which customers never placed a big order?"
    teacher = ScriptedTeacher([ANTI], {ANTI: q}, {q: f"SQL: {ANTI}"})
    assert run(root, teacher, "anti_join")["dropped"] == {"values not in question": 1}


def test_a_date_range_question_states_the_last_day_included(root: Path) -> None:
    q = "Which orders were placed from 2025-03-01 to 2025-03-02?"
    teacher = ScriptedTeacher([DATES], {DATES: q}, {q: f"SQL: {DATES}"})
    assert run(root, teacher, "date_range")["kept"] == 1


def test_generation_resumes_without_redoing_finished_units(root: Path) -> None:
    teacher = ScriptedTeacher([TIES], {TIES: TIES_Q}, {TIES_Q: f"SQL: {TIES}"})
    run(root, teacher, "ties")
    calls = len(teacher.systems)
    report = run(root, teacher, "ties")
    assert len(teacher.systems) == calls
    assert report["kept"] == 1


def test_a_duplicate_proposal_is_dropped(root: Path) -> None:
    teacher = ScriptedTeacher([TIES, TIES], {TIES: TIES_Q}, {TIES_Q: f"SQL: {TIES}"})
    report = run(root, teacher, "ties")
    assert report["kept"] == 1
    assert report["dropped"] == {"duplicate statement": 1}


def test_a_real_marker_inside_the_numerator_is_removed() -> None:
    (naive,) = naive_variants("ratio", "SELECT CAST(total AS REAL) * 100 / items FROM orders")
    assert naive == "SELECT total * 100 / items FROM orders"


def test_select_star_is_not_a_target(shop: Path) -> None:
    star = "SELECT * FROM orders WHERE total = (SELECT max(total) FROM orders)"
    assert verify_read(shop, star, "ties") == "select star"


def test_a_pattern_the_database_cannot_have_is_skipped_without_asking(tmp_path: Path) -> None:
    root = tmp_path / "data"
    build(root / "dbs" / "plain" / "plain.sqlite",
          ["create table t (id integer primary key, n integer)", "insert into t values (1, 2)"])  # fmt: skip
    teacher = ScriptedTeacher([DATES], {}, {})
    report = generate(teacher, [root / "dbs/plain/plain.sqlite"], root, root / "out" / "r.jsonl",
                      target_per_pattern=5, patterns=["date_range", "null_filter"], rounds=1)  # fmt: skip
    assert teacher.systems == []
    assert report["units_done"] == 2


# --- mle-reviewer fixes (slice 4.8) -------------------------------------------------------


def test_the_anti_join_gold_is_not_exists(shop: Path) -> None:
    verified = verify_read(shop, ANTI, "anti_join")
    assert not isinstance(verified, str), verified
    assert (
        "NOT EXISTS(SELECT 1 FROM orders AS anti_t WHERE anti_t.customer_id = customers.id"
        in verified.target
    )
    assert "NOT IN" not in verified.target
    assert verified.naive[0].startswith("SELECT DISTINCT customers.name FROM customers JOIN")


def test_not_exists_is_right_where_not_in_returns_nothing(tmp_path: Path) -> None:
    root = tmp_path / "data"
    db = build(
        root / "dbs" / "n" / "n.sqlite",
        SHOP + ["insert into orders values (5, null, 30, 1, '2025-03-05 10:00:00')"],
    )
    verified = verify_read(
        db, ANTI, "anti_join"
    )  # NOT IN would be empty: the subquery holds a NULL
    assert not isinstance(verified, str), verified
    assert sorted(verified.result.rows) == [("Bob",), ("Di",)]


def test_not_exists_leaves_a_nested_subquery_alone() -> None:
    # pilot finding (23 Nov): columns of a nested IN (SELECT ...) were retagged anti_t, which
    # broke the gold or, when the name also exists in the anti table, changed its meaning
    sql = (
        "SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders "
        "WHERE customer_id IN (SELECT id FROM customers WHERE city = 'York'))"
    )
    canonical = PATTERNS["anti_join"].canonical
    assert canonical is not None
    target = canonical(sql)
    assert "(SELECT id FROM customers WHERE city = 'York')" in target
    assert "anti_t.customer_id IN" in target
    (naive,) = naive_variants("anti_join", sql)
    assert "(SELECT id FROM customers WHERE city = 'York')" in naive


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT CAST(SUM(total) AS REAL) / COUNT(*) FROM orders", "SUM/COUNT where AVG is meant"),
        ("SELECT id FROM orders WHERE customer_id = (SELECT max(customer_id) FROM orders)", "aggregate over an id or code"),
        ("SELECT CAST(customer_id AS REAL) / items FROM orders", "aggregate over an id or code"),
    ],
)  # fmt: skip
def test_golds_that_teach_wrong_habits_are_dropped(shop: Path, sql: str, reason: str) -> None:
    pattern = "ties" if "max(" in sql else "ratio"
    assert verify_read(shop, sql, pattern) == reason


def test_a_count_of_a_nullable_column_is_not_the_left_join_pattern() -> None:
    sql = ("SELECT c.name, count(o.total) FROM customers AS c LEFT JOIN orders AS o "
           "ON o.customer_id = c.id GROUP BY c.id")  # fmt: skip
    assert naive_variants("left_join_count", sql) == []


def test_one_database_keeps_at_most_three_per_pattern(root: Path) -> None:
    sqls = [TIES] + [TIES.replace("SELECT id", f"SELECT {c}") for c in
                     ("id, total", "id, items", "id, placed_at")]  # fmt: skip
    teacher = ScriptedTeacher(sqls, {}, {})
    teacher.questions = {s: f"Question {i}?" for i, s in enumerate(sqls)}
    teacher.back = {f"Question {i}?": f"SQL: {s}" for i, s in enumerate(sqls)}
    report = run(root, teacher, "ties")
    assert report["kept"] == 3
