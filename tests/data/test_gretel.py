"""Gretel writes: kept only if the context builds, the gate accepts the statement as a write,
it changes the database on a scratch copy, and the values it uses are stated in the question."""

import sqlite3
from pathlib import Path

import pytest

from nl2sql.data.gretel import ContextRefused, build_context_db, convert_row, values_grounded
from nl2sql.data.records import Dropped

CONTEXT = (
    "CREATE TABLE vendor_data (vendor_id INT PRIMARY KEY, vendor_location VARCHAR(20)); "
    "INSERT INTO vendor_data (vendor_id, vendor_location) VALUES (1, 'USA'), (2, 'Canada');"
)


def row(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 7,
        "sql_task_type": "data manipulation",
        "sql_prompt": "Delete all vendors located in 'USA'.",
        "sql_context": CONTEXT,
        "sql": "DELETE FROM vendor_data WHERE vendor_location = 'USA';",
        "domain": "retail",
    }
    base.update(kw)
    return base


def convert(tmp_path: Path, **kw: object):  # type: ignore[no-untyped-def]
    return convert_row(row(**kw), "train", tmp_path / "data", tmp_path / "data" / "built")


def test_a_grounded_effective_delete_is_kept(tmp_path: Path) -> None:
    ex = convert(tmp_path)
    assert ex.category == "write"
    assert ex.write_kind == "delete"
    assert ex.target == "DELETE FROM vendor_data WHERE vendor_location = 'USA'"
    assert ex.id == "gretel-train-7"
    assert ex.db_path == "built/gretel/train-7.sqlite"
    assert ex.used_tables == ("vendor_data",)
    assert ex.meta["tier"] == "DESTRUCTIVE"  # a delete not by primary key
    assert ex.meta["changed"] == ["vendor_data"]
    db = tmp_path / "data" / ex.db_path
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from vendor_data").fetchone() == (2,)  # unchanged
    con.close()


def test_schema_changes_are_kept_as_schema_writes(tmp_path: Path) -> None:
    ex = convert(
        tmp_path,
        sql_task_type="data definition",
        sql_prompt="Add a column named rating to the vendor_data table.",
        sql="ALTER TABLE vendor_data ADD COLUMN rating INT;",
    )
    assert ex.write_kind == "schema"


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"sql": "DELETE FROM vendor_data WHERE vendor_location = 'Mars';",
          "sql_prompt": "Delete vendors in 'Mars'."}, "no change"),
        ({"sql": "SELECT * FROM vendor_data;"}, "not a write"),
        ({"sql": "DELETE FROM nowhere WHERE vendor_location = 'USA';"}, "gate"),
        ({"sql": "INSERT OR REPLACE INTO vendor_data VALUES (1, 'USA');"}, "gate"),
        ({"sql_prompt": "Delete some vendors."}, "values not in question"),
        ({"sql_context": "ATTACH DATABASE 'x.db' AS x;"}, "context"),
        ({"sql_context": "CREATE TABLE t (a INT); CREATE TRIGGER g AFTER INSERT ON t BEGIN "
                         "DELETE FROM t; END;"}, "context"),
        ({"sql_context": "CREATE TABLE ("}, "context"),
        ({"sql_task_type": "analytics and reporting"}, "task type"),
        ({"sql": "UPDATE vendor_data SET vendor_location = 'x\ny' WHERE vendor_id = 1;",
          "sql_prompt": "Set vendor 1 to 'x\ny'"}, "normalise"),
    ],
)  # fmt: skip
def test_drops_carry_their_reason(tmp_path: Path, kw: dict[str, object], reason: str) -> None:
    dropped = convert(tmp_path, **kw)
    assert dropped.reason.startswith(reason), dropped.reason


def test_the_context_builder_refuses_anything_but_tables_and_rows(tmp_path: Path) -> None:
    for context in (
        "PRAGMA writable_schema = 1;",
        "CREATE TABLE a (x INT); DROP TABLE a;",
        "CREATE TEMP TABLE a (x INT);",
        "CREATE VIRTUAL TABLE a USING fts5(x);",
        "CREATE TABLE a (x INT); INSERT INTO a VALUES (load_extension('evil'));",
    ):
        with pytest.raises(ContextRefused):
            build_context_db(context, tmp_path / f"{abs(hash(context))}.sqlite")


def test_context_types_from_other_engines_are_accepted(tmp_path: Path) -> None:
    db = build_context_db(
        "CREATE TABLE a (id INT AUTO_INCREMENT PRIMARY KEY, price DECIMAL(10,2), d DATE); "
        "CREATE INDEX ix ON a (d); CREATE VIEW v AS SELECT id FROM a; "
        "INSERT INTO a (id, price, d) VALUES (1, 2.50, '2024-01-01');",
        tmp_path / "a.sqlite",
    )
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from v").fetchone() == (1,)
    con.close()


