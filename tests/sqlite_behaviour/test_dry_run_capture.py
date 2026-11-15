"""Dry run with temporary logging triggers on every table, then rollback.

Replaces spikes/diff_test.py and spikes/diff2.py. Facts from PLAN.md §4.5 ("How changes are
recorded", "Known gap from testing"). The helper here is a test-only copy of the spike's
mechanism; the real executor implements it in phase 2 slice 4.
"""

import sqlite3
from pathlib import Path

import pytest

Change = tuple[str, str, str | None, str | None]  # table, op, old, new
SchemaRow = tuple[str, str, str | None]


def _schema(con: sqlite3.Connection) -> list[SchemaRow]:
    rows = con.execute(
        "select type, name, sql from sqlite_master where name not like 'sqlite_%'"
    ).fetchall()
    return sorted((str(t), str(n), s) for t, n, s in rows)


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def dry_run(db: Path, sql: str) -> tuple[list[Change], list[tuple[str, str, str]]]:
    """Return (row changes, schema changes) for `sql`, leaving the database unchanged."""
    con = sqlite3.connect(db, isolation_level=None)
    try:
        con.execute("pragma foreign_keys=on")
        con.execute("create temp table _chg(tbl text, op text, old text, new text)")
        tables = [
            str(r[0])
            for r in con.execute(
                "select name from main.sqlite_master "
                "where type='table' and name not like 'sqlite_%'"
            )
        ]
        for table in tables:
            cols = [str(r[1]) for r in con.execute(f"pragma table_info({_ident(table)})")]
            old = "||'|'||".join(f"quote(OLD.{_ident(c)})" for c in cols)
            new = "||'|'||".join(f"quote(NEW.{_ident(c)})" for c in cols)
            t, lit = _ident(table), table.replace("'", "''")
            con.execute(
                f'create temp trigger "_u_{lit}" after update on main.{t} '  # noqa: S608 (test-only; names quoted)
                f"when ({old}) is not ({new}) "
                f"begin insert into _chg values ('{lit}','U',{old},{new}); end"
            )
            con.execute(
                f'create temp trigger "_d_{lit}" after delete on main.{t} '  # noqa: S608 (test-only; names quoted)
                f"begin insert into _chg values ('{lit}','D',{old},null); end"
            )
            con.execute(
                f'create temp trigger "_i_{lit}" after insert on main.{t} '  # noqa: S608 (test-only; names quoted)
                f"begin insert into _chg values ('{lit}','I',null,{new}); end"
            )
        before = _schema(con)
        con.execute("begin")
        con.execute(sql)
        changes: list[Change] = [
            (str(a), str(b), c, d) for a, b, c, d in con.execute("select * from _chg")
        ]
        after = _schema(con)
        con.execute("rollback")
    finally:
        con.close()
    schema_diff = [("-", t, n) for t, n, s in before if (t, n, s) not in after] + [
        ("+", t, n) for t, n, s in after if (t, n, s) not in before
    ]
    return changes, schema_diff


def state(db: Path) -> tuple[object, ...]:
    con = sqlite3.connect(db)
    try:
        return (
            con.execute("select * from cat order by id").fetchall(),
            con.execute("select * from prod order by id").fetchall(),
            con.execute("select * from log").fetchall(),
            _schema(con),
        )
    finally:
        con.close()


@pytest.fixture
def db(cascade_db: Path) -> Path:
    return cascade_db


def test_cascaded_deletes_in_other_tables_are_recorded(db: Path) -> None:
    changes, _ = dry_run(db, "delete from cat where id=1")
    assert ("cat", "D", "1|'tea'", None) in changes
    deleted_prod = {c[2] for c in changes if c[:2] == ("prod", "D")}
    assert deleted_prod == {"1|'green'|1|10.0|X'00FF'", "2|'black'|1|10.0|NULL"}


def test_update_records_old_and_new_and_rows_written_by_user_triggers(db: Path) -> None:
    changes, _ = dry_run(db, "update prod set price=11 where id=1")
    assert changes == [
        ("prod", "U", "1|'green'|1|10.0|X'00FF'", "1|'green'|1|11.0|X'00FF'"),
        ("log", "I", None, "'price changed'"),
    ]


def test_no_change_update_records_no_row_change(db: Path) -> None:
    changes, _ = dry_run(db, "update prod set price=price where id=2")
    assert [c for c in changes if c[0] == "prod"] == []
    # The user's own trigger still fires; its insert is recorded.
    assert ("log", "I", None, "'price changed'") in changes


