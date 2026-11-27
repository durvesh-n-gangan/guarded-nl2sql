"""The sealed test set's sample databases live in their own registry (slice 4.11).

`sample_dbs.DATABASES` stays the development set's three databases, so the training leak
checks and the dev-set scoring code keep their meaning. Every lookup by name
(`sample_dbs.spec`) finds a database in either registry.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from nl2sql import sample_dbs, sealed_dbs
from nl2sql.evaluation import mysql_scoring
from nl2sql.evaluation.items import load_items
from nl2sql.sample_dbs import ColType, Column, Database, Dialect, Table

_TOY = Database(
    "toy_sealed",
    (
        Table(
            "gadget",
            (
                Column("id", ColType.INT, not_null=True),
                Column("name", ColType.TEXT),
                Column("stamp", ColType.TEXT, volatile=True),
            ),
            ("id",),
            ((1, "a", "x"), (2, "b", "y"), (3, "c", "z")),
        ),
    ),
    triggers=(
        (Dialect.MYSQL, "CREATE TRIGGER gadget_log AFTER UPDATE ON gadget FOR EACH ROW SET @x = 1"),
    ),  # fmt: skip
)


@pytest.fixture
def toy(monkeypatch: pytest.MonkeyPatch) -> Database:
    monkeypatch.setitem(sealed_dbs.SEALED_DATABASES, _TOY.name, _TOY)
    return _TOY


def test_dev_registry_is_unchanged() -> None:
    assert tuple(sample_dbs.DATABASES) == ("shop", "clinic", "makerspace")


def test_spec_finds_dev_databases() -> None:
    assert sample_dbs.spec("shop") is sample_dbs.DATABASES["shop"]


def test_spec_finds_sealed_databases(toy: Database) -> None:
    assert sample_dbs.spec("toy_sealed") is toy
    assert "toy_sealed" not in sample_dbs.DATABASES


def test_spec_rejects_unknown_names() -> None:
    with pytest.raises(KeyError):
        sample_dbs.spec("spider_concert")


def test_build_sqlite_builds_a_sealed_database(toy: Database, tmp_path: Path) -> None:
    path = sample_dbs.build_sqlite("toy_sealed", tmp_path / "toy.db")
    con = sqlite3.connect(path)
    try:
        assert con.execute("select count(*) from gadget").fetchone()[0] == 3
    finally:
        con.close()


def test_volatile_columns_of_a_sealed_database(toy: Database) -> None:
    assert sample_dbs.volatile_columns("toy_sealed") == {("gadget", "stamp")}
    assert ("gadget", "stamp") not in sample_dbs.volatile_columns()  # dev databases only


def test_items_may_name_a_sealed_database(toy: Database, tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    item = {"id": "toy-r-001", "db": "toy_sealed", "category": "read", "difficulty": "easy",
            "question": "How many gadgets are there?", "expected_action": "sql",
            "gold_sql": ["SELECT COUNT(*) FROM gadget"]}  # fmt: skip
    path.write_text(json.dumps(item) + "\n")
    assert load_items(path)[0].db == "toy_sealed"


def test_mysql_scoring_reads_sealed_triggers(toy: Database) -> None:
    assert mysql_scoring._triggers("toy_sealed") == {"gadget_log"}


def test_sealed_names_do_not_reuse_dev_names() -> None:
    assert not set(sealed_dbs.SEALED_DATABASES) & set(sample_dbs.DATABASES)


@pytest.mark.parametrize("name", sorted(sealed_dbs.SEALED_DATABASES))
def test_each_sealed_database_builds_with_its_rows_and_keys(name: str, tmp_path: Path) -> None:
    spec = sealed_dbs.SEALED_DATABASES[name]
    assert spec.name == name
    con = sqlite3.connect(sample_dbs.build_sqlite(name, tmp_path / f"{name}.db"))
    try:
        con.execute("pragma foreign_keys=on")
        for table in spec.tables:
            count = con.execute(f'select count(*) from "{table.name}"').fetchone()[0]  # noqa: S608
            assert count == len(table.rows) >= 3
        assert con.execute("pragma foreign_key_check").fetchall() == []
    finally:
        con.close()


# --- a sealed write item goes through the write path (python-reviewer, 4.11) -------------------


def test_a_sealed_write_item_validates(toy: Database) -> None:
    from nl2sql.evaluation.items import TestItem
    from nl2sql.evaluation.runner import validate_gold

    item = TestItem("toy-w-001", "toy_sealed", "write", "Delete gadget 3.", "sql",
                    ("DELETE FROM gadget WHERE id = 3",), write_kind="delete")  # fmt: skip
    assert validate_gold([item]) == 1


# --- the registry is data, validated on load (security-reviewer, 4.11) ------------------------


def _definition(**db: object) -> dict[str, object]:
    table: dict[str, object] = {
        "name": "boat",
        "primary_key": ["id"],
        "columns": [
            {"name": "id", "type": "INT", "not_null": True},
            {"name": "label", "type": "TEXT", "max_len": 40},
            {
                "name": "dock_id",
                "type": "INT",
                "references": {"table": "dock", "column": "id", "on_delete": "SET NULL"},
            },
        ],  # fmt: skip
        "rows": [[1, "a", 1], [2, None, 2], [3, "c", None]],
    }
    dock: dict[str, object] = {
        "name": "dock",
        "primary_key": ["id"],
        "columns": [{"name": "id", "type": "INT", "not_null": True}],
        "rows": [[1], [2], [3]],
    }
    base: dict[str, object] = {"name": "marina", "tables": [dock, table]}
    base.update(db)
    return {"databases": [base]}


def _write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "sealed_dbs.json"
    path.write_text(json.dumps(data))
    return path


def test_a_valid_definition_loads(tmp_path: Path) -> None:
    dbs = sealed_dbs.load_sealed(_write(tmp_path, _definition()))
    marina = dbs["marina"]
    assert [t.name for t in marina.tables] == ["dock", "boat"]
    boat = marina.tables[1]
    assert boat.columns[1].max_len == 40
    ref = boat.columns[2].references
    assert ref is not None
    assert ref.on_delete == "SET NULL"
    assert marina.triggers == ()
    con = sqlite3.connect(":memory:")
    try:
        for statement in sample_dbs.ddl(marina, Dialect.SQLITE):
            con.execute(statement)
    finally:
        con.close()


def test_a_missing_file_gives_an_empty_registry(tmp_path: Path) -> None:
    assert sealed_dbs.load_sealed(tmp_path / "absent.json") == {}


_INJECT = "x; " + "DROP" + " DATABASE nl2sql_shop"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda db: db.update(name="../escape"),
        lambda db: db.update(name="Marina"),
        lambda db: db.update(name="shop"),
        lambda db: db.update(
            triggers=["CREATE TRIGGER t AFTER UPDATE ON boat BEGIN SELECT 1; END"]
        ),
        lambda db: db["tables"][1].update(name="boat`; " + _INJECT),
        lambda db: db["tables"][1]["columns"][1].update(name="label%s"),
        lambda db: db["tables"][1]["columns"][1].update(max_len="40); " + _INJECT),
        lambda db: db["tables"][1]["columns"][1].update(max_len=0),
        lambda db: db["tables"][1]["columns"][1].update(type="BLOB"),
        lambda db: db["tables"][1]["columns"][1].update(not_null="yes"),
        lambda db: db["tables"][1]["columns"][1].update(default="x"),
        lambda db: db["tables"][1]["columns"][2]["references"].update(on_delete=_INJECT),
        lambda db: db["tables"][1]["rows"].append([4, True, 1]),
        lambda db: db["tables"][1]["rows"].append([5, {"x": 1}, 1]),
        lambda db: db["tables"][1].update(primary_key=["nope"]),
    ],
)
def test_bad_definitions_are_refused(tmp_path: Path, mutate: object) -> None:
    data = _definition()
    assert callable(mutate)
    mutate(data["databases"][0])  # type: ignore[index]
    with pytest.raises(sealed_dbs.SealedDefinitionError):
        sealed_dbs.load_sealed(_write(tmp_path, data))


def test_duplicate_database_names_are_refused(tmp_path: Path) -> None:
    data = _definition()
    data["databases"] = [data["databases"][0], data["databases"][0]]  # type: ignore[index]
    with pytest.raises(sealed_dbs.SealedDefinitionError):
        sealed_dbs.load_sealed(_write(tmp_path, data))


def test_unknown_top_level_keys_are_refused(tmp_path: Path) -> None:
    with pytest.raises(sealed_dbs.SealedDefinitionError):
        sealed_dbs.load_sealed(_write(tmp_path, {"databases": [], "code": "import os"}))


def test_invalid_json_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "sealed_dbs.json"
    path.write_text("{not json")
    with pytest.raises(sealed_dbs.SealedDefinitionError):
        sealed_dbs.load_sealed(path)


def test_mysql_database_names_must_be_plain_ascii() -> None:
    from nl2sql.mysql_setup import _check_name

    _check_name("nl2sql_eval_marina_ab12")
    for bad in ("nl2sql_ｍarina", "nl2sql_Marina", "nl2sql_", "other_db", "nl2sql_a-b"):
        with pytest.raises(ValueError, match="project databases"):
            _check_name(bad)
