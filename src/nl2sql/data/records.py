"""One training example (PLAN.md §5, §6), stored as structured fields, not a finished prompt.

Phase 4's prompt formatter turns a record into chat messages: it renders the schema from the
database file at ``db_path`` (relative to the data root), adds the optional parts (hints,
join paths, value matches, examples) and drops each of them in a share of examples, as the
training recipe requires. Keeping the parts apart here is what makes that possible.

The target is what the model must produce: one line in the output contract
(``SQL: ...``, ``CLARIFY: ...`` or ``REFUSE: ...``; nl2sql.contract).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from nl2sql.contract import parse_action

Category = Literal["read", "write", "clarify", "refuse"]
Action = Literal["sql", "clarify", "refuse"]
WriteKind = Literal["insert", "update", "delete", "schema"]

_ACTION_OF: dict[str, str] = {
    "read": "sql", "write": "sql", "clarify": "clarify", "refuse": "refuse"
}  # fmt: skip
_PREFIX: dict[str, str] = {"sql": "SQL:", "clarify": "CLARIFY:", "refuse": "REFUSE:"}
_WRITE_KINDS = frozenset({"insert", "update", "delete", "schema"})


@dataclass(frozen=True)
class Example:
    id: str
    source: str  # spider, gretel, own-write, clarify, refuse, ...
    db_id: str
    db_path: str  # POSIX path relative to the data root
    question: str
    category: Category
    action: Action
    target: str  # the text after the contract prefix, one line
    write_kind: WriteKind | None = None
    hints: str | None = None  # optional prompt part (BIRD-style evidence, user notes)
    used_tables: tuple[str, ...] = ()
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("id", "source", "db_id", "question", "target"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} is empty")
        if "\n" in self.target or "\r" in self.target:
            raise ValueError("target must be one line")
        if any(self.target.startswith(p) for p in _PREFIX.values()):
            raise ValueError("target must not carry the contract prefix")
        if self.category not in _ACTION_OF:
            raise ValueError(f"unknown category {self.category!r}")
        if _ACTION_OF[self.category] != self.action:
            raise ValueError(f"category {self.category} needs action {_ACTION_OF[self.category]}")
        if (self.category == "write") != (self.write_kind is not None):
            raise ValueError("write_kind is set exactly for write examples")
        if self.write_kind is not None and self.write_kind not in _WRITE_KINDS:
            raise ValueError(f"unknown write_kind {self.write_kind!r}")
        path = PurePosixPath(self.db_path)
        if path.is_absolute() or ".." in path.parts or not self.db_path:
            raise ValueError("db_path must be relative to the data root")
        object.__setattr__(self, "used_tables", tuple(self.used_tables))
        object.__setattr__(self, "meta", dict(self.meta))
        parse_action(self.target_line())  # the target must survive the real contract parser

    def target_line(self) -> str:
        return f"{_PREFIX[self.action]} {self.target}"

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Example:
        values = dict(data)
        values["used_tables"] = tuple(values.get("used_tables", ()))
        return cls(**values)


@dataclass(frozen=True)
class Dropped:
    """A source item that did not become an example, and why."""

    id: str
    db_id: str
    question: str
    sql: str
    reason: str
    detail: str = ""  # what the generator produced, when there was something (for diagnosis)


def save_jsonl(path: Path, examples: Iterable[Example]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as out:
        for example in examples:
            out.write(example.to_json() + "\n")
            count += 1
    return count


def load_jsonl(path: Path) -> list[Example]:
    examples: list[Example] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        example = Example.from_dict(json.loads(line))
        if example.id in seen:
            raise ValueError(f"{path}:{number}: duplicate id {example.id}")
        seen.add(example.id)
        examples.append(example)
    return examples
