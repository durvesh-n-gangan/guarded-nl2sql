"""Training prompt (PLAN.md §6; phase 4 slice 4.1): one formatter for training and inference."""

import json
import random
from functools import partial
from pathlib import Path

import pytest

from nl2sql.data.records import Example
from nl2sql.train.export import export
from nl2sql.train.prompt import PROMPT_VERSION, answer_only_labels, build_prompt, to_messages

from ..data.conftest import SINGER_DDL, SINGER_ROWS, build


def ex(i: str, db: str, cat: str = "read", target: str = "SELECT count(*) FROM singer") -> Example:
    action = {"read": "sql", "write": "sql"}.get(cat, cat)
    return Example(
        id=i, source="spider", db_id=db, db_path=f"{db}.sqlite", question=f"question {i}?",
        category=cat, action=action, target=target,  # type: ignore[arg-type]
        write_kind="delete" if cat == "write" else None,
    )  # fmt: skip


seeded = partial(random.Random, 1)  # noqa: S311 - reproducible, not security


@pytest.fixture
def root(tmp_path: Path) -> Path:
    build(tmp_path / "singer.sqlite", SINGER_DDL + SINGER_ROWS)
    return tmp_path


def test_the_prompt_allows_reads_and_writes_and_carries_the_compact_schema(root: Path) -> None:
    system, user = build_prompt(root / "singer.sqlite", "How many singers?")
    assert "SELECT" in system
    assert "INSERT" in system
    assert "CLARIFY:" in system
    assert "REFUSE:" in system
    assert "singer (" in user
    assert "Question: How many singers?" in user
    assert "[values:" in user
    assert "Foreign keys:" in user


def test_optional_parts_can_be_left_out(root: Path) -> None:
    _, user = build_prompt(root / "singer.sqlite", "q?", values=False, foreign_keys=False)
    assert "[values:" not in user
    assert "Foreign keys:" not in user
    assert "singer (" in user


def test_messages_end_with_the_contract_line_and_drops_are_reproducible(root: Path) -> None:
    e = ex("a", "singer")
    one = to_messages(e, root, seeded(), drop_share=0.5)
    again = to_messages(e, root, seeded(), drop_share=0.5)
    assert one == again
    roles = [m["role"] for m in one.messages]
    assert roles == ["system", "user", "assistant"]
    assert one.messages[-1]["content"] == "SQL: SELECT count(*) FROM singer"
    kept = to_messages(e, root, seeded(), drop_share=0.0)
    assert kept.dropped == ()
    gone = to_messages(e, root, seeded(), drop_share=1.0)
    assert set(gone.dropped) == {"values", "foreign_keys"}


def test_only_the_answer_tokens_carry_loss() -> None:
    prompt = [5, 6, 7, 8]
    full = [5, 6, 7, 8, 40, 41, 2]
    assert answer_only_labels(prompt, full) == [-100, -100, -100, -100, 40, 41, 2]
    with pytest.raises(ValueError, match="prefix"):
        answer_only_labels([5, 9], full)
    with pytest.raises(ValueError, match="no answer"):
        answer_only_labels(full, full)


def test_export_writes_chat_files_a_held_out_set_and_a_manifest(root: Path, tmp_path: Path) -> None:
    final = tmp_path / "final"
    final.mkdir()
    train = [ex(f"t{i}", "singer") for i in range(20)]
    val = [ex(f"v{i}", "singer", "write", "DELETE FROM singer WHERE age > 50") for i in range(6)]
    val += [ex(f"c{i}", "singer", "clarify", "Which singer?") for i in range(4)]
    (final / "train.jsonl").write_text("\n".join(e.to_json() for e in train) + "\n")
    (final / "val.jsonl").write_text("\n".join(e.to_json() for e in val) + "\n")
    out = tmp_path / "kaggle"
    manifest = export(final, root, out, seed=7, drop_share=0.2, heldout_size=5)
    rows = [json.loads(line) for line in (out / "train.jsonl").read_text().splitlines()]
    assert len(rows) == 20
    assert set(rows[0]) == {"messages"}
    assert len((out / "valid.jsonl").read_text().splitlines()) == 10
    held = [json.loads(line) for line in (out / "heldout.jsonl").read_text().splitlines()]
    assert len(held) == 5
    assert {"id", "db_path", "category", "messages", "target"} <= set(held[0])
    assert (out / "dbs" / "singer.sqlite").exists()
    index = [json.loads(line) for line in (out / "index.jsonl").read_text().splitlines()]
    assert len(index) == 30
    assert manifest["prompt_version"] == PROMPT_VERSION
    assert manifest["counts"] == {"train": 20, "valid": 10, "heldout": 5}
    assert set(manifest["outputs"]) >= {"train.jsonl", "valid.jsonl", "heldout.jsonl"}
    assert json.loads((out / "manifest.json").read_text()) == manifest
    again = tmp_path / "kaggle2"
    assert (
        export(final, root, again, seed=7, drop_share=0.2, heldout_size=5)["outputs"]
        == (manifest["outputs"])
    )  # deterministic