def test_upsert_is_recorded_as_an_update(db: Path) -> None:
    changes, _ = dry_run(
        db,
        "insert into prod(name,cat_id,price) values('black',2,7) "
        "on conflict(name) do update set price=excluded.price",
    )
    assert ("prod", "U", "2|'black'|1|10.0|NULL", "2|'black'|1|7.0|NULL") in changes


def test_insert_or_replace_hides_the_displaced_row(db: Path) -> None:
    # Known gap (PLAN.md §4.5): the row with name 'green' (id 1) is silently deleted, but no
    # delete is recorded. This is why the gate rejects OR REPLACE / REPLACE INTO.
    changes, _ = dry_run(
        db, "insert or replace into prod(id,name,cat_id,price) values(9,'green',2,5)"
    )
    assert changes == [("prod", "I", None, "9|'green'|2|5.0|NULL")]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("drop table log", [("-", "table", "log")]),
        ("alter table prod add column stock int", [("-", "table", "prod"), ("+", "table", "prod")]),
        (
            "alter table prod rename column price to cost",
            [("-", "table", "prod"), ("+", "table", "prod")],
        ),
    ],
)
def test_schema_changes_fire_no_row_triggers_but_show_in_the_schema_diff(
    db: Path, sql: str, expected: list[tuple[str, str, str]]
) -> None:
    changes, schema_diff = dry_run(db, sql)
    assert changes == []
    assert schema_diff == expected


def test_delete_without_where_records_every_row(db: Path) -> None:
    changes, _ = dry_run(db, "delete from prod")
    assert sorted(c[2] or "" for c in changes if c[:2] == ("prod", "D")) == [
        "1|'green'|1|10.0|X'00FF'",
        "2|'black'|1|10.0|NULL",
        "3|'mocha'|2|20.0|NULL",
    ]


def test_every_dry_run_leaves_data_schema_and_temp_objects_unchanged(db: Path) -> None:
    before = state(db)
    for sql in [
        "delete from cat where id=1",
        "update prod set price=11 where id=1",
        "insert or replace into prod(id,name,cat_id,price) values(9,'green',2,5)",
        "drop table log",
        "alter table prod add column stock int",
        "delete from prod",
    ]:
        dry_run(db, sql)
    assert state(db) == before


def test_without_rowid_table_and_plain_insert_are_captured(tmp_path: Path) -> None:
    db = tmp_path / "kv.db"
    con = sqlite3.connect(db)
    con.executescript(
        "create table kv(k text primary key, v text) without rowid; insert into kv values('a','1');"
    )
    con.close()
    changes, _ = dry_run(db, "update kv set v='2'")
    assert changes == [("kv", "U", "'a'|'1'", "'a'|'2'")]
    changes, _ = dry_run(db, "insert into kv values('b','3')")
    assert changes == [("kv", "I", None, "'b'|'3'")]


def test_logging_trigger_works_under_an_update_tier_authorizer(cascade_db: Path) -> None:
    # PLAN.md §4.5: the dry run runs with the authorizer on. The executor's own logger writes
    # to temp._chg; that one insert is allowed, and the tier still denies other operations.
    con = sqlite3.connect(cascade_db, isolation_level=None)
    try:
        con.execute("create temp table _chg(op text, old text, new text)")
        con.execute(
            "create temp trigger _u after update on main.prod begin "
            "insert into _chg values('U', OLD.price, NEW.price); end"
        )
        allowed = {
            sqlite3.SQLITE_UPDATE,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_FUNCTION,
        }

        def auth(
            action: int, arg1: str | None, arg2: str | None, dbn: str | None, trig: str | None
        ) -> int:
            if action == sqlite3.SQLITE_INSERT and dbn == "temp" and arg1 == "_chg":
                return sqlite3.SQLITE_OK if trig == "_u" else sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_INSERT and dbn == "main" and arg1 == "log":
                return sqlite3.SQLITE_OK  # the user's own trigger, approved for this test
            return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY

        con.execute("begin")
        con.set_authorizer(auth)
        con.execute("update prod set price=99 where id=3")
        assert con.execute("select * from _chg").fetchall() == [("U", "20.0", "99.0")]
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            con.execute("delete from prod")
        con.set_authorizer(None)
        con.execute("rollback")
    finally:
        con.close()
