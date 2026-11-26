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

from nl2sql.data.own_reads import PATTERNS, generate, naive_variants, refilter, verify_read
from nl2sql.data.records import Example, load_jsonl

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
NULLS = "SELECT name FROM customers WHERE city IS NULL"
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


def test_null_filter_naive_compares_with_the_empty_string() -> None:
    # pilot review (23 Nov): dropping the test is not a slip people make; mle-reviewer:
    # "= NULL" returns nothing whatever the data; the real slip is the empty string
    (naive,) = naive_variants(
        "null_filter", "SELECT city, count(*) FROM customers WHERE city IS NOT NULL GROUP BY city"
    )
    assert "city <> ''" in naive
    assert "IS NOT NULL" not in naive
    assert "GROUP BY city" in naive
    (eq,) = naive_variants("null_filter", "SELECT name FROM customers WHERE city IS NULL")
    assert eq == "SELECT name FROM customers WHERE city = ''"


NOT_YORK = "SELECT name FROM customers WHERE (city <> 'York' OR city IS NULL)"


def test_null_filter_naive_forgets_the_missing_values_of_a_not_equal() -> None:
    (naive,) = naive_variants("null_filter", NOT_YORK)
    assert naive == "SELECT name FROM customers WHERE (city <> 'York')"


def test_ratio_naive_divides_integers() -> None:
    (naive,) = naive_variants("ratio", RATIO)
    assert naive == "SELECT id, total / items FROM orders"
    (times,) = naive_variants("ratio", "SELECT total * 1.0 / items FROM orders")
    assert times == "SELECT total / items FROM orders"


def test_a_min_ties_naive_skips_nulls() -> None:
    # mle-reviewer: ASC puts NULLs first, so the difference would come from NULLs, not ties
    (low,) = naive_variants(
        "ties", "SELECT id FROM orders WHERE total = (SELECT min(total) FROM orders)"
    )
    assert low == "SELECT id FROM orders WHERE NOT total IS NULL ORDER BY total ASC LIMIT 1"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM orders WHERE items = 3 AND total = (SELECT max(total) FROM orders)",
        "SELECT id FROM orders WHERE total = (SELECT max(total) FROM orders WHERE items = 3)",
        "SELECT id FROM orders WHERE total = (SELECT max(total) FROM customers)",
    ],
)
def test_a_ties_bound_over_other_rows_is_not_the_pattern(sql: str) -> None:
    # mle-reviewer: the naive would differ for a reason other than ties
    assert naive_variants("ties", sql) == []


def test_a_ties_bound_over_the_same_filtered_rows_is_the_pattern() -> None:
    sql = (
        "SELECT o.id FROM orders AS o WHERE o.items = 3 "
        "AND o.total = (SELECT max(total) FROM orders WHERE items = 3)"
    )
    assert naive_variants("ties", sql) != []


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
        "SELECT DISTINCT customers.name FROM customers JOIN orders "
        "ON customers.id = orders.customer_id"
    )
    assert "NOT orders.total = 30" in naive


def test_a_self_anti_join_is_not_the_pattern() -> None:
    # pilot 2 review (26 Nov): a correlated self NOT EXISTS (film_2) is not how people write
    # "a different director from film 1"; the idiom is a scalar <> subquery
    sql = (
        "SELECT name FROM customers WHERE id NOT IN (SELECT id FROM customers WHERE city = 'York')"
    )
    assert naive_variants("anti_join", sql) == []


def test_an_anti_join_whose_condition_only_fixes_the_key_is_not_the_pattern() -> None:
    # pilot review: "chip_model = Model_name AND chip_model = 'X5'" teaches nothing
    sql = (
        "SELECT name FROM customers WHERE id NOT IN (SELECT customer_id FROM orders "
        "WHERE customer_id = 3)"
    )
    assert naive_variants("anti_join", sql) == []


def test_date_range_naive_is_a_between_that_misses_the_last_days_times() -> None:
    (naive,) = naive_variants("date_range", DATES)
    assert "placed_at BETWEEN '2025-03-01' AND '2025-03-02'" in naive
    assert "'2025-03-03'" not in naive


def test_a_one_day_range_naive_compares_with_the_day() -> None:
    one = "SELECT id FROM orders WHERE placed_at >= '2025-03-02' AND placed_at < '2025-03-03'"
    (naive,) = naive_variants("date_range", one)
    assert naive == "SELECT id FROM orders WHERE placed_at = '2025-03-02'"


