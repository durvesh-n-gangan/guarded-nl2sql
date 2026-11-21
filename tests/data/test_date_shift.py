"""Recent-date copies of Spider reads (phase 4 slice 4.7; PLAN.md §5 mix change, step 1).

The first training round had almost no answerable question naming a recent year, while
refusals named 2025, and the tuned models refused answerable dated questions. A read that
filters on a year or a date is copied onto a copy of its database with every date-like
column moved forward by a whole number of years; the SQL literals and the question's years
move with it, and the copy is kept only if the executor gives the original answer, shifted.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from nl2sql.data.date_shift import ShiftRejected, shift_example, shift_years_for
from nl2sql.data.records import Example

from .conftest import build

TRACK = [
    "create table track (id integer primary key, name text, year_opened integer, "
    "capacity integer, opened_on text)",
    "insert into track values (1, 'North', 1995, 2000, '1995-04-01'), "
    "(2, 'East', 2001, 1999, '2001-02-28'), (3, 'West', 2004, 2005, '2004-02-29'), "
    "(4, 'South', 2008, 2008, '2008-12-31')",
]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    build(tmp_path / "data" / "dbs" / "race" / "race.sqlite", TRACK)
    return tmp_path / "data"


def read(question: str, sql: str) -> Example:
    return Example(
        id="spider-train_spider-7", source="spider", db_id="race",
        db_path="dbs/race/race.sqlite", question=question, category="read", action="sql",
        target=sql,
    )  # fmt: skip


def values(db: Path, sql: str) -> list[tuple[object, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_the_shift_is_a_multiple_of_four_that_lands_in_recent_years() -> None:
    assert shift_years_for(2008) == 16  # 2024; a multiple of 4 keeps 29 February valid
    assert shift_years_for(2011) == 12  # 2023
    assert shift_years_for(2023) == 0  # already recent: nothing to do
    assert shift_years_for(1950) == 76


def test_a_year_filter_is_shifted_in_the_sql_the_question_and_the_data(root: Path) -> None:
    before = (root / "dbs/race/race.sqlite").read_bytes()
    out = shift_example(read("Which tracks opened after 2000?",
                             "SELECT name FROM track WHERE year_opened > 2000"), root, root / "shifted")  # fmt: skip
    assert out.question == "Which tracks opened after 2016?"
    assert out.target == "SELECT name FROM track WHERE year_opened > 2016"
    assert out.source == "spider-dated"
    assert out.id == "spider-dated-train_spider-7"
    assert out.db_id == "race"  # same database id: stays on the same side of the split
    assert out.meta["shift_years"] == 16
    assert out.meta["from_id"] == "spider-train_spider-7"
    shifted = root / out.db_path
    assert values(shifted, "select year_opened, capacity, opened_on from track where id = 3") == [
        (2020, 2005, "2020-02-29")  # capacity is not a date and is left alone
    ]
    assert (root / "dbs/race/race.sqlite").read_bytes() == before  # the original is untouched


def test_a_date_string_filter_and_a_between_are_shifted(root: Path) -> None:
    out = shift_example(read("List tracks opened between 2001-01-01 and 2004-12-31.",
                             "SELECT name FROM track WHERE opened_on BETWEEN '2001-01-01' AND '2004-12-31'"),
                        root, root / "shifted")  # fmt: skip
    assert out.question == "List tracks opened between 2017-01-01 and 2020-12-31."
    assert "'2017-01-01'" in out.target
    assert "'2020-12-31'" in out.target


def test_a_year_missing_from_the_question_is_rejected(root: Path) -> None:
    with pytest.raises(ShiftRejected, match="question"):
        shift_example(read("Which tracks are new?", "SELECT name FROM track WHERE year_opened > 2000"),
                      root, root / "shifted")  # fmt: skip


def test_another_year_in_the_question_that_the_sql_does_not_use_is_rejected(root: Path) -> None:
    with pytest.raises(ShiftRejected, match="question"):
        shift_example(read("Since 1990, which tracks opened after 2000?",
                           "SELECT name FROM track WHERE year_opened > 2000"), root, root / "shifted")  # fmt: skip


def test_a_read_without_a_date_filter_is_rejected(root: Path) -> None:
    with pytest.raises(ShiftRejected, match="no date"):
        shift_example(read("Which tracks hold more than 2000?", "SELECT name FROM track WHERE capacity > 2000"),
                      root, root / "shifted")  # fmt: skip


def test_an_empty_result_is_rejected(root: Path) -> None:
    with pytest.raises(ShiftRejected, match="empty"):
        shift_example(read("Which tracks opened after 2010?", "SELECT name FROM track WHERE year_opened > 2010"),
                      root, root / "shifted")  # fmt: skip


def test_a_result_that_holds_years_is_compared_shifted(root: Path) -> None:
    out = shift_example(read("When did tracks open after 2000?",
                             "SELECT name, year_opened FROM track WHERE year_opened > 2000"),
                        root, root / "shifted")  # fmt: skip
    assert values(root / out.db_path, out.target) == [
        ("East", 2017),
        ("West", 2020),
        ("South", 2024),
    ]


def test_a_unique_year_column_is_shifted_without_collisions(tmp_path: Path) -> None:
    root = tmp_path / "data"
    build(root / "dbs" / "f1" / "f1.sqlite", [
        "create table seasons (year integer primary key, url text)",
        "insert into seasons values (2000, 'a'), (2004, 'b'), (2008, 'c'), (2012, 'd')",
    ])  # fmt: skip
    e = Example(id="spider-train_spider-9", source="spider", db_id="f1",
                db_path="dbs/f1/f1.sqlite", question="Which seasons came after 2004?",
                category="read", action="sql", target="SELECT url FROM seasons WHERE year > 2004")  # fmt: skip
    out = shift_example(e, root, root / "shifted")
    assert out.question == "Which seasons came after 2016?"
    assert values(root / out.db_path, "select year from seasons order by year") == [
        (2012,),
        (2016,),
        (2020,),
        (2024,),
    ]


def test_a_text_code_column_is_not_taken_for_a_date(tmp_path: Path) -> None:
    root = tmp_path / "data"
    build(root / "dbs" / "post" / "post.sqlite", [
        "create table office (id integer primary key, zip text, built_year integer)",
        "insert into office values (1, '1999', 2001), (2, '2004', 2008)",
    ])  # fmt: skip
    e = Example(id="spider-train_spider-3", source="spider", db_id="post",
                db_path="dbs/post/post.sqlite", question="Which offices were built after 2001?",
                category="read", action="sql", target="SELECT zip FROM office WHERE built_year > 2001")  # fmt: skip
    out = shift_example(e, root, root / "shifted")
    assert values(root / out.db_path, "select zip, built_year from office order by id") == [
        ("1999", 2017),
        ("2004", 2024),  # the zip codes are left alone
    ]


def test_a_very_large_shift_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "data"
    build(root / "dbs" / "old" / "old.sqlite", [
        "create table ship (id integer primary key, launch_year integer)",
        "insert into ship values (1, 1850), (2, 1900)",
    ])  # fmt: skip
    e = Example(id="spider-train_spider-4", source="spider", db_id="old",
                db_path="dbs/old/old.sqlite", question="Which ships launched after 1850?",
                category="read", action="sql", target="SELECT id FROM ship WHERE launch_year > 1850")  # fmt: skip
    with pytest.raises(ShiftRejected, match="old years"):
        shift_example(e, root, root / "shifted")
