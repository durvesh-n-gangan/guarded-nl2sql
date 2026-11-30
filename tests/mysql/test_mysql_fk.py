"""Foreign-key inference on MySQL gives the same candidates as on SQLite (phase 5 slice 5.2)."""

from collections.abc import Callable
from pathlib import Path

from nl2sql.data.context import read_schema_mysql
from nl2sql.data.fk_infer import Inference, infer_mysql, infer_sqlite, strip_keys
from nl2sql.data.schema_text import read_schema
from nl2sql.sample_dbs import build_sqlite

from .conftest import Connect


def _keys(result: Inference) -> set[tuple[str, str, str, str]]:
    return {(c.table, c.column, c.ref_table, c.ref_column) for c in result.keys}


def test_mysql_and_sqlite_infer_the_same_keys(
    tmp_path: Path, mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    for name in ("shop", "clinic", "makerspace"):
        db = build_sqlite(name, tmp_path / f"{name}.sqlite")
        sqlite_found = infer_sqlite(db, strip_keys(read_schema(db)))
        database = mysql_db(name)
        con = as_tier("read", database)
        mysql_found = infer_mysql(con, database, strip_keys(read_schema_mysql(con, database)))
        assert _keys(mysql_found) == _keys(sqlite_found), name
        assert mysql_found.timed_out == ()
        declared = {(t.name, *fk) for t in read_schema(db) for fk in t.foreign_keys}
        if declared:
            assert _keys(sqlite_found) & declared, name  # finds at least some real keys
        else:  # makerspace declares none: the case inference is for
            assert _keys(sqlite_found) == {
                ("bookings", "member_id", "members", "id"),
                ("bookings", "tool_id", "tools", "id"),
                ("trainings", "member_id", "members", "id"),
                ("trainings", "tool_id", "tools", "id"),
            }


def test_mysql_text_keys_compare_exact_bytes(
    mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    database = mysql_db("shop")
    admin = as_tier("admin", database)
    with admin.cursor() as cur:
        cur.execute("create table colour (colour_code varchar(5) primary key)")
        cur.execute("insert into colour values ('red'), ('blue')")
        cur.execute("create table paint (pid int primary key, colour_code varchar(5))")
        cur.execute("insert into paint values (1, 'RED'), (2, 'BLUE')")
    admin.commit()
    con = as_tier("read", database)
    tables = [t for t in read_schema_mysql(con, database) if t.name in ("colour", "paint")]
    result = infer_mysql(con, database, strip_keys(tables))
    assert _keys(result) == set()  # 'RED' is not 'red', as in SQLite
    assert [c.ref_table for c in result.low_overlap] == ["colour"]