def test_a_left_join_count_grouped_by_a_non_key_is_not_the_pattern() -> None:
    # pilot review: GROUP BY Issue_Date merged volumes sharing a date
    sql = (
        "SELECT c.city, count(o.id) FROM customers AS c LEFT JOIN orders AS o "
        "ON o.customer_id = c.id GROUP BY c.city"
    )
    assert naive_variants("left_join_count", sql) == []
    # mle-reviewer: a parent column in the ON clause that is a filter, not the key
    filtered = (
        "SELECT c.city, count(o.id) FROM customers AS c LEFT JOIN orders AS o "
        "ON o.customer_id = c.id AND c.city = 'York' GROUP BY c.city"
    )
    assert naive_variants("left_join_count", filtered) == []


def test_a_date_range_under_an_or_is_not_the_pattern() -> None:
    sql = (
        "SELECT id FROM orders WHERE (placed_at >= '2025-03-01' OR items = 3) "
        "AND placed_at < '2025-03-03'"
    )
    assert naive_variants("date_range", sql) == []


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


def test_ties_over_a_text_column_are_dropped(shop: Path) -> None:
    # pilot review: "highest alphabetical order" is not a measure
    text = "SELECT id FROM customers WHERE name = (SELECT max(name) FROM customers)"
    assert verify_read(shop, text, "ties") == "ties over a text column"
    dates = "SELECT id FROM orders WHERE placed_at = (SELECT max(placed_at) FROM orders)"
    assert verify_read(shop, dates, "ties") != "ties over a text column"


def test_the_null_and_not_equal_gold_is_kept(shop: Path) -> None:
    verified = verify_read(shop, NOT_YORK, "null_filter")
    assert not isinstance(verified, str), verified
    assert sorted(verified.result.rows) == [("Ann",), ("Bob",)]


def test_a_question_that_says_null_is_dropped(root: Path) -> None:
    sql = NULLS
    for q in ("Which customers have a null city? Give the name.",
              "Give the names of customers whose city is Nulls."):  # fmt: skip
        teacher = ScriptedTeacher([sql], {sql: q}, {q: f"SQL: {sql}"})
        out = root / "out"
        for f in out.glob("*") if out.exists() else []:
            f.unlink()
        assert run(root, teacher, "null_filter")["dropped"] == {"question uses SQL words": 1}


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
        "NOT EXISTS(SELECT 1 FROM orders WHERE orders.customer_id = customers.id" in verified.target
    )
    assert "NOT IN" not in verified.target
    assert "anti_t" not in verified.target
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
        "WHERE total = 30 AND customer_id IN (SELECT id FROM customers WHERE city = 'York'))"
    )
    canonical = PATTERNS["anti_join"].canonical
    assert canonical is not None
    target = canonical(sql)
    assert "(SELECT id FROM customers WHERE city = 'York')" in target
    assert "orders.customer_id IN" in target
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


# --- pilot 2 review (26 Nov): wrong-gold classes a rule can catch ----------------------------

TOWER = [
    "create table building (id integer primary key, years_tallest text, height integer)",
    "insert into building values (1, '1926-1930', 204), (2, '1931-1950', 381)",
    "create table survey (customer_id integer primary key references customers(id), score real)",
    "insert into survey values (1, 4.5), (3, 2.0)",
    "create table visit (customer_id integer references customers(id), day text)",
    "create unique index one_visit on visit(customer_id)",
    "create table stay (customer_id integer, room integer, kind text)",
    "create unique index one_suite on stay(customer_id) where kind = 'suite'",
    "insert into visit values (1, '2025-01-01')",
]


@pytest.fixture
def tower(tmp_path: Path) -> Path:
    path = tmp_path / "tower.sqlite"
    build(path, SHOP + TOWER)
    return path


def test_a_ratio_over_a_text_column_is_dropped(tower: Path) -> None:
    # a text year range CAST to REAL is its first year: "1926" / height means nothing
    sql = "SELECT id, CAST(years_tallest AS REAL) / height FROM building"
    assert verify_read(tower, sql, "ratio") == "ratio over a text column"


def test_a_text_column_inside_a_condition_is_not_an_operand(tower: Path) -> None:
    sql = ("SELECT CAST(COUNT(CASE WHEN city = 'York' THEN 1 END) AS REAL) / "
           "(SELECT COUNT(*) FROM customers WHERE name <> 'Zed') FROM customers")  # fmt: skip
    verified = verify_read(tower, sql, "ratio")
    assert not isinstance(verified, str), verified


@pytest.mark.parametrize(
    "child",
    [
        "survey AS s ON s.customer_id = c.id",  # the child's primary key
        "visit AS s ON s.customer_id = c.id",  # a unique index
    ],
)
def test_a_left_join_count_that_can_only_be_zero_or_one_is_dropped(tower: Path, child: str) -> None:
    sql = f"SELECT c.name, count(s.customer_id) FROM customers AS c LEFT JOIN {child} GROUP BY c.id"
    assert verify_read(tower, sql, "left_join_count") == "joined rows unique per parent"


