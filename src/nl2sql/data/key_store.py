"""The user's decisions on inferred foreign keys (PLAN.md §4.1; phase 5 slice 5.2).

An inferred key (``nl2sql.data.fk_infer``) reaches the prompt only after the user confirms it,
and each candidate is asked about once: confirmations and rejections are kept in one JSON file
per database. ``apply_confirmed`` adds the confirmed keys to the schema using the names the
schema reader gave, never the stored text, and leaves out a stored key whose table or column
no longer exists.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from nl2sql.data.fk_infer import Candidate, compatible
from nl2sql.data.schema_text import Column, SchemaUnsafe, Table, checked_name

FORMAT = "nl2sql-keys-v1"
MAX_BYTES = 1_000_000  # a store is a few kilobytes; a larger file is refused, not parsed
_FIELDS = ("table", "column", "ref_table", "ref_column")
Key = tuple[str, str, str, str]


class KeyStore:
    def __init__(self, path: Path, database: str) -> None:
        """``database`` names the database the decisions belong to; a file written for
        another database is refused, as is a damaged one (never silently ignored)."""
        self.path, self.database = path, database
        self._decisions: dict[Key, tuple[dict[str, str], bool]] = {}
        if path.exists():
            self._load()

    def _load(self) -> None:
        where = f"key store {self.path}"
        if self.path.stat().st_size > MAX_BYTES:
            raise ValueError(f"{where} is larger than {MAX_BYTES} bytes")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{where} is not valid JSON") from exc
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise ValueError(f"{where} is not in format {FORMAT}")
        if data.get("database") != self.database:
            raise ValueError(f"{where} belongs to another database")
        decisions = data.get("decisions")
        if not isinstance(decisions, list):
            raise ValueError(f"{where} has no decisions list")
        for entry in decisions:
            ok = (
                isinstance(entry, dict)
                and set(entry) == {*_FIELDS, "confirmed"}
                and all(isinstance(entry[f], str) for f in _FIELDS)
                and isinstance(entry["confirmed"], bool)
            )
            if not ok:
                raise ValueError(f"{where} has a damaged decision")
            try:
                names = {f: checked_name(entry[f]) for f in _FIELDS}
            except SchemaUnsafe as exc:
                raise ValueError(f"{where} has an unsafe name") from exc
            key = Candidate(**names, named=False).key()
            self._decisions[key] = (names, entry["confirmed"])

    def decision(self, candidate: Candidate) -> bool | None:
        """True if confirmed, False if rejected, None if not yet asked."""
        found = self._decisions.get(candidate.key())
        return None if found is None else found[1]

    def pending(self, candidates: Sequence[Candidate]) -> list[Candidate]:
        return [c for c in candidates if self.decision(c) is None]

    def confirmed(self) -> tuple[Key, ...]:
        return tuple(k for k, (_, ok) in self._decisions.items() if ok)

    def record(self, candidate: Candidate, confirmed: bool) -> None:
        """Written to disk first, then kept: a failed write leaves both as they were. One
        process at a time: two writers to one store would lose each other's decisions."""
        names = {f: checked_name(getattr(candidate, f)) for f in _FIELDS}
        decisions = self._decisions | {candidate.key(): (names, confirmed)}
        self._write(decisions)
        self._decisions = decisions

    def _write(self, decisions: dict[Key, tuple[dict[str, str], bool]]) -> None:
        data = {
            "format": FORMAT,
            "database": self.database,
            "decisions": [names | {"confirmed": ok} for names, ok in decisions.values()],
        }
        write_json_atomic(self.path, data)


def write_json_atomic(path: Path, data: object) -> None:
    """Replaces ``path`` whole: written to a temporary file in the same folder, flushed to
    disk, then renamed over it, so a crash never leaves half a file (stores of slice 5.2 and
    5.4)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".store-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)  # the rename itself survives a power loss
    finally:
        os.close(folder)


def apply_confirmed(tables: Sequence[Table], store: KeyStore) -> tuple[Table, ...]:
    """``tables`` with the store's confirmed keys added (rejected and pending ones never).
    A stored key is added only if it could have been inferred: its column and target exist,
    the target is its table's single-column primary key and the types are compatible. Table
    names that differ only in case are ambiguous, so keys touching them are left out."""
    counts: dict[str, int] = {}
    for table in tables:
        counts[table.name.lower()] = counts.get(table.name.lower(), 0) + 1
    by_name = {x.name.lower(): x for x in tables if counts[x.name.lower()] == 1}

    def column(table: Table, name: str) -> Column | None:
        return next((c for c in table.columns if c.name.lower() == name), None)

    added: dict[str, list[tuple[str, str, str]]] = {}
    for t, c, rt, rc in store.confirmed():
        child, parent = by_name.get(t), by_name.get(rt)
        if child is None or parent is None or (t, c) == (rt, rc):
            continue
        col, ref = column(child, c), column(parent, rc)
        pks = [x for x in parent.columns if x.primary_key]
        if col is None or ref is None or pks != [ref] or not compatible(col.type, ref.type):
            continue
        fk = (col.name, parent.name, ref.name)
        have = [*child.foreign_keys, *added.get(child.name, [])]
        if any(tuple(x.lower() for x in h) == tuple(x.lower() for x in fk) for h in have):
            continue
        added.setdefault(child.name, []).append(fk)
    return tuple(
        replace(t, foreign_keys=t.foreign_keys + tuple(added[t.name])) if t.name in added else t
        for t in tables
    )
