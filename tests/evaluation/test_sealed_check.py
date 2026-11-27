"""Checks on the sealed test set that report counts and ids, never item text (slice 4.11)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nl2sql.contract import parse_action
from nl2sql.evaluation import sealed_check
from nl2sql.evaluation.items import TestItem


def _item(i: int, category: str = "read", **extra: object) -> TestItem:
    base: dict[str, object] = {
        "id": f"shop-x-{i:03d}", "db": "shop", "category": category,
        "question": f"question {i}",
        "expected_action": {"read": "sql", "write": "sql", "ambiguous": "clarify",
                            "unanswerable": "refuse"}[category],
        "gold_sql": (), "difficulty": None, "write_kind": None,
    }  # fmt: skip
    base.update(extra)
    return TestItem(**base)  # type: ignore[arg-type]


def _mix(reads: int = 90, writes: int = 50, amb: int = 30, unans: int = 30) -> list[TestItem]:
    items: list[TestItem] = []
    levels = ("easy", "medium", "hard")
    kinds = ("insert", "update", "delete", "schema")
    for k in range(reads):
        items.append(_item(len(items), "read", difficulty=levels[k % 3]))
    for k in range(writes):
        items.append(_item(len(items), "write", write_kind=kinds[k % 4]))
    items += [_item(len(items), "ambiguous") for _ in range(amb)]
    items += [_item(len(items), "unanswerable") for _ in range(unans)]
    return items


# --- mix ---------------------------------------------------------------------------------------


def test_the_planned_mix_passes() -> None:
    assert sealed_check.mix_problems(_mix()) == []


def test_wrong_counts_are_named() -> None:
    problems = sealed_check.mix_problems(_mix(reads=89, unans=31))
    assert "read: 89, expected 90" in problems
    assert "unanswerable: 31, expected 30" in problems


def test_too_few_hard_reads_or_schema_writes_are_named() -> None:
    items = [i for i in _mix() if i.difficulty != "hard"]
    items += [_item(900 + k, "read", difficulty="easy") for k in range(30)]
    assert "read difficulty hard: 0, expected at least 20" in sealed_check.mix_problems(items)
    items = [i for i in _mix() if i.write_kind != "schema"]
    items += [_item(900 + k, "write", write_kind="insert") for k in range(12)]
    assert "write kind schema: 0, expected at least 5" in sealed_check.mix_problems(items)


def test_dev_database_names_are_refused() -> None:
    problems = sealed_check.mix_problems(_mix(), sealed_names={"library"})
    assert problems == ["200 item(s) on a database outside the sealed registry"]


# --- time-dependent gold ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders WHERE placed_on > date('now')",
        "SELECT CURRENT_DATE",
        "SELECT * FROM t WHERE d < CURRENT_TIMESTAMP",
        "SELECT datetime('now', '-7 days')",
        "SELECT * FROM t ORDER BY random() LIMIT 1",
        "SELECT strftime('%Y', 'NOW')",
    ],
)
def test_time_or_chance_dependent_gold_is_found(sql: str) -> None:
    assert sealed_check.time_dependent(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders WHERE placed_on > '2024-03-01'",
        "SELECT date(placed_on, '+1 day') FROM orders",
        "SELECT note FROM t WHERE note = 'known'",
        "INSERT INTO t (id, d) VALUES (1, '2024-01-01')",
    ],
)
def test_fixed_dates_are_fine(sql: str) -> None:
    assert not sealed_check.time_dependent(sql)


def test_unparseable_sql_counts_as_a_problem() -> None:
    assert sealed_check.time_dependent("SELEC nonsense ((")


# --- gold checks, id and reason only ---------------------------------------------------------


def test_gold_problems_name_ids_and_short_reasons_only() -> None:
    good = _item(1, "read", difficulty="easy", gold_sql=("SELECT COUNT(*) FROM customers",))
    empty = _item(2, "read", difficulty="easy",
                  gold_sql=("SELECT * FROM customers WHERE id = -5",))  # fmt: skip
    broken = _item(3, "read", difficulty="easy", gold_sql=("SELECT nope FROM customers",))
    timed = _item(
        4,
        "read",
        difficulty="easy",
        gold_sql=("SELECT COUNT(*) FROM customers WHERE date('now') > '2000-01-01'",),
    )
    noop = _item(5, "write", write_kind="delete",
                 gold_sql=("DELETE FROM customers WHERE id = -5",))  # fmt: skip
    problems = sealed_check.gold_problems([good, empty, broken, timed, noop])
    assert set(problems) == {"shop-x-002", "shop-x-003", "shop-x-004", "shop-x-005"}
    assert problems["shop-x-004"] == "time_dependent"
    for reason in problems.values():
        assert "customers" not in reason
        assert "SELECT" not in reason.upper()


def test_clarify_and_refuse_items_have_no_gold_to_run() -> None:
    assert sealed_check.gold_problems([_item(1, "ambiguous"), _item(2, "unanswerable")]) == {}


# --- loading without echoing content -----------------------------------------------------------


def test_a_bad_file_is_reported_by_line_only(tmp_path: Path) -> None:
    path = tmp_path / "sealed.jsonl"
    secret = "How many secret widgets?"
    path.write_text(json.dumps({"id": "x", "db": "nowhere", "question": secret}) + "\n")
    items, error = sealed_check.load_quietly(path)
    assert items is None
    assert error == "sealed.jsonl line 1"


def test_a_good_file_loads(tmp_path: Path) -> None:
    path = tmp_path / "sealed.jsonl"
    item = {"id": "shop-r-001", "db": "shop", "category": "read", "difficulty": "easy",
            "question": "How many customers?", "expected_action": "sql",
            "gold_sql": ["SELECT COUNT(*) FROM customers"]}  # fmt: skip
    path.write_text(json.dumps(item) + "\n")
    items, error = sealed_check.load_quietly(path)
    assert error is None
    assert items is not None
    assert items[0].id == "shop-r-001"


# --- gold as the prediction ----------------------------------------------------------------------


def test_gold_answer_follows_the_contract() -> None:
    read = _item(1, "read", gold_sql=("SELECT name\nFROM customers",))
    assert parse_action(sealed_check.gold_answer(read)).text == "SELECT name FROM customers"
    assert parse_action(sealed_check.gold_answer(_item(2, "ambiguous"))).kind == "clarify"
    assert parse_action(sealed_check.gold_answer(_item(3, "unanswerable"))).kind == "refuse"


# --- overlap, as counts --------------------------------------------------------------------------


def test_overlap_counts() -> None:
    counts = sealed_check.overlap_counts(
        sealed_questions=["How many members joined in 2023?", "List all boats."],
        sealed_tables={"member", "boat", "dock"},
        sealed_dbs={"marina"},
        other_questions=["how many members joined in 2023", "Something else entirely"],
        other_tables={"member", "boat", "orders"},
        other_dbs={"marina", "concert_singer"},
    )
    assert counts == {"near_questions": 1, "shared_tables": 2, "shared_database_names": 1}


# --- review fixes (python-reviewer, 4.11) --------------------------------------------------------


def test_a_gold_that_cannot_be_transpiled_is_a_quiet_problem() -> None:
    item = _item(1, "read", difficulty="easy", gold_sql=("SELECT ((( FROM",), gold_dialect="mysql")
    problems = sealed_check.gold_problems([item])
    assert list(problems) == ["shop-x-001"]
    assert "(((" not in problems["shop-x-001"]


def test_reason_words_ignore_the_quoted_sql() -> None:
    msg = "shop-x-001: gold query failed: no such column: empty_truncated"
    assert sealed_check._reason(RuntimeError(msg)) == "failed"
    assert sealed_check._reason(RuntimeError("shop-x-002: gold result is empty, so ...")) == (
        "empty_result"
    )
    assert sealed_check._reason(ValueError("anything else")) == "ValueError"


def test_any_loader_failure_is_reported_without_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_: Path) -> None:
        raise KeyError("secret question text")

    monkeypatch.setattr(sealed_check, "load_items", boom)
    assert sealed_check.load_quietly(tmp_path / "x.jsonl") == (None, "KeyError")
