"""BIRD Mini-Dev as a second public comparison (slice 9.6): the questions in the deployed
prompt with BIRD's evidence in the prompt's Hints slot, gold queries that do not run (or whose
result is cut off) set aside, and BIRD's own rule: the same set of rows, order ignored. The
project's own rule is recorded beside it; each model query runs once, against the gold result
computed before generation."""

import json
from pathlib import Path

import pytest

from nl2sql.executor.sqlite_read import ReadResult, run_read
from nl2sql.train.bird_eval import (
    bird_same,
    gold_sets,
    lenient_outcome,
    load_bird_minidev,
    score_output,
    summarise_bird,
    wal_databases,
)
from nl2sql.train.heldout import HeldoutItem
from nl2sql.train.prompt import SYSTEM_PROMPT
from tests.data.conftest import SINGER_DDL, SINGER_ROWS, build

DBS = "bird/dev_databases"
DB = f"{DBS}/concert_singer/concert_singer.sqlite"
FRENCH = "SELECT name FROM singer WHERE country = 'France'"


def _write(root: Path, rows: list[dict[str, object]]) -> Path:
    path = root / "bird" / "mini_dev_sqlite.jsonl"
    path.write_text("".join(json.dumps(r) + "\n\n" for r in rows))  # blank lines are skipped
    return path


def _row(
    qid: object, sql: str, evidence: object = "", db_id: str = "concert_singer"
) -> dict[str, object]:
    return {"question_id": qid, "db_id": db_id, "question": "Names of French singers?",
            "evidence": evidence, "SQL": sql, "difficulty": "simple"}  # fmt: skip


@pytest.fixture
def bird(tmp_path: Path) -> Path:
    many = ["create table big (n integer)",
            "insert into big with recursive c(n) as (select 1 union all select n + 1 from c "
            "where n < 1200) select n from c"]  # fmt: skip
    build(tmp_path / DB, SINGER_DDL + SINGER_ROWS + many)
    return tmp_path


def _gold(bird: Path, sql: str = FRENCH) -> tuple[HeldoutItem, ReadResult]:
    items = load_bird_minidev(_write(bird, [_row(1, sql)]), bird, DBS)
    runnable, golds, _ = gold_sets(items, bird)
    return runnable[0], golds[runnable[0].id]


def test_questions_become_read_items_with_the_evidence_as_hints(bird: Path) -> None:
    path = _write(bird, [_row(7, FRENCH, "French refers to country = 'France'"),
                         _row(8, FRENCH), _row(9, FRENCH, "   "), _row(10, FRENCH, None)])  # fmt: skip
    items = load_bird_minidev(path, bird, DBS)
    assert [i.id for i in items] == [f"bird-minidev-{n}" for n in (7, 8, 9, 10)]
    first = items[0]
    assert (first.category, first.action, first.target, first.db_path) == (
        "read", "sql", FRENCH, DB)  # fmt: skip
    assert first.messages[0] == {"role": "system", "content": SYSTEM_PROMPT}
    user = first.messages[1]["content"]
    assert "\nsinger (singer_id integer primary key" in user
    assert user.endswith(
        "Hints: French refers to country = 'France'\n\nQuestion: Names of French singers?"
    )
    for item in items[1:]:  # empty, blank or missing evidence: no hints line
        assert "Hints:" not in item.messages[1]["content"]


def test_db_ids_that_leave_the_database_folder_are_refused(bird: Path) -> None:
    with pytest.raises(ValueError, match="db_id"):
        load_bird_minidev(_write(bird, [_row(1, "SELECT 1", db_id="../x")]), bird, DBS)


@pytest.mark.parametrize("bad", [[1, 1], [None], ["3"], [True]])
def test_missing_repeated_or_non_integer_question_ids_are_refused(
    bird: Path, bad: list[object]
) -> None:
    with pytest.raises(ValueError, match="question_id"):
        load_bird_minidev(_write(bird, [_row(q, FRENCH) for q in bad]), bird, DBS)


def test_gold_that_does_not_run_or_is_cut_off_is_set_aside(bird: Path) -> None:
    path = _write(bird, [_row(1, FRENCH), _row(2, "SELECT nonsense FROM nowhere"),
                         _row(3, "SELECT n FROM big")])  # fmt: skip
    runnable, golds, broken = gold_sets(load_bird_minidev(path, bird, DBS), bird)
    assert [i.id for i in runnable] == ["bird-minidev-1"]
    assert set(golds["bird-minidev-1"].rows) == {("Justin Brown",), ("Rose White",)}
    assert set(broken) == {"bird-minidev-2", "bird-minidev-3"}
    assert "cut off" in broken["bird-minidev-3"]


