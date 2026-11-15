"""Audit log (phase 2 slice 2.6; PLAN.md §4.5 "Audit log")."""

import json
import stat
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.executor.audit import AuditLog, AuditTampered, summary_of
from nl2sql.executor.sqlite_write import dry_run


def test_entries_are_appended_and_read_back_in_order(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record(
        question="How many customers?",
        candidates=["select count(*) from customers"],
        chosen_sql="select count(*) from customers",
        kind="read",
        tier=0,
        outcome="read",
    )
    log.record(question="Delete order 11", candidates=["delete from orders where id = 11"],
               chosen_sql="delete from orders where id = 11", kind="delete", tier=2,
               outcome="confirmed", diff={"orders": {"D": 1}})  # fmt: skip
    entries = log.entries()
    assert [e["outcome"] for e in entries] == ["read", "confirmed"]
    assert entries[1]["diff"] == {"orders": {"D": 1}}
    assert entries[0]["at"].endswith("+00:00")
    assert stat.S_IMODE((tmp_path / "audit.jsonl").stat().st_mode) == 0o600


def test_an_edited_entry_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.record(question="q1", candidates=[], chosen_sql=None, kind="read", tier=0, outcome="read")
    log.record(
        question="q2", candidates=[], chosen_sql=None, kind="delete", tier=3, outcome="declined"
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["question"] = "something else"
    path.write_text(json.dumps(first) + "\n" + lines[1] + "\n", encoding="utf-8")
    with pytest.raises(AuditTampered, match="line 2"):
        AuditLog(path).entries()


def test_a_removed_entry_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for n in range(3):
        log.record(
            question=f"q{n}", candidates=[], chosen_sql=None, kind="read", tier=0, outcome="read"
        )
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n" + lines[2] + "\n", encoding="utf-8")
    with pytest.raises(AuditTampered, match="line 2"):
        AuditLog(path).entries()


def test_a_reopened_log_continues_the_chain(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    AuditLog(path).record(
        question="a", candidates=[], chosen_sql=None, kind="read", tier=0, outcome="read"
    )
    AuditLog(path).record(
        question="b", candidates=[], chosen_sql=None, kind="read", tier=0, outcome="read"
    )
    assert [e["question"] for e in AuditLog(path).entries()] == ["a", "b"]


def test_unknown_outcomes_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="outcome"):
        AuditLog(tmp_path / "a.jsonl").record(
            question="q",
            candidates=[],
            chosen_sql=None,
            kind="read",
            tier=0,
            outcome="maybe",  # type: ignore[arg-type]
        )


def test_the_diff_summary_holds_counts_never_row_values(tmp_path: Path) -> None:
    db = sample_dbs.build_sqlite("clinic", tmp_path / "clinic.db")
    preview = dry_run(db, "delete from appointments where id = 2")
    summary = summary_of(preview)
    assert summary == {"appointments": {"D": 1}, "prescriptions": {"D": 2}}
    log = AuditLog(tmp_path / "audit.jsonl")
    log.record(question="q", candidates=[], chosen_sql=preview.decision.sql, kind="delete",
               tier=int(preview.tier), outcome="previewed", diff=summary)  # fmt: skip
    text = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "amoxicillin" not in text
    assert "atorvastatin" not in text


def test_schema_changes_are_summarised(tmp_path: Path) -> None:
    db = sample_dbs.build_sqlite("shop", tmp_path / "shop.db")
    assert summary_of(dry_run(db, "drop table audit_log")) == {
        "schema": ["table audit_log dropped"]
    }
