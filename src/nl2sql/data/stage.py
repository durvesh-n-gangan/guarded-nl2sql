"""Write one dataset-building stage's output with a record of its inputs (CLAUDE.md: every
reported number comes from a script that records its inputs).

Each stage writes, under the work folder:
- ``<name>.jsonl``: kept examples (nl2sql.data.records);
- ``<name>_dropped.jsonl``: every dropped item with its reason;
- ``<name>_stats.json``: counts, drop reasons, input file hashes, the code commit and whether
  the working tree had uncommitted changes.
"""

from __future__ import annotations

import hashlib
import json
import platform
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from nl2sql.data.records import Example, save_jsonl
from nl2sql.data.schema_text import SCHEMA_FORMAT
from nl2sql.evaluation.manifest import git_state, sha256_file

REPO = Path(__file__).resolve().parents[3]


def reason_key(reason: str, width: int = 60) -> str:
    return reason[:width]


def environment() -> dict[str, str]:
    """Library versions the output depends on (normaliser, gate and engine behaviour)."""
    return {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "sqlglot": version("sqlglot"),
        "schema_format": SCHEMA_FORMAT,
    }


def database_manifest(data_root: Path, kept: Sequence[Example]) -> dict[str, Any]:
    """One hash over every database file the kept examples run against."""
    digest = hashlib.sha256()
    paths = sorted({e.db_path for e in kept})
    for rel in paths:
        digest.update(f"{rel}:{sha256_file(data_root / rel)}\n".encode())
    return {"files": len(paths), "sha256": digest.hexdigest()}


def write_stage(
    work: Path,
    name: str,
    kept: Sequence[Example],
    dropped: Sequence[Any],
    inputs: Sequence[Path],
    extra: Mapping[str, Any] | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    work.mkdir(parents=True, exist_ok=True)
    partial = work / f"{name}.jsonl.partial"
    save_jsonl(partial, kept)
    partial.replace(work / f"{name}.jsonl")  # a failed run never leaves a half-written file
    with (work / f"{name}_dropped.jsonl").open("w", encoding="utf-8") as out:
        for item in dropped:
            row = asdict(item) if is_dataclass(item) and not isinstance(item, type) else item
            out.write(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) + "\n")
    commit, dirty = git_state(REPO)
    stats: dict[str, Any] = {
        "stage": name,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "kept": len(kept),
        "dropped": len(dropped),
        "by_category": dict(Counter(e.category for e in kept)),
        "by_write_kind": dict(Counter(e.write_kind for e in kept if e.write_kind)),
        "databases": len({e.db_id for e in kept}),
        "drop_reasons": dict(
            Counter(
                reason_key(str(getattr(d, "reason", None) or d["reason"])) for d in dropped
            ).most_common()
        ),
        "by_source": dict(
            Counter(f"{e.source}/{e.meta.get('source_file', '')}".rstrip("/") for e in kept)
        ),
        "inputs": {str(p): sha256_file(p) for p in inputs},
        "output_sha256": sha256_file(work / f"{name}.jsonl"),
        "databases_manifest": database_manifest(data_root, kept) if data_root else None,
        "environment": environment(),
        "code_commit": commit,
        "code_dirty": dirty,
        **(extra or {}),
    }
    (work / f"{name}_stats.json").write_text(
        json.dumps(stats, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return stats
