"""Audit log (PLAN.md §4.5 "Audit log").

One JSON object per line: the question, the candidate statements, the chosen SQL, its kind
and tier, the outcome, a diff summary and a UTC timestamp. The diff summary holds only counts
per table and operation plus the schema changes, never row values, so the log is not a copy
of the user's data. Each entry carries the SHA-256 of the previous entry, and reading the log
verifies the chain, so an edited or removed entry is detected. The file is created 0600 and
every append is flushed to disk.
"""

from __future__ import annotations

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


def _digest(entry: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


@dataclass
class AuditLog:
    path: Path

    def _last_hash(self) -> str:
        entries = self.entries()
        return _digest(entries[-1]) if entries else _GENESIS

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
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            # The lock spans reading the last hash and appending, so two writers cannot
            # both chain onto the same entry.
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            entry = self._entry(question, candidates, chosen_sql, kind, tier, outcome, diff, detail)
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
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
            "prev": self._last_hash(),
        }

    def entries(self) -> list[dict[str, Any]]:
        """All entries, after verifying the hash chain."""
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        expected = _GENESIS
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            entry = json.loads(line)
            if entry.get("prev") != expected:
                raise AuditTampered(f"audit log line {number} does not follow line {number - 1}")
            out.append(entry)
            expected = _digest(entry)
        return out
