"""The context builder reads a live MySQL database into the same tables as SQLite gives
(phase 5 slice 5.1), so one prompt format serves both engines."""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from nl2sql.data.context import CONFIGS, build_context, read_schema_mysql
from nl2sql.data.schema_text import Table, read_schema
from nl2sql.sample_dbs import build_sqlite

from .conftest import Connect


def _same_apart_from_types(sqlite_tables: Sequence[Table], mysql_tables: Sequence[Table]) -> None:
    def shape(tables: Sequence[Table]) -> list[Any]:
        return [
            (t.name, [(c.name, c.primary_key, c.values) for c in t.columns],
             sorted(t.foreign_keys))
            for t in sorted(tables, key=lambda t: t.name)  # MySQL lists tables by name
        ]  # fmt: skip

    assert shape(mysql_tables) == shape(sqlite_tables)


def test_mysql_gives_the_same_tables_keys_and_values_as_sqlite(
    tmp_path: Path, mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    for name in ("shop", "clinic", "makerspace"):
        sqlite_tables = read_schema(build_sqlite(name, tmp_path / f"{name}.sqlite"))
        database = mysql_db(name)
        con = as_tier("read", database)
        mysql_tables = read_schema_mysql(con, database)
        _same_apart_from_types(sqlite_tables, mysql_tables)
        assert all(c.type for t in mysql_tables for c in t.columns)


def test_schema_only_on_mysql_has_no_keys_or_values(
    mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    database = mysql_db("shop")
    text = build_context(read_schema_mysql(as_tier("read", database), database), CONFIGS["schema"])
    assert "primary key" not in text
    assert "Foreign keys:" not in text
    assert "[values:" not in text


def test_reading_the_schema_twice_gives_the_same_tables(
    mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    database = mysql_db("clinic")
    con = as_tier("read", database)
    first = read_schema_mysql(con, database)
    assert read_schema_mysql(con, database) == first


def test_odd_names_long_values_and_another_default_database_are_handled(
    mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    database, other = mysql_db("shop"), mysql_db("clinic")
    admin = as_tier("admin", database)
    with admin.cursor() as cur:
        cur.execute("create table `odd%s` (`rate%` varchar(10), `v` varchar(10), long_text text)")
        long = "x" * 5000
        cur.execute(
            f"insert into `odd%s` values ('a', 'A', '{long}'), ('a', 'a', '{long}'), "
            f"('b', 'a', '{long}')"
        )
    admin.commit()
    con = as_tier("read", other)  # default database differs from the one read
    tables = {t.name: t for t in read_schema_mysql(con, database)}
    odd = {c.name: c.values for c in tables["odd%s"].columns}
    assert odd["rate%"] == ("a", "b")
    assert odd["v"] == ("a", "A")  # grouped on exact bytes, not the column's collation
    assert odd["long_text"] == ()  # too long: never put in a prompt
    assert "appointments" not in tables  # the other database's tables are not read
