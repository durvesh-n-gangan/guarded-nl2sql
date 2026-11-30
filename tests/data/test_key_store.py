"""Confirmation of inferred foreign keys (PLAN.md §4.1, phase 5 slice 5.2): an inferred key
reaches the prompt only after the user confirms it, and each candidate is asked about once."""

import json
from pathlib import Path

import pytest

from nl2sql.data.fk_infer import Candidate, strip_keys
from nl2sql.data.key_store import KeyStore, apply_confirmed
from nl2sql.data.schema_text import read_schema, render

STADIUM = Candidate("concert", "stadium_id", "stadium", "stadium_id", named=True)
SINGER = Candidate("singer_in_concert", "singer_id", "singer", "singer_id", named=True)
WRONG = Candidate("singer", "age", "stadium", "stadium_id", named=False)


def test_a_new_store_has_every_candidate_pending(tmp_path: Path) -> None:
    store = KeyStore(tmp_path / "keys.json", "concert_singer")
    assert store.pending([STADIUM, SINGER]) == [STADIUM, SINGER]
    assert store.confirmed() == ()


def test_decisions_are_remembered_across_loads_so_each_is_asked_once(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    store = KeyStore(path, "concert_singer")
    store.record(STADIUM, confirmed=True)
    store.record(WRONG, confirmed=False)
    again = KeyStore(path, "concert_singer")
    assert again.pending([STADIUM, SINGER, WRONG]) == [SINGER]
    assert again.confirmed() == (STADIUM.key(),)
    assert again.decision(WRONG) is False
    assert again.decision(SINGER) is None


def test_decisions_ignore_case_and_a_later_decision_replaces_an_earlier_one(
    tmp_path: Path,
) -> None:
    store = KeyStore(tmp_path / "keys.json", "db")
    store.record(STADIUM, confirmed=False)
    upper = Candidate("CONCERT", "Stadium_ID", "Stadium", "STADIUM_ID", named=True)
    assert store.decision(upper) is False
    store.record(upper, confirmed=True)
    assert store.decision(STADIUM) is True
    assert len(json.loads((tmp_path / "keys.json").read_text())["decisions"]) == 1


def test_only_confirmed_keys_are_added_to_the_schema(singer_db: Path, tmp_path: Path) -> None:
    tables = strip_keys(read_schema(singer_db))
    store = KeyStore(tmp_path / "keys.json", "concert_singer")
    store.record(STADIUM, confirmed=True)
    store.record(SINGER, confirmed=False)
    text = render(apply_confirmed(tables, store))
    assert "concert.stadium_id = stadium.stadium_id" in text
    assert "singer_in_concert.singer_id = singer.singer_id" not in text


def test_applied_keys_use_the_schema_names_not_the_stored_text(
    singer_db: Path, tmp_path: Path
) -> None:
    tables = strip_keys(read_schema(singer_db))
    store = KeyStore(tmp_path / "keys.json", "concert_singer")
    store.record(Candidate("CONCERT", "STADIUM_ID", "STADIUM", "STADIUM_ID", named=True), True)
    assert "concert.stadium_id = stadium.stadium_id" in render(apply_confirmed(tables, store))


def test_a_stored_key_whose_columns_are_gone_is_left_out(singer_db: Path, tmp_path: Path) -> None:
    tables = strip_keys(read_schema(singer_db))
    store = KeyStore(tmp_path / "keys.json", "concert_singer")
    store.record(Candidate("concert", "venue_id", "stadium", "stadium_id", named=True), True)
    store.record(Candidate("concert", "stadium_id", "arena", "arena_id", named=True), True)
    assert apply_confirmed(tables, store) == tables


def test_a_declared_key_is_not_added_twice(singer_db: Path, tmp_path: Path) -> None:
    tables = read_schema(singer_db)
    store = KeyStore(tmp_path / "keys.json", "concert_singer")
    store.record(STADIUM, confirmed=True)
    assert apply_confirmed(tables, store) == tables


def test_a_store_for_another_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    KeyStore(path, "shop").record(STADIUM, confirmed=True)
    with pytest.raises(ValueError, match="another database"):
        KeyStore(path, "clinic")


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"format": "other", "database": "db", "decisions": []}',
     '{"format": "nl2sql-keys-v1", "database": "db", "decisions": [{"table": "t"}]}',
     '{"format": "nl2sql-keys-v1", "database": "db", "decisions": [{"table": "t", '
     '"column": "c", "ref_table": "r", "ref_column": "k", "confirmed": "yes"}]}'],
)  # fmt: skip
def test_a_damaged_store_is_refused_not_ignored(tmp_path: Path, content: str) -> None:
    path = tmp_path / "keys.json"
    path.write_text(content)
    with pytest.raises(ValueError, match="key store"):
        KeyStore(path, "db")