@pytest.mark.parametrize(
    ("question", "sql", "grounded"),
    [
        ("Delete vendors in USA", "DELETE FROM t WHERE c = 'USA'", True),
        ("delete vendors in usa", "DELETE FROM t WHERE c = 'USA'", True),
        ("Set price to 2.8 for id 2", "UPDATE t SET p = 2.8 WHERE id = 2", True),
        ("Set the price for product 2", "UPDATE t SET p = 2.8 WHERE id = 2", False),
        ("Remove rows older than 2020", "DELETE FROM t WHERE y < 2020", True),
        ("Delete everything", "DELETE FROM t", True),
        ("Delete rows where count is 0", "DELETE FROM t WHERE n = 0", True),
        ("Delete the empty ones", "DELETE FROM t WHERE n = 0", True),  # 0 and 1 are free
        ("Add a column", "ALTER TABLE t ADD COLUMN r INT", True),
        ("Delete vendors located in Canada", "DELETE FROM t WHERE c = 'CA'", False),
        ("Delete codes starting with 'SC'", "DELETE FROM t WHERE c LIKE 'SC%'", True),
        ("Raise prices by 10% for id 3", "UPDATE t SET p = p * 1.10 WHERE id = 3", True),
        ("Cut prices by 20% for id 3", "UPDATE t SET p = p * 0.8 WHERE id = 3", True),
        ("Delete ids 1,2,3", "DELETE FROM t WHERE id = 123", False),
        ("Delete orders over 1,500", "DELETE FROM t WHERE total > 1500", True),
        ("Add a vendor named Acme", "INSERT INTO t (id, name) VALUES (1, 'Acme')", False),
        ("Add vendor 1 named Acme", "INSERT INTO t (id, name) VALUES (1, 'Acme')", True),
        ("Set the active flag for Acme", "UPDATE t SET active = 1 WHERE name = 'Acme'", True),
        ("Delete product A12 rows", "DELETE FROM t WHERE code = 'A1'", False),
    ],
)
def test_values_grounded(question: str, sql: str, grounded: bool) -> None:
    assert values_grounded(question, sql) is grounded


def test_a_dropped_row_leaves_no_database_file(tmp_path: Path) -> None:
    convert(tmp_path, sql_prompt="Delete some vendors.")
    assert not list((tmp_path / "data" / "built" / "gretel").glob("*.sqlite"))


@pytest.mark.parametrize(
    "context",
    [
        "CREATE TABLE a (x INT); CREATE VIEW v AS SELECT load_extension('x') FROM a;",
        "CREATE TABLE a (x BLOB DEFAULT (randomblob(5)));",
        "CREATE TABLE a (x INT); VACUUM INTO 'x.db';",
        "CREATE TABLE a (x INT) AS SELECT 1;",
        "ATTACH DATABASE 'x.db' AS x;",
        "PRAGMA foreign_keys = off;",
    ],
)
def test_hostile_contexts_are_refused(tmp_path: Path, context: str) -> None:
    with pytest.raises(ContextRefused):
        build_context_db(context, tmp_path / "h.sqlite")


def test_a_runaway_context_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nl2sql.data import gretel

    monkeypatch.setattr(gretel, "CONTEXT_SECONDS", 0.2)
    rows = ", ".join(f"({i})" for i in range(200))
    context = (
        f"CREATE TABLE a (x INT); INSERT INTO a VALUES {rows}; "
        "CREATE TABLE b (x INT); "
        "INSERT INTO b SELECT a1.x FROM a a1, a a2, a a3, a a4;"
    )
    with pytest.raises(ContextRefused):
        build_context_db(context, tmp_path / "r.sqlite")


@pytest.mark.parametrize(
    ("rid", "split"), [("x/../../evil", "train"), ("7", "../x"), ("", "train")]
)
def test_ids_that_are_not_plain_numbers_are_dropped(tmp_path: Path, rid: str, split: str) -> None:
    result = convert_row(row(id=rid), split, tmp_path / "data", tmp_path / "data" / "built")
    assert isinstance(result, Dropped)
    assert result.reason == "bad id"
    assert not (tmp_path / "data" / "built").exists()


def test_a_number_before_a_comma_still_grounds() -> None:
    sql = "INSERT INTO singer VALUES (5, 'Ana Lee', 'Peru', 30)"
    assert values_grounded("Add singer 5, Ana Lee from Peru, aged 30.", sql)
    assert values_grounded("Set the price to 1,250, please.", "UPDATE t SET p = 1250 WHERE id = 1")
    assert not values_grounded("Add singer 6, Ana Lee from Peru, aged 30.", sql)
