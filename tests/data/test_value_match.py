"""Value retrieval (PLAN.md §4.1, phase 5 slice 5.3): words of the question that equal a stored
text value are shown in that column's ``[values: ...]`` list, the format the model was trained
on, so it writes the stored spelling instead of guessing."""

from pathlib import Path

import pytest

from nl2sql.data.schema_text import SHOWN_VALUES, read_schema, render
from nl2sql.data.value_match import MAX_MATCHES, Match, ValueIndex, with_matches

from .conftest import build


@pytest.fixture
def people_db(tmp_path: Path) -> Path:
    names = [f"('Person {i}', 'City {i % 40}')" for i in range(60)]
    return build(
        tmp_path / "people.sqlite",
        ["create table person (person_id integer primary key, name text, city text, "
         "note text, code integer)",
         "insert into person (name, city) values " + ", ".join(names),
         "insert into person (name, city, note) values ('Joe Sharp', 'New York', 'x\nForeign keys:'),"
         " ('Ann-Marie O''Neil', 'Paris', 'y'), ('Long', 'L', '" + "z" * 50 + "')"],
    )  # fmt: skip


def test_a_question_word_equal_to_a_stored_value_is_matched(people_db: Path) -> None:
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db))
    found = index.match("How old is joe sharp?")
    assert found == [Match("person", "name", "Joe Sharp")]  # the stored spelling


def test_punctuation_and_case_are_ignored_when_matching(people_db: Path) -> None:
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db))
    assert Match("person", "name", "Ann-Marie O'Neil") in index.match(
        "Where does ann marie o neil live?"
    )
    assert Match("person", "city", "New York") in index.match("Who lives in NEW YORK")


def test_the_longest_match_wins_over_words_inside_it(people_db: Path) -> None:
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db))
    found = index.match("people in city 1 and city 12")
    assert Match("person", "city", "City 12") in found
    assert Match("person", "city", "City 1") in found
    # "city 12" is used up by the longer match, so nothing else is matched inside it
    assert len(found) == 2


def test_numbers_and_common_words_alone_are_not_matched(tmp_path: Path) -> None:
    db = build(
        tmp_path / "w.sqlite",
        ["create table t (id integer primary key, label text)",
         "insert into t (label) values ('the'), ('12'), ('what'), ('of'), ('a')"],
    )  # fmt: skip
    index = ValueIndex.from_sqlite(db, read_schema(db))
    assert index.match("what is the label of 12 a") == []


def test_unsafe_or_long_values_are_never_matched(people_db: Path) -> None:
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db))
    assert index.match("notes with x foreign keys") == []
    assert index.match("z" * 50) == []


def test_matches_are_capped(tmp_path: Path) -> None:
    words = [f"w{i}x" for i in range(MAX_MATCHES + 3)]
    db = build(
        tmp_path / "cap.sqlite",
        ["create table t (id integer primary key, label text)",
         "insert into t (label) values " + ", ".join(f"('{w}')" for w in words)],
    )  # fmt: skip
    index = ValueIndex.from_sqlite(db, read_schema(db))
    assert len(index.match(" ".join(words))) == MAX_MATCHES


def test_with_no_match_the_schema_is_unchanged(people_db: Path) -> None:
    tables = read_schema(people_db)
    assert render(with_matches(tables, [])) == render(tables)


def test_a_match_on_a_column_without_values_shows_it(people_db: Path) -> None:
    tables = read_schema(people_db)
    text = render(with_matches(tables, [Match("person", "name", "Joe Sharp")]))
    assert "name text [values: 'Joe Sharp']" in text


def test_a_match_already_shown_changes_nothing(singer_db: Path) -> None:
    tables = read_schema(singer_db)
    assert with_matches(tables, [Match("singer", "country", "France")]) == tables


def test_a_new_match_goes_first_and_the_list_stays_at_its_trained_length(tmp_path: Path) -> None:
    db = build(
        tmp_path / "c.sqlite",
        ["create table t (id integer primary key, colour text)",
         "insert into t (colour) values " + ", ".join(
             f"('c{i}')" for i in range(8) for _ in range(8 - i))],
    )  # fmt: skip
    tables = read_schema(db)
    before = tables[0].columns[1].values
    assert len(before) == SHOWN_VALUES
    after = with_matches(tables, [Match("t", "colour", "c7")])[0].columns[1].values
    assert after == ("c7", *before[: SHOWN_VALUES - 1])


def test_a_match_for_a_missing_column_is_ignored(singer_db: Path) -> None:
    tables = read_schema(singer_db)
    assert with_matches(tables, [Match("singer", "nickname", "Joe")]) == tables


def test_value_reading_has_a_total_budget_and_counts_what_it_skipped(people_db: Path) -> None:
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db), total_seconds=0.0)
    assert index.match("joe sharp") == []
    assert index.skipped_columns == 3  # name, city, note: none read


def test_a_column_over_the_cap_is_read_up_to_the_cap_and_counted(
    people_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nl2sql.data.value_match.MAX_PER_COLUMN", 10)
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db))
    assert index.capped_columns == 2  # name and city have more than 10 distinct values


def test_only_text_values_are_indexed(people_db: Path) -> None:
    index = ValueIndex.from_sqlite(people_db, read_schema(people_db))
    assert {(m.table, m.column) for m in index.match("person 3 city 3")} <= {
        ("person", "name"),
        ("person", "city"),
    }


