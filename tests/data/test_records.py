"""Training-example record (phase 3; PLAN.md §5, §6)."""

from pathlib import Path

import pytest

from nl2sql.contract import parse_action
from nl2sql.data.records import Example, load_jsonl, save_jsonl


def read_example(**kw: object) -> Example:
    base: dict[str, object] = {
        "id": "spider-1",
        "source": "spider",
        "db_id": "concert_singer",
        "db_path": "raw/spider/spider_data/database/concert_singer/concert_singer.sqlite",
        "question": "How many singers?",
        "category": "read",
        "action": "sql",
        "target": "SELECT COUNT(*) FROM singer",
    }
    base.update(kw)
    return Example(**base)  # type: ignore[arg-type]


def test_target_line_follows_the_output_contract() -> None:
    ex = read_example()
    assert ex.target_line() == "SQL: SELECT COUNT(*) FROM singer"
    action = parse_action(ex.target_line())
    assert (action.kind, action.text) == ("sql", ex.target)


@pytest.mark.parametrize(
    ("category", "action"),
    [("clarify", "clarify"), ("refuse", "refuse"), ("write", "sql")],
)
def test_consistent_categories_are_accepted(category: str, action: str) -> None:
    kind = "insert" if category == "write" else None
    read_example(category=category, action=action, write_kind=kind, target="x y")


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"target": "SELECT 1\nFROM t"}, "one line"),
        ({"target": "  "}, "empty"),
        ({"question": ""}, "empty"),
        ({"category": "read", "action": "clarify"}, "action"),
        ({"category": "clarify", "action": "sql"}, "action"),
        ({"category": "write", "action": "sql"}, "write_kind"),
        ({"write_kind": "insert"}, "write_kind"),
        ({"category": "write", "write_kind": "merge"}, "write_kind"),
        ({"category": "other"}, "category"),
        ({"target": "SQL: SELECT 1"}, "prefix"),
        ({"db_path": "/abs/path.sqlite"}, "relative"),
        ({"db_path": "../outside.sqlite"}, "relative"),
    ],
)
def test_inconsistent_records_are_refused(kw: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        read_example(**kw)


def test_jsonl_round_trip(tmp_path: Path) -> None:
    items = [
        read_example(used_tables=("singer",), meta={"gold_rows": 4}),
        read_example(
            id="gretel-9",
            source="gretel",
            category="write",
            write_kind="delete",
            target="DELETE FROM singer WHERE age > 50",
            hints="Older means over 50.",
        ),
    ]
    path = tmp_path / "out" / "x.jsonl"
    save_jsonl(path, items)
    assert load_jsonl(path) == items


def test_loading_refuses_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "x.jsonl"
    save_jsonl(path, [read_example()])
    path.write_text(path.read_text() * 2)
    with pytest.raises(ValueError, match="duplicate id"):
        load_jsonl(path)