def test_a_left_join_count_over_many_children_is_kept(tower: Path) -> None:
    verified = verify_read(tower, LEFT, "left_join_count")
    assert not isinstance(verified, str), verified


def _kept(example_id: str, pattern: str, target: str, db_path: str) -> Example:
    return Example(id=example_id, source="own-read", db_id="tower", db_path=db_path,
                   question="Q?", category="read", action="sql", target=target,
                   meta={"pattern": pattern, "naive": []})  # fmt: skip


def test_refilter_keeps_three_patterns_and_applies_rules_and_review(tower: Path) -> None:
    rel = tower.name
    examples = [
        _kept("a", "left_join_count", LEFT, rel),
        _kept("b", "ratio", "SELECT id, CAST(years_tallest AS REAL) / height FROM building", rel),
        _kept("c", "left_join_count", "SELECT c.name, count(s.customer_id) FROM customers AS c "
              "LEFT JOIN survey AS s ON s.customer_id = c.id GROUP BY c.id", rel),
        _kept("d", "anti_join", "SELECT name FROM customers WHERE NOT EXISTS(SELECT 1 FROM "
              "customers AS customers_2 WHERE customers_2.id = customers.id AND "
              "customers_2.city = 'York')", rel),
        _kept("e", "ties", TIES, rel),
        _kept("f", "ratio", RATIO, rel),
        _kept("g", "anti_join", "SELECT name FROM customers WHERE NOT EXISTS(SELECT 1 FROM orders "
              "WHERE orders.customer_id = customers.id AND orders.total = 30)", rel),
    ]  # fmt: skip
    kept, dropped = refilter(examples, tower.parent, {"f": "counts log rows, not problems"})
    assert [e.id for e in kept] == ["a", "g"]
    assert {d.id: d.reason for d in dropped} == {
        "b": "ratio over a text column",
        "c": "joined rows unique per parent",
        "d": "self anti-join",
        "e": "pattern not kept",
        "f": "review: counts log rows, not problems",
    }


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST(nowhere AS REAL) / height FROM building",  # a column no table declares
        "SELECT CAST(height AS REAL) / x.height FROM building",  # an unknown qualifier
        "SELECT height FROM building UNION SELECT total FROM orders",  # not one SELECT
    ],
)
def test_a_ratio_that_cannot_be_resolved_counts_as_text(tower: Path, sql: str) -> None:
    from nl2sql.data.own_reads import _ratio_over_text

    assert _ratio_over_text(tower, sql)


def test_a_left_join_to_an_unknown_table_counts_as_one_per_parent(tower: Path) -> None:
    from nl2sql.data.own_reads import _one_per_parent

    sql = "SELECT c.name, count(g.id) FROM customers AS c LEFT JOIN ghost AS g ON g.cid = c.id"
    assert _one_per_parent(tower, sql)


def test_an_anti_join_that_cannot_be_read_counts_as_self() -> None:
    from nl2sql.data.own_reads import _self_anti_join

    assert _self_anti_join("SELECT 1 UNION SELECT 2")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ROUND(years_tallest, 1) / height FROM building",
        "SELECT COALESCE(years_tallest, 0) / height FROM building",
        "SELECT CASE WHEN height > 0 THEN years_tallest END / height FROM building",
        # the alias b means building outside and orders inside: resolved per scope
        "SELECT b.years_tallest / (SELECT count(*) FROM orders AS b WHERE b.total > 0) "
        "FROM building AS b",
    ],
)
def test_a_text_operand_inside_a_wrapper_is_caught(tower: Path, sql: str) -> None:
    from nl2sql.data.own_reads import _ratio_over_text

    assert _ratio_over_text(tower, sql)


def test_an_alias_reused_in_a_subquery_resolves_to_its_own_table(tower: Path) -> None:
    from nl2sql.data.own_reads import _ratio_over_text

    sql = ("SELECT CAST(b.height AS REAL) / (SELECT max(b.total) FROM orders AS b) "
           "FROM building AS b")  # fmt: skip
    assert not _ratio_over_text(tower, sql)


@pytest.mark.parametrize(
    "child",
    [
        # an equality under OR does not bind the join to the unique column
        "survey AS s ON s.customer_id = c.id OR s.score = c.id",
        # a partial unique index allows many rows per parent
        "stay AS s ON s.customer_id = c.id",
    ],
)
def test_a_join_that_is_not_bound_to_a_unique_key_is_not_one_per_parent(
    tower: Path, child: str
) -> None:
    from nl2sql.data.own_reads import _one_per_parent

    sql = f"SELECT c.name, count(s.customer_id) FROM customers AS c LEFT JOIN {child} GROUP BY c.id"
    assert not _one_per_parent(tower, sql)