def test_bird_rule_ignores_row_order_and_duplicates_but_keeps_columns(bird: Path) -> None:
    db = bird / DB
    gold = run_read(db, FRENCH)
    assert bird_same(run_read(db, FRENCH + " ORDER BY name DESC"), gold)
    assert bird_same(
        run_read(db, "SELECT singer.name FROM singer, stadium WHERE country = 'France'"), gold
    )
    assert not bird_same(run_read(db, "SELECT name FROM singer"), gold)
    assert not bird_same(run_read(db, "SELECT name, age FROM singer WHERE country = 'France'"),
                         gold)  # fmt: skip
    big = run_read(db, "SELECT n FROM big")
    assert not bird_same(big, big)  # a result cut off is never equal


@pytest.mark.parametrize(("raw", "bird_outcome", "project_outcome"), [
    ("SQL: SELECT name FROM singer WHERE country = 'France' ORDER BY age", "correct", "correct"),
    ("SQL: SELECT singer.name FROM singer, stadium WHERE country = 'France'", "correct",
     "wrong"),  # duplicates: equal as a set, not as rows
    ("SQL: SELECT name FROM singer", "wrong", "wrong"),
    ("SQL: SELECT nothing FROM nowhere", "does_not_run", "does_not_run"),
    ("SQL: DELETE FROM singer", "does_not_run", "does_not_run"),
    ("CLARIFY: which singers?", "wrong_action", "wrong_action"),
    ("SELECT name FROM singer", "contract", "contract"),
])  # fmt: skip
def test_each_answer_is_judged_by_both_rules_through_the_executor(
    bird: Path, raw: str, bird_outcome: str, project_outcome: str
) -> None:
    item, gold = _gold(bird)
    assert score_output(item, raw, bird, gold) == (bird_outcome, project_outcome)
    assert len(run_read(bird / DB, "SELECT * FROM singer").rows) == 4  # nothing was deleted


def test_project_rule_keeps_order_when_the_gold_query_orders(bird: Path) -> None:
    item, gold = _gold(bird, FRENCH + " ORDER BY name")
    raw = "SQL: " + FRENCH + " ORDER BY name DESC"
    assert score_output(item, raw, bird, gold) == ("correct", "wrong")


@pytest.mark.parametrize(("raw", "expected"), [
    ("SELECT name FROM singer WHERE country = 'France'", "correct"),
    ("```sql\nSELECT name FROM singer\n```", "wrong"),
    ("I cannot tell.", None),
    ("SQL: SELECT name FROM singer WHERE country = 'France'", None),  # not a contract miss
])  # fmt: skip
def test_lenient_reading_rescues_bare_queries_only_and_still_uses_the_executor(
    bird: Path, raw: str, expected: str | None
) -> None:
    item, gold = _gold(bird)
    assert lenient_outcome(item, raw, bird, gold) == expected


def test_summary_counts_both_rules_by_difficulty_with_every_outcome_listed() -> None:
    rows: list[dict[str, str]] = [
        {"bird_outcome": "correct", "project_outcome": "correct", "difficulty": "simple"},
        {"bird_outcome": "correct", "project_outcome": "wrong", "difficulty": "challenging"},
        {"bird_outcome": "contract", "project_outcome": "contract", "difficulty": "challenging",
         "lenient_outcome": "correct"},
        {"bird_outcome": "contract", "project_outcome": "contract", "difficulty": "challenging",
         "lenient_outcome": "wrong"},
    ]  # fmt: skip
    s = summarise_bird(rows)
    assert (s["bird"]["correct"], s["bird"]["total"]) == (2, 4)
    assert s["bird"]["execution_accuracy"] == 50.0
    assert s["bird"]["outcomes"] == {"correct": 2, "wrong": 0, "does_not_run": 0,
                                     "wrong_action": 0, "contract": 2}  # fmt: skip
    assert s["bird"]["by_difficulty"] == {"challenging": {"correct": 1, "total": 3},
                                          "simple": {"correct": 1, "total": 1}}  # fmt: skip
    assert s["bird"]["lenient_correct"] == 3
    assert s["project_rule"]["correct"] == 1
    assert s["project_rule"]["outcomes"]["wrong"] == 1
    with pytest.raises(ValueError, match="no answers"):
        summarise_bird([])


def test_databases_in_wal_mode_are_found_from_the_header_alone(bird: Path) -> None:
    db = bird / DB
    assert wal_databases([db]) == []
    data = bytearray(db.read_bytes())
    data[18:20] = b"\x02\x02"  # what PRAGMA journal_mode=WAL writes
    wal = bird / "wal.sqlite"
    wal.write_bytes(bytes(data))
    assert wal_databases([db, wal]) == [wal]
