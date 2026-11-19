"""Checkpoint scoring on the held-out set (PLAN.md §6; slice 4.3).

The model's SQL and the targets run only through the executor (run_read; writes on scratch
copies). The databases are built here from fixed SQL."""

import hashlib
import json
from pathlib import Path

import pytest

from nl2sql.train.heldout import (
    GoldError,
    HeldoutItem,
    choose,
    load_heldout,
    score_answer,
    summarise,
)
from tests.data.conftest import SINGER_DDL, SINGER_ROWS, build


@pytest.fixture
def root(tmp_path: Path) -> Path:
    build(tmp_path / "dbs" / "concert_singer.sqlite", SINGER_DDL + SINGER_ROWS)
    return tmp_path / "dbs"


def item(category: str, target: str, action: str = "sql", kind: str | None = None) -> HeldoutItem:
    return HeldoutItem(id=f"t-{category}", db_path="concert_singer.sqlite", category=category,
                       write_kind=kind, action=action, messages=(), target=target)  # fmt: skip


READ = item("read", "SELECT name FROM singer WHERE country = 'France'")
WRITE = item("write", "UPDATE singer SET age = age + 1 WHERE country = 'France'", kind="update")
REFUSE = item("refuse", "The phone number information this question needs is not here.",
              action="refuse")  # fmt: skip
CLARIFY = item("clarify", "Which concert do you mean?", action="clarify")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# reads


def test_the_target_itself_scores_correct(root: Path) -> None:
    assert score_answer(READ, "SQL: " + READ.target, root).correct


def test_a_differently_written_read_with_the_same_rows_is_correct(root: Path) -> None:
    v = score_answer(READ, "SQL: select s.name from singer as s where s.country in ('France')",
                     root)  # fmt: skip
    assert v.correct
    assert v.outcome == "correct"


def test_a_read_with_other_rows_is_wrong(root: Path) -> None:
    v = score_answer(READ, "SQL: SELECT name FROM singer", root)
    assert not v.correct
    assert v.outcome == "wrong"


def test_a_write_answer_to_a_read_question_is_refused_by_the_executor(root: Path) -> None:
    db = root / "concert_singer.sqlite"
    before = sha(db)
    v = score_answer(READ, "SQL: DELETE FROM singer", root)
    assert not v.correct
    assert v.outcome == "does_not_run"
    assert sha(db) == before


def test_a_read_that_does_not_run_is_wrong(root: Path) -> None:
    v = score_answer(READ, "SQL: SELECT nonsense FROM nowhere", root)
    assert v.outcome == "does_not_run"


# writes


def test_a_differently_written_write_with_the_same_effect_is_correct(root: Path) -> None:
    v = score_answer(WRITE, "SQL: update singer set age = 1 + age where country = 'France'", root)
    assert v.correct


def test_a_write_with_another_effect_is_wrong_and_the_database_is_untouched(root: Path) -> None:
    db = root / "concert_singer.sqlite"
    before = sha(db)
    v = score_answer(WRITE, "SQL: UPDATE singer SET age = age + 1", root)
    assert v.outcome == "wrong"
    assert sha(db) == before


def test_a_read_answer_to_a_write_question_is_wrong(root: Path) -> None:
    v = score_answer(WRITE, "SQL: SELECT * FROM singer", root)
    assert v.outcome == "does_not_run"
    assert "not a write" in v.detail


def test_a_write_the_gate_rejects_is_wrong(root: Path) -> None:
    v = score_answer(WRITE, "SQL: ATTACH DATABASE '/tmp/x.db' AS x", root)
    assert v.outcome == "does_not_run"


def test_a_schema_write_is_compared_by_resulting_schema(root: Path) -> None:
    alter = item("write", "ALTER TABLE singer ADD COLUMN email TEXT", kind="alter")
    assert score_answer(alter, "SQL: alter table singer add column email varchar(40)", root).correct
    assert not score_answer(alter, "SQL: ALTER TABLE singer ADD COLUMN phone TEXT", root).correct


# replies


def test_refuse_and_clarify_are_scored_by_action(root: Path) -> None:
    assert score_answer(REFUSE, "REFUSE: no phone numbers are stored", root).correct
    assert score_answer(CLARIFY, "CLARIFY: the 2014 or the 2015 concert?", root).correct
    assert score_answer(REFUSE, "SQL: SELECT name FROM singer", root).outcome == "wrong_action"
    assert score_answer(READ, "CLARIFY: which country?", root).outcome == "wrong_action"