def test_writes_replace_the_file_whole(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "keys.json"
    store = KeyStore(path, "db")
    store.record(STADIUM, confirmed=True)
    assert json.loads(path.read_text())["format"] == "nl2sql-keys-v1"
    assert [p.name for p in path.parent.iterdir()] == ["keys.json"]  # no temporary left


def test_a_store_without_a_decisions_list_or_with_an_unsafe_name_is_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "keys.json"
    path.write_text('{"format": "nl2sql-keys-v1", "database": "db"}')
    with pytest.raises(ValueError, match="key store .* no decisions"):
        KeyStore(path, "db")
    entry = {"table": "t\nForeign keys:", "column": "c", "ref_table": "r", "ref_column": "k",
             "confirmed": True}  # fmt: skip
    path.write_text(json.dumps({"format": "nl2sql-keys-v1", "database": "db",
                                "decisions": [entry]}))  # fmt: skip
    with pytest.raises(ValueError, match="key store .* unsafe name"):
        KeyStore(path, "db")


def test_a_failed_write_leaves_the_old_file_and_no_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "keys.json"
    store = KeyStore(path, "db")
    store.record(STADIUM, confirmed=True)
    before = path.read_text()

    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("nl2sql.data.key_store.json.dump", broken)
    with pytest.raises(OSError, match="disk full"):
        store.record(SINGER, confirmed=True)
    assert path.read_text() == before
    assert [p.name for p in tmp_path.iterdir()] == ["keys.json"]


def test_an_oversized_or_deeply_nested_store_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    path.write_text(" " * 1_000_001)
    with pytest.raises(ValueError, match="key store .* larger"):
        KeyStore(path, "db")
    path.write_text("[" * 100_000 + "]" * 100_000)
    with pytest.raises(ValueError, match="key store"):
        KeyStore(path, "db")


def test_a_confirmed_key_that_could_not_have_been_inferred_is_left_out(
    singer_db: Path, tmp_path: Path
) -> None:
    tables = strip_keys(read_schema(singer_db))
    store = KeyStore(tmp_path / "keys.json", "concert_singer")
    store.record(
        Candidate("concert", "stadium_id", "stadium", "name", named=True), True
    )  # not a key
    store.record(Candidate("singer", "name", "stadium", "stadium_id", named=True), True)  # types
    store.record(Candidate("stadium", "stadium_id", "stadium", "stadium_id", named=True), True)
    assert apply_confirmed(tables, store) == tables


def test_keys_touching_tables_whose_names_differ_only_in_case_are_left_out(
    tmp_path: Path,
) -> None:
    from nl2sql.data.schema_text import Column, Table

    tables = (
        Table("Orders", (Column("order_id", "int", True),), ()),
        Table("orders", (Column("order_id", "int", True),), ()),
        Table("item", (Column("item_id", "int", True), Column("order_id", "int", False)), ()),
    )
    store = KeyStore(tmp_path / "keys.json", "db")
    store.record(Candidate("item", "order_id", "orders", "order_id", named=True), True)
    assert apply_confirmed(tables, store) == tables
