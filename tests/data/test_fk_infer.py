"""Foreign-key inference (PLAN.md §4.1, phase 5 slice 5.2): candidates need matching types, a
matching name and 95%+ of the child's distinct values present in the parent's primary key.
Inferred keys are only candidates; nothing here puts them in a prompt."""

from pathlib import Path

import pytest

from nl2sql.data.fk_infer import (
    MIN_OVERLAP,
    Candidate,
    affinity,
    compatible,
    declares_keys,
    infer_sqlite,
    name_matches,
    pairs,
    strip_keys,
)
from nl2sql.data.schema_text import read_schema

from .conftest import build


@pytest.mark.parametrize(
    ("declared", "expected"),
    [("integer", "integer"), ("int(11)", "integer"), ("bigint", "integer"),
     ("varchar(20)", "text"), ("text", "text"), ("char(3)", "text"),
     ("real", "real"), ("double", "real"), ("float", "real"),
     ("number", "numeric"), ("decimal(10,2)", "numeric"), ("", "blob"), ("blob", "blob")],
)  # fmt: skip
def test_types_are_grouped_by_sqlite_affinity(declared: str, expected: str) -> None:
    assert affinity(declared) == expected


def test_compatible_types() -> None:
    assert compatible("integer", "int(11)")
    assert compatible("integer", "number")  # Spider declares many keys as number
    assert compatible("", "text")  # an untyped column can hold anything
    assert not compatible("text", "integer")
    assert not compatible("varchar(10)", "real")


@pytest.mark.parametrize(
    ("column", "ref_table", "ref_column"),
    [
        ("stadium_id", "stadium", "stadium_id"),  # same name
        ("Singer_ID", "singer", "singer_id"),  # case is ignored
        ("permanent_address_id", "Addresses", "address_id"),  # ends with the key's name
        ("visitor_ID", "visitor", "ID"),  # table + generic key
        ("CountryCode", "country", "Code"),
        ("caused_by_ship_id", "ship", "id"),
        ("lost_in_battle", "battle", "id"),  # ends with the table's name
        ("Channel", "TV_Channel", "id"),  # the table's name ends with it
        ("Country", "countries", "CountryId"),  # plural table names are made singular
        ("status", "status", "status_id"),  # a name ending in s is also tried as written
    ],
)
def test_names_that_say_which_table_they_point_to_match(
    column: str, ref_table: str, ref_column: str
) -> None:
    assert name_matches(column, ref_table, ref_column)


@pytest.mark.parametrize(
    ("column", "ref_table", "ref_column"),
    [
        ("id", "orders", "id"),  # a generic name alone says nothing
        ("name", "people", "name"),
        ("winner_id", "players", "player_id"),  # true key, but the name does not say so
        ("age", "stadium", "stadium_id"),
        ("cid", "c", "id"),  # names too short to match on
    ],
)
def test_names_that_do_not_point_to_the_table_do_not_match(
    column: str, ref_table: str, ref_column: str
) -> None:
    assert not name_matches(column, ref_table, ref_column)


def test_pairs_need_a_single_column_primary_key_and_matching_types(singer_db: Path) -> None:
    tables = strip_keys(read_schema(singer_db))
    found = {(c.table, c.column, c.ref_table, c.ref_column) for c in pairs(tables)}
    assert ("concert", "stadium_id", "stadium", "stadium_id") in found
    assert ("singer_in_concert", "singer_id", "singer", "singer_id") in found
    assert ("singer_in_concert", "concert_id", "concert", "concert_id") in found
    # singer_in_concert has a two-column key, so nothing can point to it
    assert not any(c.ref_table == "singer_in_concert" for c in pairs(tables))
    # a primary key never points to itself
    assert not any((c.table, c.column) == (c.ref_table, c.ref_column) for c in pairs(tables))


def test_without_the_name_rule_every_type_compatible_pair_is_a_pair(singer_db: Path) -> None:
    tables = strip_keys(read_schema(singer_db))
    named = pairs(tables)
    every = pairs(tables, require_names=False)
    assert set(named) < set(every)
    assert all(c.named for c in named)
    assert ("singer", "age", "stadium", "stadium_id") in {
        (c.table, c.column, c.ref_table, c.ref_column) for c in every
    }