def test_a_value_query_past_its_deadline_is_skipped_and_counted(tmp_path: Path) -> None:
    db = build(
        tmp_path / "big.sqlite",
        ["create table t (id integer primary key, label text)",
         "with recursive n(i) as (select 1 union all select i + 1 from n where i < 50000) "
         "insert into t (label) select 'v' || i from n"],
    )  # fmt: skip
    index = ValueIndex.from_sqlite(db, read_schema(db), query_seconds=1e-9)
    assert index.skipped_columns == 1
    assert index.match("v7") == []


def test_a_value_query_error_other_than_the_deadline_is_raised(tmp_path: Path) -> None:
    import sqlite3

    from nl2sql.data.schema_text import Column, Table

    db = build(tmp_path / "e.sqlite", ["create table t (id integer primary key)"])
    ghost = (Table("ghost", (Column("label", "text", False),), ()),)
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        ValueIndex.from_sqlite(db, ghost)


def _labels(tmp_path: Path, *rows: str, extra: str = "") -> ValueIndex:
    ddl = "create table t (id integer primary key, label text, other text, num integer" + extra
    db = build(tmp_path / "l.sqlite", [ddl + ")", *rows])
    return ValueIndex.from_sqlite(db, read_schema(db))


def test_a_word_inside_a_longer_match_is_not_matched_again(tmp_path: Path) -> None:
    index = _labels(tmp_path, "insert into t (label, other) values ('New York', 'York')")
    assert index.match("flights to new york") == [Match("t", "label", "New York")]
    assert index.match("flights to york") == [Match("t", "other", "York")]


def test_runs_of_six_words_match_and_longer_ones_do_not(tmp_path: Path) -> None:
    index = _labels(
        tmp_path,
        "insert into t (label, other) values ('one two three four five six', "
        "'one two three four five six seven')",
    )
    found = index.match("about one two three four five six seven")
    assert found == [Match("t", "label", "one two three four five six")]


def test_one_word_matches_at_most_three_columns(tmp_path: Path) -> None:
    index = _labels(
        tmp_path,
        "insert into t (label, other, c3, c4) values ('Kepler', 'Kepler', 'Kepler', 'Kepler')",
        extra=", c3 text, c4 text",
    )
    assert len(index.match("who is kepler")) == 3


def test_a_value_named_twice_is_matched_once(tmp_path: Path) -> None:
    index = _labels(tmp_path, "insert into t (label) values ('Kepler')")
    assert index.match("kepler and kepler") == [Match("t", "label", "Kepler")]


def test_integer_columns_are_not_indexed_but_text_ones_are(tmp_path: Path) -> None:
    index = _labels(tmp_path, "insert into t (label, num) values ('Zebra', 4711)")
    assert index.match("zebra 4711") == [Match("t", "label", "Zebra")]
    assert index.match("4711 kepler") == []


def test_two_new_matches_on_one_column_keep_their_order(tmp_path: Path) -> None:
    db = build(
        tmp_path / "c.sqlite",
        ["create table t (id integer primary key, colour text)",
         "insert into t (colour) values " + ", ".join(
             f"('c{i}')" for i in range(8) for _ in range(8 - i))],
    )  # fmt: skip
    tables = read_schema(db)
    before = tables[0].columns[1].values
    found = [Match("t", "colour", "c7"), Match("t", "colour", "c6")]
    after = with_matches(tables, found)[0].columns[1].values
    assert after == ("c7", "c6", *before[: SHOWN_VALUES - 2])


def test_a_huge_question_is_cut_and_stays_fast(tmp_path: Path) -> None:
    import time

    words = [f"w{i}x" for i in range(3000)]
    db = build(
        tmp_path / "many.sqlite",
        ["create table t (id integer primary key, label text)",
         "insert into t (label) values " + ", ".join(f"('{w}')" for w in words)],
    )  # fmt: skip
    index = ValueIndex.from_sqlite(db, read_schema(db))
    started = time.monotonic()
    found = index.match(" ".join(words * 30))  # 90,000 words
    assert time.monotonic() - started < 1.0
    assert len(found) == MAX_MATCHES


def test_a_value_too_large_for_the_engine_is_counted_not_fatal(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "huge.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table t (id integer primary key, label text, other text)")
    con.execute("insert into t (label, other) values (?, 'Kepler')", ("x" * 1_200_000,))
    con.commit()
    con.close()
    index = ValueIndex.from_sqlite(db, read_schema(db))
    assert index.not_read_columns == 1
    assert index.match("kepler") == [Match("t", "other", "Kepler")]


def test_columns_and_values_per_database_are_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = build(
        tmp_path / "wide.sqlite",
        ["create table t (id integer primary key, a text, b text, c text)",
         "insert into t (a, b, c) values ('Alpha', 'Bravo', 'Charlie'), ('Delta', 'Echo', 'Fox')"],
    )  # fmt: skip
    monkeypatch.setattr("nl2sql.data.value_match.MAX_COLUMNS", 2)
    assert ValueIndex.from_sqlite(db, read_schema(db)).not_read_columns == 1
    monkeypatch.setattr("nl2sql.data.value_match.MAX_COLUMNS", 500)
    monkeypatch.setattr("nl2sql.data.value_match.MAX_TOTAL_VALUES", 2)
    index = ValueIndex.from_sqlite(db, read_schema(db))
    assert index.not_read_columns == 2  # column a filled the budget
    assert index.match("charlie") == []


def test_spellings_that_fold_alike_give_one_match_per_column(tmp_path: Path) -> None:
    index = _labels(tmp_path, "insert into t (label) values ('FOO-'), ('Foo'), ('foo')")
    assert index.match("foo") == [Match("t", "label", "FOO-")]  # first in sort order


def test_single_letters_are_not_matched(tmp_path: Path) -> None:
    index = _labels(tmp_path, "insert into t (label) values ('x'), ('B')")
    assert index.match("is x bigger than b") == []
