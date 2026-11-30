"""Table retrieval (PLAN.md §4.1 size rule, phase 5 slice 5.5): the whole schema up to
``RETRIEVE_ABOVE`` tables; above that, the tables the question points to, plus the tables that
join two of them."""

import pytest

from nl2sql.data.schema_text import Column, Table
from nl2sql.data.table_retrieval import (
    RETRIEVE_ABOVE,
    needed_tables,
    prompt_tables,
    rank_tables,
    retrieve,
)
from nl2sql.data.value_match import Match


def _t(name: str, *cols: str, fks: tuple[tuple[str, str, str], ...] = ()) -> Table:
    return Table(name, tuple(Column(c, "text", i == 0) for i, c in enumerate(cols)), fks)


SCHEMA = (
    _t("singer", "singer_id", "name", "country"),
    _t("concert", "concert_id", "concert_name", "stadium_id",
       fks=(("stadium_id", "stadium", "stadium_id"),)),
    _t("stadium", "stadium_id", "location", "capacity"),
    _t("singer_in_concert", "concert_id", "singer_id",
       fks=(("concert_id", "concert", "concert_id"), ("singer_id", "singer", "singer_id"))),
    _t("ticket_sales", "sale_id", "amount"),
    _t("weather_log", "log_id", "temperature"),
)  # fmt: skip


def test_tables_named_in_the_question_rank_first() -> None:
    ranked = rank_tables(SCHEMA, "What is the capacity of each stadium?")
    assert ranked[0] == "stadium"


def test_column_names_and_plurals_count() -> None:
    assert rank_tables(SCHEMA, "Show the temperature readings")[0] == "weather_log"
    assert rank_tables(SCHEMA, "How many singers are there?")[0] == "singer"


def test_value_matches_point_to_their_table() -> None:
    ranked = rank_tables(SCHEMA, "Who sang in Paris?", [Match("stadium", "location", "Paris")])
    assert ranked[0] == "stadium"


def test_ties_keep_schema_order() -> None:
    assert rank_tables(SCHEMA, "nothing in common") == [t.name for t in SCHEMA]


def test_a_bridge_table_joining_two_chosen_tables_is_added() -> None:
    chosen = retrieve(SCHEMA, "Which singers performed at each concert?", k=2)
    assert {"singer", "concert"} <= set(chosen)
    assert "singer_in_concert" in chosen  # joins the two
    assert "weather_log" not in chosen


def test_the_whole_schema_is_kept_up_to_the_threshold() -> None:
    assert prompt_tables(SCHEMA, "capacity of stadiums") == SCHEMA
    big = tuple(_t(f"t{i}", f"t{i}_id", f"col{i}") for i in range(RETRIEVE_ABOVE + 1))
    kept = prompt_tables(big, "show col3 values", k=4)
    assert len(kept) < len(big)
    assert kept[0].name == "t3"
    assert [t.name for t in kept] == sorted((t.name for t in kept), key=lambda n: int(n[1:]))
    assert RETRIEVE_ABOVE == 20


@pytest.mark.parametrize(
    ("sql", "expected"),
    [("SELECT name FROM singer WHERE country = 'France'", {"singer"}),
     ("SELECT T1.name FROM singer AS T1 JOIN singer_in_concert AS T2 "
      "ON T1.singer_id = T2.singer_id", {"singer", "singer_in_concert"}),
     ("SELECT name FROM Singer WHERE singer_id IN (SELECT singer_id FROM singer_in_concert)",
      {"singer", "singer_in_concert"}),
     ("WITH s AS (SELECT * FROM stadium) SELECT * FROM s", {"stadium"})],
)  # fmt: skip
def test_needed_tables_are_read_from_the_gold_query(sql: str, expected: set[str]) -> None:
    assert needed_tables(sql, SCHEMA) == expected


def test_a_gold_query_that_does_not_parse_needs_nothing_known() -> None:
    assert needed_tables("SELEC nonsense FROM", SCHEMA) is None


def test_when_nothing_scores_the_first_k_tables_are_kept() -> None:
    # the first two, plus the bridge that joins them
    assert retrieve(SCHEMA, "zzz qqq", k=2) == ["singer", "concert", "singer_in_concert"]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [("WITH singer AS (SELECT * FROM singer WHERE singer_id > 1) SELECT * FROM singer",
      {"singer"}),
     ('SELECT * FROM "Singer_In_Concert"', {"singer_in_concert"}),
     ("SELECT * FROM main.stadium", {"stadium"}),
     ("SELECT name FROM singer UNION SELECT location FROM stadium", {"singer", "stadium"}),
     ("SELECT 1", set())],
)  # fmt: skip
def test_needed_tables_edge_cases(sql: str, expected: set[str]) -> None:
    assert needed_tables(sql, SCHEMA) == expected


def test_bridges_match_foreign_key_targets_whatever_their_case() -> None:
    schema = (
        _t("singer", "singer_id", "name"),
        _t("concert", "concert_id", "concert_name"),
        _t("Bridge", "bridge_id", fks=(("a", "Singer", "singer_id"), ("b", "CONCERT", "concert_id"))),
    )  # fmt: skip
    assert retrieve(schema, "singer concert", k=2) == ["singer", "concert", "Bridge"]


def test_twenty_tables_are_all_kept_and_twenty_one_are_retrieved() -> None:
    twenty = tuple(_t(f"t{i}", f"t{i}_id", f"col{i}") for i in range(RETRIEVE_ABOVE))
    assert prompt_tables(twenty, "show col3") == twenty
    more = (*twenty, _t("extra", "extra_id"))
    assert [t.name for t in prompt_tables(more, "show col3 and col5", k=2)] == ["t3", "t5"]


def test_k_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        retrieve(SCHEMA, "singers", k=0)