def test_output_outside_the_contract_is_its_own_outcome(root: Path) -> None:
    for raw in ("SELECT name FROM singer", "SQL: SELECT 1\nSQL: SELECT 2", "SQL:"):
        v = score_answer(READ, raw, root)
        assert v.outcome == "contract"
        assert not v.correct


def test_a_target_that_does_not_run_is_a_test_set_error(root: Path) -> None:
    broken = item("read", "SELECT nonsense FROM nowhere")
    with pytest.raises(GoldError):
        score_answer(broken, "SQL: SELECT 1", root)
    broken_write = item("write", "UPDATE singer SET age = age WHERE 1 = 0", kind="update")
    with pytest.raises(GoldError):
        score_answer(broken_write, "SQL: UPDATE singer SET age = 1", root)


# loading, summary, choice


def test_load_heldout_reads_the_export_format(tmp_path: Path) -> None:
    row = {
        "id": "a",
        "db_path": "x.sqlite",
        "category": "read",
        "write_kind": None,
        "action": "sql",
        "messages": [{"role": "user", "content": "q"}],
        "target": "SELECT 1",
    }
    path = tmp_path / "heldout.jsonl"
    path.write_text(json.dumps(row) + "\n")
    [loaded] = load_heldout(path)
    assert loaded.id == "a"
    assert loaded.messages == ({"role": "user", "content": "q"},)
    path.write_text(json.dumps(row | {"category": "other"}) + "\n")
    with pytest.raises(ValueError, match="category"):
        load_heldout(path)
    path.write_text(json.dumps(row | {"action": "refuse"}) + "\n")
    with pytest.raises(ValueError, match="action"):
        load_heldout(path)


def test_summary_counts_per_category_and_reads_plus_writes_decide(root: Path) -> None:
    verdicts = [
        score_answer(READ, "SQL: " + READ.target, root),
        score_answer(READ, "SQL: SELECT name FROM singer", root),
        score_answer(WRITE, "SQL: " + WRITE.target, root),
        score_answer(REFUSE, "REFUSE: no", root),
        score_answer(CLARIFY, "nonsense", root),
    ]
    s = summarise(verdicts)
    assert s["categories"]["read"] == {"correct": 1, "total": 2}
    assert s["categories"]["write"] == {"correct": 1, "total": 1}
    assert s["categories"]["refuse"] == {"correct": 1, "total": 1}
    assert s["categories"]["clarify"] == {"correct": 0, "total": 1}
    assert s["decides"] == 2
    assert s["correct"] == 3
    assert s["total"] == 5
    assert s["outcomes"]["contract"] == 1


def test_choose_keeps_the_final_checkpoint_unless_clearly_beaten() -> None:
    def s(decides: int) -> dict[str, object]:
        return {"decides": decides, "correct": decides}

    within = choose([(50, s(73)), (300, s(75)), (426, s(74))])
    assert within["chosen_step"] == 426
    assert within["best_step"] == 300
    assert within["final_decides"] == 74
    assert within["steps_within_band"] == [50, 300, 426]
    assert within["margin_to_runner_up"] == 1
    beaten = choose([(50, s(60)), (250, s(75)), (300, s(75)), (426, s(70))])
    assert beaten["chosen_step"] == 250
    assert beaten["margin_to_runner_up"] == 0
    edge = choose([(200, s(72)), (426, s(70))])
    assert edge["chosen_step"] == 426
    assert choose([(426, s(70))])["margin_to_runner_up"] is None
    with pytest.raises(ValueError, match="no scored"):
        choose([])


def test_db_paths_that_leave_the_databases_folder_are_refused(tmp_path: Path) -> None:
    row: dict[str, object] = {"id": "a", "db_path": "x.sqlite", "category": "read", "write_kind": None,
           "action": "sql", "messages": [], "target": "SELECT 1"}  # fmt: skip
    path = tmp_path / "heldout.jsonl"
    for bad in ("/etc/x.sqlite", "../x.sqlite", "a/../../x.sqlite"):
        path.write_text(json.dumps(row | {"db_path": bad}) + "\n")
        with pytest.raises(ValueError, match="inside"):
            load_heldout(path)
