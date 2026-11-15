"""Throwaway SQLite databases for the engine-behaviour tests.

These tests pin down the SQLite and sqlglot behaviour the safety design depends on
(PLAN.md §4.5, build_questions.md §18). They replace the scripts in spikes/. Every
database lives under pytest's tmp_path, so nothing touches a real database.
"""

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest


def build(path: Path, script: str) -> Path:
    con = sqlite3.connect(path)
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()
    return path


@pytest.fixture
def shop_db(tmp_path: Path) -> Path:
    """Two tables with data: users(3 rows), orders(3 rows)."""
    return build(
        tmp_path / "shop.db",
        """
        create table users(id integer primary key, name text, age int);
        insert into users values (1,'a',20),(2,'b',30),(3,'c',40);
        create table orders(id integer primary key, user_id int, amt real);
        insert into orders values (1,1,5),(2,1,7),(3,2,9);
        """,
    )


@pytest.fixture
def trigger_db(tmp_path: Path) -> Path:
    """users has an AFTER INSERT trigger that deletes from audit, then inserts into it."""
    return build(
        tmp_path / "trig.db",
        """
        create table users(id integer primary key, name text, age int);
        insert into users values (1,'a',20),(2,'b',30);
        create table audit(msg text);
        create trigger tr after insert on users begin
            delete from audit; insert into audit values ('x');
        end;
        insert into audit values ('keep');
        """,
    )


@pytest.fixture
def cascade_db(tmp_path: Path) -> Path:
    """cat -> prod with ON DELETE CASCADE, a BLOB column, and a user trigger writing to log."""
    return build(
        tmp_path / "cascade.db",
        """
        pragma foreign_keys=on;
        create table cat(id integer primary key, name text unique);
        create table prod(
            id integer primary key, name text unique,
            cat_id int references cat(id) on delete cascade, price real, img blob);
        create table log(msg text);
        create trigger user_tr after update on prod begin
            insert into log values ('price changed');
        end;
        insert into cat values (1,'tea'),(2,'coffee');
        insert into prod values
            (1,'green',1,10,x'00ff'), (2,'black',1,10,null), (3,'mocha',2,20,null);
        """,
    )


@pytest.fixture
def connect() -> Iterator[Callable[..., sqlite3.Connection]]:
    """Open connections that are all closed at teardown."""
    opened: list[sqlite3.Connection] = []

    def _open(target: str | Path, **kwargs: object) -> sqlite3.Connection:
        con: sqlite3.Connection = sqlite3.connect(target, **kwargs)  # type: ignore[call-overload]
        opened.append(con)
        return con

    yield _open
    for con in opened:
        con.close()
