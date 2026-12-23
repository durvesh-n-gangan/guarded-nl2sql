"""Audit log (phase 2 slice 2.6; PLAN.md §4.5 "Audit log")."""

import errno
import json
import os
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


def _three(path: Path) -> None:
    log = AuditLog(path)
    for n in range(3):
        log.record(
            question=f"q{n}", candidates=[], chosen_sql=None, kind="read", tier=0, outcome="read"
        )


def test_removing_the_last_entries_is_detected(tmp_path: Path) -> None:
    # Phase 2 review: the chain alone cannot see a cut tail; a head file anchors it.
    path = tmp_path / "audit.jsonl"
    _three(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n" + lines[1] + "\n", encoding="utf-8")
    with pytest.raises(AuditTampered, match="entries"):
        AuditLog(path).entries()


def test_a_torn_last_line_is_reported_as_damage_not_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _three(path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"at": "2026')
    with pytest.raises(AuditTampered, match="line 4"):
        AuditLog(path).entries()


def test_the_head_file_is_private(tmp_path: Path) -> None:
    import stat

    path = tmp_path / "audit.jsonl"
    _three(path)
    head = path.with_name(path.name + ".head")
    assert stat.S_IMODE(head.stat().st_mode) == 0o600


def test_a_missing_or_damaged_head_file_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _three(path)
    head = path.with_name(path.name + ".head")
    head.write_text("not json", encoding="utf-8")
    with pytest.raises(AuditTampered, match="head file is damaged"):
        AuditLog(path).entries()
    head.unlink()
    with pytest.raises(AuditTampered, match="no head file"):
        AuditLog(path).entries()


def test_an_append_cut_short_before_the_head_update_is_accepted(tmp_path: Path) -> None:
    # A crash between the append and the head rewrite leaves exactly one extra entry.
    path = tmp_path / "audit.jsonl"
    _three(path)
    head = path.with_name(path.name + ".head")
    saved = head.read_bytes()
    AuditLog(path).record(
        question="q3", candidates=[], chosen_sql=None, kind="read", tier=0, outcome="read"
    )
    head.write_bytes(saved)
    assert len(AuditLog(path).entries()) == 4


def test_a_deleted_log_with_its_head_left_is_detected(tmp_path: Path) -> None:
    # 2.8c review: entries() returned [] for a deleted log.
    path = tmp_path / "audit.jsonl"
    _three(path)
    path.unlink()
    with pytest.raises(AuditTampered, match="head file records 3"):
        AuditLog(path).entries()


def _ask(log: AuditLog, question: str) -> None:
    log.record(question=question, candidates=[], chosen_sql=None, kind="read", tier=0,
               outcome="read")  # fmt: skip


def _disk_full(*_: object, **__: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("before", [0, 3])
def test_failed_head_writes_are_not_reported_as_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: int
) -> None:
    # Two appends whose head write failed left two entries the head did not know, so every
    # later read and append raised AuditTampered; on a new log one failure was enough.
    log = AuditLog(tmp_path / "audit.jsonl")
    for n in range(before):
        _ask(log, f"q{n}")
    with monkeypatch.context() as broken:
        broken.setattr("nl2sql.executor.audit.os.replace", _disk_full)
        for n in range(3):
            with pytest.raises(OSError, match="No space"):
                _ask(log, f"lost{n}")
    _ask(log, "after")
    entries = log.entries()
    assert len(entries) <= before + 2  # never more than one entry ahead of the head
    assert entries[-1]["question"] == "after"
    assert [e["question"] for e in entries[:before]] == [f"q{n}" for n in range(before)]


def test_a_head_failure_after_the_append_keeps_the_entry_and_the_next_append_repairs_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    _three(path)
    with monkeypatch.context() as broken:
        broken.setattr("nl2sql.executor.audit.os.replace", _disk_full)
        with pytest.raises(OSError, match="No space"):
            _ask(log, "q3")
    assert [e["question"] for e in log.entries()] == ["q0", "q1", "q2", "q3"]
    _ask(log, "q4")
    assert json.loads(log.head_path.read_text(encoding="utf-8"))["count"] == 5
    assert len(log.entries()) == 5


@pytest.mark.parametrize("error", [OSError("No space"), KeyboardInterrupt("No space")])
@pytest.mark.parametrize("before", [0, 3])
def test_an_append_that_fails_part_way_leaves_no_torn_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: int, error: BaseException
) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    for n in range(before):
        _ask(log, f"q{n}")
    real = os.write
    calls = 0

    def half(fd: int, data: bytes) -> int:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise error
        return real(fd, bytes(data)[: len(data) // 2])

    with monkeypatch.context() as broken:
        broken.setattr("nl2sql.executor.audit.os.write", half)
        with pytest.raises(type(error), match="No space"):
            _ask(log, "lost")
    assert calls > 1
    assert len(log.entries()) == before
    _ask(log, "after")
    assert log.entries()[-1]["question"] == "after"


def test_an_append_never_repairs_a_tampered_log(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _three(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n" + lines[1] + "\n", encoding="utf-8")
    log = AuditLog(path)
    head = log.head_path.read_bytes()
    with pytest.raises(AuditTampered):
        _ask(log, "after")
    assert log.head_path.read_bytes() == head
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2
