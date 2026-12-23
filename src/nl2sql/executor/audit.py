"""Audit log (PLAN.md §4.5 "Audit log").

One JSON object per line: the question, the candidate statements, the chosen SQL, its kind
and tier, the outcome, a diff summary and a UTC timestamp. The diff summary holds only counts
per table and operation plus the schema changes, never row values. The question and the SQL
are stored as written, so literal values a user typed (a name, a date) do appear in the log.

Each entry carries the SHA-256 of the previous entry, and a separate head file
(``<log>.head``, 0600) holds the entry count and the hash of the last entry. Reading the log
verifies both, so an edited, removed or cut-off entry and a torn last line are reported as
``AuditTampered``. This is tamper-evident against edits to part of the log; someone who can
rewrite both files consistently is out of scope (the log is local and private, not a
remote attestation). The files are created 0600 and every append is flushed to disk.

A failed write (a full disk) is not tampering: an append that fails part way is taken back,
and the head is brought level with the verified log before the next append, so the log is
never more than one entry ahead of its head.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from nl2sql.executor.sqlite_write import DryRunResult

Outcome = Literal["read", "previewed", "confirmed", "declined", "refused", "undone", "failed"]
OUTCOMES = frozenset({"read", "previewed", "confirmed", "declined", "refused", "undone", "failed"})
_GENESIS = "0" * 64


class AuditTampered(RuntimeError):
    """The audit log's hash chain is broken."""


def summary_of(preview: DryRunResult) -> dict[str, Any]:
    """Counts of inserted, updated and deleted rows per table, and the schema changes."""
    counts: dict[str, Counter[str]] = {}
    for change in preview.changes:
        counts.setdefault(change.table, Counter())[change.op] += 1
    summary: dict[str, Any] = {table: dict(ops) for table, ops in sorted(counts.items())}
    if preview.schema_changes:
        summary["schema"] = list(preview.schema_changes)
    return summary


def _append(fd: int, data: bytes) -> None:
    """Append ``data`` and flush it to disk. If that fails, the part written is removed: a
    torn line left behind would read as tampering. The caller holds the lock."""
    size = os.fstat(fd).st_size
    try:
        left = data
        while left:
            left = left[os.write(fd, left) :]
        os.fsync(fd)
    except BaseException:  # Ctrl-C part way through would tear the line too
        with contextlib.suppress(OSError):  # the first error is the one to report
            os.ftruncate(fd, size)
        raise


def _digest(entry: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


@dataclass
class AuditLog:
    path: Path

    @property
    def head_path(self) -> Path:
        return self.path.with_name(self.path.name + ".head")

    def _write_head(self, count: int, last: str) -> None:
        tmp = self.path.with_name(self.path.name + ".head.tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"count": count, "last": last}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.head_path)

    def _head_count(self) -> int | None:
        """The entry count in the head file, or None if there is no head file yet. Only called
        after ``entries()`` has verified the file."""
        if not self.head_path.exists():
            return None
        return int(json.loads(self.head_path.read_text(encoding="utf-8"))["count"])

    def record(
        self,
        *,
        question: str,
        candidates: list[str],
        chosen_sql: str | None,
        kind: str,
        tier: int,
        outcome: Outcome,
        diff: dict[str, Any] | None = None,
        detail: str = "",
    ) -> dict[str, Any]:
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            # The lock spans reading the last hash and appending, so two writers cannot
            # both chain onto the same entry. Closing the file releases it.
            fcntl.flock(fd, fcntl.LOCK_EX)
            existing = self.entries()  # verified: at most one entry ahead of the head
            prev = _digest(existing[-1]) if existing else _GENESIS
            if self._head_count() != len(existing):
                self._write_head(len(existing), prev)  # before the append: see the module text
            entry = self._entry(question, candidates, chosen_sql, kind, tier, outcome, diff, detail)
            entry["prev"] = prev
            _append(fd, (json.dumps(entry, sort_keys=True) + "\n").encode())
            self._write_head(len(existing) + 1, _digest(entry))
        finally:
            os.close(fd)
        return entry

    def _entry(
        self,
        question: str,
        candidates: list[str],
        chosen_sql: str | None,
        kind: str,
        tier: int,
        outcome: str,
        diff: dict[str, Any] | None,
        detail: str,
    ) -> dict[str, Any]:
        return {
            "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "question": question,
            "candidates": candidates,
            "chosen_sql": chosen_sql,
            "kind": kind,
            "tier": tier,
            "outcome": outcome,
            "diff": diff or {},
            "detail": detail,
        }

    def entries(self) -> list[dict[str, Any]]:
        """All entries, after verifying the hash chain."""
        if not self.path.exists():
            self._check_head([])  # a deleted log whose head file remains is tampering
            return []
        out: list[dict[str, Any]] = []
        expected = _GENESIS
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AuditTampered(f"audit log line {number} is damaged or incomplete") from exc
            if not isinstance(entry, dict) or entry.get("prev") != expected:
                raise AuditTampered(f"audit log line {number} does not follow line {number - 1}")
            out.append(entry)
            expected = _digest(entry)
        self._check_head(out)
        return out

    def _check_head(self, entries: list[dict[str, Any]]) -> None:
        if not self.head_path.exists():
            if entries:
                raise AuditTampered(f"audit log has {len(entries)} entries but no head file")
            return
        try:
            head = json.loads(self.head_path.read_text(encoding="utf-8"))
            count, last = int(head["count"]), str(head["last"])
        except (ValueError, KeyError, TypeError) as exc:
            raise AuditTampered("the audit log's head file is damaged") from exc
        # An append that crashed before the head was rewritten leaves one extra entry,
        # which is accepted; fewer entries than the head records means some were removed.
        if (
            len(entries) < count
            or len(entries) > count + 1
            or (count and _digest(entries[count - 1]) != last)
        ):
            raise AuditTampered(
                f"audit log has {len(entries)} entries; its head file records {count}"
            )