def test_a_drop_is_recorded_only_when_the_part_was_there(tmp_path: Path) -> None:
    build(tmp_path / "plain.sqlite", ["create table t (a integer primary key, b text)"])
    e = ex("p", "plain")
    gone = to_messages(e, tmp_path, seeded(), drop_share=1.0)
    assert gone.dropped == ()  # no values, no foreign keys, no hints to leave out


def test_hints_are_shown_and_can_be_left_out(root: Path) -> None:
    e = Example(
        id="h", source="bird", db_id="singer", db_path="singer.sqlite", question="q?",
        category="read", action="sql", target="SELECT 1", hints="age is in years",
    )  # fmt: skip
    shown = to_messages(e, root, seeded(), drop_share=0.0)
    assert "Hints: age is in years" in shown.messages[1]["content"]
    gone = to_messages(e, root, seeded(), drop_share=1.0)
    assert "Hints:" not in gone.messages[1]["content"]
    assert "hints" in gone.dropped


def test_export_shuffles_stratifies_and_records_provenance(root: Path, tmp_path: Path) -> None:
    final = tmp_path / "final"
    final.mkdir()
    train = [ex(f"t{i:02d}", "singer") for i in range(30)]
    val = [ex(f"r{i}", "singer") for i in range(20)]
    val += [ex(f"w{i}", "singer", "write", "DELETE FROM singer WHERE age > 50") for i in range(20)]
    val += [ex(f"c{i}", "singer", "clarify", "Which singer?") for i in range(10)]
    (final / "train.jsonl").write_text("\n".join(e.to_json() for e in train) + "\n")
    (final / "val.jsonl").write_text("\n".join(e.to_json() for e in val) + "\n")
    out = tmp_path / "k"
    m = export(final, root, out, seed=3, drop_share=0.5, heldout_size=10)
    order = [json.loads(line)["id"] for line in (out / "index.jsonl").read_text().splitlines()]
    assert order[:30] != [e.id for e in train]  # shuffled, not grouped
    assert sorted(order[:30]) == sorted(e.id for e in train)
    # quotas 4/4/1/1; there is no refusal, so its slot is filled from what is left (a write)
    assert m["heldout_rule"]["by_category"] == {"read": 4, "write": 5, "clarify": 1}
    assert m["counts"]["heldout"] == 10
    assert len(m["system_prompt_sha256"]) == 64
    assert m["schema_format"].startswith("compact")
    assert m["databases"]["count"] == 1
    assert set(m["heldout_dbs"]) == {"singer.sqlite"}
    assert sum(m["dropped"].values()) > 0


def test_the_held_out_draw_caps_each_database_and_category(root: Path, tmp_path: Path) -> None:
    from nl2sql.train import export as export_module

    final = tmp_path / "final"
    final.mkdir()
    val = [ex(f"r{i:02d}", "singer") for i in range(40)]
    (final / "train.jsonl").write_text(ex("t", "singer").to_json() + "\n")
    (final / "val.jsonl").write_text("\n".join(e.to_json() for e in val) + "\n")
    m = export(final, root, tmp_path / "k", seed=1, drop_share=0.0, heldout_size=30)
    assert m["counts"]["heldout"] == export_module.MAX_PER_DB  # one database, one category
