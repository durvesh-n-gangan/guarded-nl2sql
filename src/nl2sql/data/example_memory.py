"""Example memory (PLAN.md §4.1; phase 5 slice 5.4).

Up to ``MAX_EXAMPLES`` confirmed question-and-SQL pairs of the same database are shown before
the question, in an ``Examples:`` block inside the one user turn, each answer in the ``SQL:``
form the model was trained to write. No training prompt had examples (PLAN §6), so the block
is untrained; the slice 5.4 report says so.

Pairs are chosen by word overlap with the question (Jaccard on folded words, common words left
out), ties in stored order, so the choice is the same every time; a pair with no word in
common is never chosen. Stored questions are user text that returns to the prompt, so every
pair passes ``safe_pair`` (bounded length, no control, format or separator characters, so a
pair cannot forge a line, a question or a turn) before it is stored, chosen or rendered.

Not yet wired to the user (phase 7). The first caller of ``ExampleStore.add`` must store only
pairs whose SQL passes the gate as a read against the current schema, and show a pair only to
tiers at or above the one that confirmed it (security review, 1 Dec): stored SQL is shown to
the model, and a past write or another tier's query would bias it, though every output still
passes the gate.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from nl2sql.data.key_store import write_json_atomic
from nl2sql.data.schema_text import _clean_text
from nl2sql.data.value_match import _COMMON, _fold

MAX_EXAMPLES = 5
MAX_QUESTION_CHARS = 300
MAX_SQL_CHARS = 1000
MAX_STORED = 1000  # pairs kept per database; the oldest goes first
# a full store of non-ASCII text is about 1000 * (300 + 1000) * 4 bytes in UTF-8; the cap sits
# above it, so a store that could be written can always be read back (security review, 1 Dec)
MAX_BYTES = 6_000_000
FORMAT = "nl2sql-examples-v1"


@dataclass(frozen=True)
class Pair:
    question: str
    sql: str


def safe_pair(pair: Pair) -> bool:
    return (
        0 < len(pair.question) <= MAX_QUESTION_CHARS
        and 0 < len(pair.sql) <= MAX_SQL_CHARS
        and bool(pair.question.strip() and pair.sql.strip())
        and _clean_text(pair.question)
        and _clean_text(pair.sql)
    )


def _words(text: str) -> frozenset[str]:
    return frozenset(w for w in _fold(text).split() if w not in _COMMON)


def select(pairs: Sequence[Pair], question: str, *, leave_out: Pair | None = None) -> list[Pair]:
    """The pairs sharing most words with ``question`` (Jaccard), at most ``MAX_EXAMPLES``."""
    asked = _words(question)
    scored = []
    for i, p in enumerate(pairs):
        if p == leave_out or not safe_pair(p):
            continue
        words = _words(p.question)
        shared = len(asked & words)
        if shared:
            scored.append((-shared / len(asked | words), i, p))
    return [p for _, _, p in sorted(scored)[:MAX_EXAMPLES]]


def render_examples(pairs: Sequence[Pair]) -> str:
    if not all(safe_pair(p) for p in pairs):
        raise ValueError("unsafe example pair")
    return "\n".join(f"Question: {p.question}\nSQL: {p.sql}" for p in pairs)


def _canonical(sql: str) -> str:
    return " ".join(sql.replace('"', "'").lower().split()).rstrip(";").strip()


def same_sql(a: str, b: str) -> bool:
    """The same query up to case, spacing, quote style and a trailing semicolon."""
    return _canonical(a) == _canonical(b)


class ExampleStore:
    """Confirmed pairs of one database, kept in one JSON file. A file written for another
    database, a damaged or oversized file, or an unsafe pair is refused, never ignored."""

    def __init__(self, path: Path, database: str) -> None:
        self.path, self.database = path, database
        self._pairs: list[Pair] = []
        if path.exists():
            self._load()

    def _load(self) -> None:
        where = f"example store {self.path}"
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
        entries = data.get("pairs")
        if not isinstance(entries, list):
            raise ValueError(f"{where} has no pairs list")
        if len(entries) > MAX_STORED:
            raise ValueError(f"{where} holds more than {MAX_STORED} pairs")
        for e in entries:
            ok = (
                isinstance(e, dict)
                and set(e) == {"question", "sql"}
                and all(isinstance(e[k], str) for k in e)
            )
            if not ok or not safe_pair(pair := Pair(e["question"], e["sql"])):
                raise ValueError(f"{where} has a damaged or unsafe pair")
            self._pairs.append(pair)

    def pairs(self) -> list[Pair]:
        return list(self._pairs)

    def add(self, pair: Pair) -> None:
        """Written to disk first, then kept; one process at a time."""
        if not safe_pair(pair):
            raise ValueError("unsafe example pair")
        if pair in self._pairs:
            return
        pairs = [*self._pairs, pair][-MAX_STORED:]
        write_json_atomic(
            self.path,
            {"format": FORMAT, "database": self.database,
             "pairs": [{"question": p.question, "sql": p.sql} for p in pairs]},
        )  # fmt: skip
        self._pairs = pairs