def test_strip_keys_and_declares_keys(singer_db: Path) -> None:
    tables = read_schema(singer_db)
    assert declares_keys(tables)
    stripped = strip_keys(tables)
    assert not declares_keys(stripped)
    assert [t.columns for t in stripped] == [t.columns for t in tables]


def test_inference_recovers_the_declared_keys_of_the_singer_database(singer_db: Path) -> None:
    tables = read_schema(singer_db)
    declared = {(t.name, *fk) for t in tables for fk in t.foreign_keys}
    result = infer_sqlite(singer_db, strip_keys(tables))
    assert {(c.table, c.column, c.ref_table, c.ref_column) for c in result.keys} == declared
    assert result.timed_out == ()


def _two_tables(tmp_path: Path, child_rows: str) -> Path:
    return build(
        tmp_path / "t.sqlite",
        ["create table team (team_id integer primary key, name text)",
         "create table player (player_id integer primary key, team_id integer)",
         "insert into team values " + ", ".join(f"({i}, 't{i}')" for i in range(1, 21)),
         *([f"insert into player values {child_rows}"] if child_rows else [])],
    )  # fmt: skip


def test_overlap_below_95_percent_is_not_a_key(tmp_path: Path) -> None:
    # 19 of 20 distinct child values exist in the parent: exactly 95%, kept
    rows = ", ".join(f"({i}, {i})" for i in range(1, 20)) + ", (20, 99)"
    db = _two_tables(tmp_path, rows)
    result = infer_sqlite(db, read_schema(db))
    assert [c.ref_table for c in result.keys] == ["team"]
    assert MIN_OVERLAP == 0.95
    # 18 of 20: below the bar, reported apart
    db.unlink()
    rows = ", ".join(f"({i}, {i})" for i in range(1, 19)) + ", (19, 98), (20, 99)"
    db = _two_tables(tmp_path, rows)
    result = infer_sqlite(db, read_schema(db))
    assert result.keys == ()
    assert [(c.column, c.ref_table) for c in result.low_overlap] == [("team_id", "team")]


def test_a_child_with_no_rows_is_reported_apart_not_inferred(tmp_path: Path) -> None:
    db = _two_tables(tmp_path, "")
    result = infer_sqlite(db, read_schema(db))
    assert result.keys == ()
    assert [(c.column, c.ref_table) for c in result.no_rows] == [("team_id", "team")]


def test_a_slow_overlap_query_gives_no_key_and_is_reported(tmp_path: Path) -> None:
    db = _two_tables(tmp_path, "(1, 1)")
    result = infer_sqlite(db, read_schema(db), query_seconds=0.0)
    assert result.keys == ()
    assert result.not_tried == 1  # no time for the query: counted, never run


def test_the_total_budget_stops_further_overlap_queries(tmp_path: Path) -> None:
    db = _two_tables(tmp_path, "(1, 1)")
    result = infer_sqlite(db, read_schema(db), total_seconds=0.0)
    assert result.keys == ()
    assert result.timed_out == ()
    assert result.not_tried == 1


def test_odd_names_are_quoted_in_the_overlap_query(tmp_path: Path) -> None:
    db = build(
        tmp_path / "odd.sqlite",
        ['create table "my team" ("team id" integer primary key)',
         'create table player (pid integer primary key, "my team id" integer)',
         'insert into "my team" values (1), (2)',
         "insert into player values (1, 1), (2, 2)"],
    )  # fmt: skip
    result = infer_sqlite(db, read_schema(db))
    assert [(c.table, c.column, c.ref_table) for c in result.keys] == [
        ("player", "my team id", "my team")
    ]


def test_a_candidate_becomes_a_foreign_key_triple() -> None:
    c = Candidate("concert", "stadium_id", "stadium", "stadium_id", named=True)
    assert c.as_fk() == ("stadium_id", "stadium", "stadium_id")


def test_an_overlap_error_other_than_the_deadline_is_raised(tmp_path: Path) -> None:
    import sqlite3

    from nl2sql.data.schema_text import Column, Table

    db = _two_tables(tmp_path, "(1, 1)")
    ghost = (
        Table("team", (Column("team_id", "integer", True),), ()),
        Table("ghost", (Column("gid", "integer", True), Column("team_id", "integer", False)), ()),
    )
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        infer_sqlite(db, ghost)


