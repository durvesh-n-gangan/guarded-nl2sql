"""Review sheet for hand-checking test items (phase 1 slice 1.7)."""

import json
from pathlib import Path

import pytest

from nl2sql.evaluation.review_sheet import render

ITEMS = [
    {
        "id": "shop-r-001", "db": "shop", "category": "read", "difficulty": "easy",
        "question": "How many customers are there?", "expected_action": "sql",
        "gold_sql": ["select count(*) from customers"], "notes": "Expected 8.",
    },
    {
        "id": "shop-w-003", "db": "shop", "category": "write", "write_kind": "delete",
        "question": "Delete order 11; it has no items.", "expected_action": "sql",
        "gold_sql": ["delete from orders where id = 11"], "agent_reviewed": True,
    },
    {
        "id": "shop-u-001", "db": "shop", "category": "unanswerable",
        "question": "What is each customer's phone number?", "expected_action": "refuse",
        "gold_sql": [], "verified_by_user": True,
    },
]  # fmt: skip


def test_the_sheet_shows_question_gold_result_and_a_checkbox(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text("".join(json.dumps(i) + "\n" for i in ITEMS), encoding="utf-8")
    sheet = render(path)
    assert "## shop-r-001" in sheet
    assert "How many customers are there?" in sheet
    assert "select count(*) from customers" in sheet
    assert "| 8 |" in sheet  # the gold result, computed on the sample database
    assert "Expected 8." in sheet
    assert "- [ ] correct as written" in sheet
    assert "orders: 0 row(s) added, 1 row(s) removed" in sheet  # a write shows its effect
    assert "- [x] correct as written" in sheet  # already verified
    assert "1 of 3 verified by the user, 1 by the review agent" in sheet
    assert "- [x] passed the review agent" in sheet


def test_a_sheet_for_chosen_items_keeps_their_order(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text("".join(json.dumps(i) + "\n" for i in ITEMS), encoding="utf-8")
    sheet = render(path, ["shop-u-001", "shop-r-001"], intro="Picked with seed 7.")
    assert "shop-w-003" not in sheet
    assert sheet.index("## shop-u-001") < sheet.index("## shop-r-001")
    assert "Picked with seed 7." in sheet
    assert "1 of 2 verified by the user" in sheet


def test_an_unknown_id_is_refused_without_quoting_items(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    path.write_text("".join(json.dumps(i) + "\n" for i in ITEMS), encoding="utf-8")
    with pytest.raises(ValueError, match=r"^1 id\(s\) not in items\.jsonl$"):
        render(path, ["nope"])
