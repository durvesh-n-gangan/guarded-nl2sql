"""Run manifests (PLAN.md §7 "Trustworthy runs").

Each evaluation run gets its own folder ``<out_dir>/<UTC timestamp>-<name>[-n]/`` holding
- ``results.jsonl``: one line per scored item, appended as the run goes;
- ``failures.jsonl``: one line per failed item, appended as it happens;
- ``INCOMPLETE``: present until the run finishes, so a crashed run is never read as a result;
- ``manifest.json``: written last, atomically (fsync, then rename).

The manifest records what is needed to reproduce a number: the model (name, digest, server
version), the test-item file, its SHA-256 and the ids expected, the prompt template's
SHA-256, a free-form ``context`` (prompt builder and schema format versions, engine and
executor settings), the SHA-256 of every sample-database definition, the sampling options
(seed, run index), the code commit, whether the tree had uncommitted changes and a hash of
that diff, the Python, SQLite and sqlglot versions, start and finish times, the failures,
and the summary. The runner also stores each item's rendered-prompt hash in its result.

A run is valid only if no item failed and the results cover exactly the expected ids, once
each. Failures include a dead model server and any error while scoring an item (a gold
query that does not run is a test-set error, not a wrong answer): use ``guard(item_id)``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any

from nl2sql.sample_dbs import DATABASES

JsonDict = dict[str, Any]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed arguments, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True, timeout=10,
    ).stdout  # fmt: skip


def git_state(repo: Path) -> tuple[str, bool]:
    """(commit, dirty) of the git checkout at ``repo``; ("unknown", True) if not a repo."""
    if not (repo / ".git").exists():
        return "unknown", True
    try:
        commit = _git(repo, "rev-parse", "HEAD").strip()
        status = _git(repo, "status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        return "unknown", True
    return commit, bool(status.strip())


def _diff_sha256(repo: Path) -> str:
    try:
        return sha256_text(_git(repo, "diff", "HEAD") + _git(repo, "status", "--porcelain"))
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def sample_db_hashes() -> dict[str, str]:
    return {name: sha256_text(repr(db)) for name, db in sorted(DATABASES.items())}


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _make_run_dir(out_dir: Path, run_name: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    for n in range(1000):
        candidate = out_dir / (f"{stamp}-{run_name}" + (f"-{n}" if n else ""))
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise RuntimeError(f"could not create a run folder in {out_dir}")  # pragma: no cover


def _append(path: Path, record: JsonDict) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, default=str) + "\n")


@dataclass
class RunRecorder:
    run_dir: Path
    header: JsonDict
    expected_ids: tuple[str, ...]
    failures: list[JsonDict] = field(default_factory=list)
    result_ids: list[str] = field(default_factory=list)
    finished: bool = False

    @classmethod
    def start(
        cls,
        *,
        out_dir: Path,
        run_name: str,
        model: JsonDict,
        items_path: Path,
        expected_ids: Sequence[str],
        prompt: str,
        options: JsonDict,
        repo: Path,
        context: JsonDict | None = None,
    ) -> RunRecorder:
        commit, dirty = git_state(repo)
        header: JsonDict = {
            "run_name": run_name,
            "started_at": _now(),
            "model": model,
            "items": {
                "path": str(items_path),
                "sha256": sha256_file(items_path),
                "n_expected": len(expected_ids),
            },
            "prompt_sha256": sha256_text(prompt),
            "context": context or {},
            "sample_db_sha256": sample_db_hashes(),
            "options": options,
            "code_commit": commit,
            "code_dirty": dirty,
            "code_diff_sha256": _diff_sha256(repo) if dirty and commit != "unknown" else "",
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "sqlglot": version("sqlglot"),
        }
        run_dir = _make_run_dir(out_dir, run_name)
        (run_dir / "INCOMPLETE").write_text(header["started_at"] + "\n", encoding="utf-8")
        (run_dir / "results.jsonl").touch()
        (run_dir / "failures.jsonl").touch()
        return cls(run_dir=run_dir, header=header, expected_ids=tuple(expected_ids))

    def _check_open(self) -> None:
        if self.finished:
            raise RuntimeError("this run is finished; start a new one")

    def add_result(self, result: JsonDict) -> None:
        self._check_open()
        item_id = result.get("item_id")
        if not isinstance(item_id, str):
            raise ValueError("a result needs an item_id")
        _append(self.run_dir / "results.jsonl", result)
        self.result_ids.append(item_id)

    def record_failure(self, item_id: str, error: str) -> None:
        """A request or a scoring step failed for this item. Invalidates the run."""
        self._check_open()
        record = {"item_id": item_id, "error": error}
        _append(self.run_dir / "failures.jsonl", record)
        self.failures.append(record)

    @contextmanager
    def guard(self, item_id: str) -> Iterator[None]:
        """Record any exception raised while handling ``item_id`` as a failure, and go on."""
        try:
            yield
        except Exception as exc:  # noqa: BLE001 - every error must invalidate the run
            self.record_failure(item_id, f"{type(exc).__name__}: {exc}")

    def coverage_problems(self) -> list[str]:
        problems: list[str] = []
        counts = Counter(self.result_ids)
        duplicates = sorted(i for i, n in counts.items() if n > 1)
        missing = sorted(
            set(self.expected_ids) - set(counts) - {f["item_id"] for f in self.failures}
        )
        unexpected = sorted(set(counts) - set(self.expected_ids))
        if duplicates:
            problems.append(f"duplicate results: {', '.join(duplicates)}")
        if missing:
            problems.append(f"missing results: {', '.join(missing)}")
        if unexpected:
            problems.append(f"unexpected results: {', '.join(unexpected)}")
        return problems

    def finish(self, summary: JsonDict) -> Path:
        self._check_open()
        problems = self.coverage_problems()
        manifest = {
            **self.header,
            "finished_at": _now(),
            "n_results": len(self.result_ids),
            "failures": self.failures,
            "coverage_problems": problems,
            "valid": not self.failures and not problems,
            "summary": summary,
        }
        path = self.run_dir / "manifest.json"
        tmp = self.run_dir / ".manifest.json.tmp"
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(manifest, indent=2, sort_keys=True, default=str) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        (self.run_dir / "INCOMPLETE").unlink()
        self.finished = True
        return path