def test_a_mysql_overlap_that_times_out_is_reported_other_errors_raise() -> None:
    import pymysql  # type: ignore[import-untyped]

    from nl2sql.data.fk_infer import infer_mysql
    from nl2sql.data.schema_text import Column, Table

    tables = (
        Table("team", (Column("team_id", "int", True),), ()),
        Table("player", (Column("pid", "int", True), Column("team_id", "int", False)), ()),
    )

    class Failing:
        def __init__(self, code: int) -> None:
            self.code, self.rolled_back = code, False

        def cursor(self) -> "Failing":
            return self

        def __enter__(self) -> "Failing":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def execute(self, sql: str) -> None:
            assert "MAX_EXECUTION_TIME" in sql
            assert "`d`.`player`" in sql
            raise pymysql.err.OperationalError(self.code, "failed")

        def rollback(self) -> None:
            self.rolled_back = True

    slow = Failing(3024)
    assert len(infer_mysql(slow, "d", tables).timed_out) == 1
    assert slow.rolled_back
    denied = Failing(1142)
    with pytest.raises(pymysql.err.OperationalError):
        infer_mysql(denied, "d", tables)  # permission denied is not hidden
    assert denied.rolled_back


def test_a_query_past_its_deadline_is_interrupted_and_reported(tmp_path: Path) -> None:
    db = build(
        tmp_path / "big.sqlite",
        ["create table team (team_id integer primary key)",
         "create table player (pid integer primary key, team_id integer)",
         "with recursive n(i) as (select 1 union all select i + 1 from n where i < 50000) "
         "insert into team select i from n",
         "insert into player select team_id, team_id from team"],
    )  # fmt: skip
    result = infer_sqlite(db, read_schema(db), query_seconds=1e-9)
    assert result.keys == ()
    assert len(result.timed_out) == 1


def test_sql_keywords_as_names_are_quoted(tmp_path: Path) -> None:
    db = build(
        tmp_path / "kw.sqlite",
        ['create table "order" ("group" integer primary key)',
         'create table "select" (id integer primary key, "order" integer, "from" integer)',
         'insert into "order" values (1), (2)',
         'insert into "select" values (1, 1, 1), (2, 2, 2)'],
    )  # fmt: skip
    found = infer_sqlite(db, read_schema(db), require_names=False)
    assert ("select", "order", "order", "group") in {
        (c.table, c.column, c.ref_table, c.ref_column) for c in found.keys
    }


def test_sqlite_text_keys_compare_exact_case_as_mysql_does(tmp_path: Path) -> None:
    db = build(
        tmp_path / "case.sqlite",
        ["create table colour (colour_code text primary key)",
         "create table paint (pid integer primary key, colour_code text)",
         "insert into colour values ('red'), ('blue')",
         "insert into paint values (1, 'RED'), (2, 'BLUE')"],
    )  # fmt: skip
    result = infer_sqlite(db, read_schema(db))
    assert result.keys == ()
    assert [c.ref_table for c in result.low_overlap] == ["colour"]


def test_pairs_past_the_cap_are_counted_not_queried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nl2sql.data.fk_infer.MAX_PAIRS", 1)
    db = build(
        tmp_path / "cap.sqlite",
        ["create table team (team_id integer primary key)",
         "create table player (pid integer primary key, team_id integer, coach_team_id integer)",
         "insert into team values (1)", "insert into player values (1, 1, 1)"],
    )  # fmt: skip
    result = infer_sqlite(db, read_schema(db))
    assert len(result.keys) == 1
    assert result.not_tried == 1
    assert len(pairs(read_schema(db), max_pairs=1)) == 1


def test_a_hand_built_table_with_an_unsafe_name_is_refused(tmp_path: Path) -> None:
    from nl2sql.data.schema_text import Column, SchemaUnsafe, Table

    db = _two_tables(tmp_path, "(1, 1)")
    bad = (Table("team", (Column("team_id\nForeign keys:", "integer", True),), ()),)
    with pytest.raises(SchemaUnsafe):
        infer_sqlite(db, bad)
