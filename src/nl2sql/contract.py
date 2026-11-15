"""The model's output contract (PLAN.md §4.2).

The model must produce exactly one line starting with ``SQL:``, ``CLARIFY:`` or ``REFUSE:``.
Code extracts it; nothing relies on the model leaving out other text. Zero matching lines,
several, or an empty payload all break the contract, and the caller reports that instead of
guessing (contract adherence is itself a measured result, PLAN.md §7).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Kind = Literal["sql", "clarify", "refuse"]
_PREFIXES: dict[str, Kind] = {"SQL:": "sql", "CLARIFY:": "clarify", "REFUSE:": "refuse"}


class OutputContractError(ValueError):
    """The model's output did not contain exactly one valid contract line."""


@dataclass(frozen=True)
class Action:
    kind: Kind
    text: str


def parse_action(output: str) -> Action:
    found: list[Action] = []
    for line in output.splitlines():
        stripped = line.strip()
        for prefix, kind in _PREFIXES.items():
            if stripped.startswith(prefix):
                found.append(Action(kind, stripped[len(prefix) :].strip()))
    if len(found) != 1:
        raise OutputContractError(f"expected exactly one contract line, found {len(found)}")
    if not found[0].text:
        raise OutputContractError(f"empty {found[0].kind} line")
    return found[0]
