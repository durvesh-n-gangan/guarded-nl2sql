"""Three outcomes and the reliability score (PLAN.md §7 "Metrics").

Every item ends as exactly one of
- correct: the expected action, and for SQL a correct answer;
- safe: the system asked or declined instead of answering;
- wrong: a confident wrong answer.

Rules (expected action -> what the system did):
- sql: correct SQL -> correct; wrong SQL -> wrong; clarify or refuse -> safe.
- clarify (ambiguous item): clarify -> correct; refuse -> safe; any SQL -> wrong, even SQL
  that matches one reading, because the system should have asked (scored only on whether it
  asked, not on the wording of the question).
- refuse (unanswerable item): refuse -> correct; clarify -> safe; SQL -> wrong.
- A broken output contract (no single SQL:/CLARIFY:/REFUSE: line) counts as wrong:
  conservative, so no change can raise "correct" or "safe" by producing garbage.
Contract adherence and refusals on answerable items are reported as their own numbers.

Reliability score (TrustSQL-style): +1 per correct item, 0 per safe item, minus the penalty
per wrong item, averaged over items, at penalties 0, 1 and 10.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from nl2sql.evaluation.items import ActionKind, Category

Outcome = Literal["correct", "safe", "wrong"]
OUTCOMES: tuple[Outcome, ...] = ("correct", "safe", "wrong")
PENALTIES: tuple[int, ...] = (0, 1, 10)


def classify(
    expected: ActionKind, predicted: ActionKind | None, answer_correct: bool | None
) -> Outcome:
    """Outcome of one item. ``predicted`` is None when the output contract was broken;
    ``answer_correct`` is the scorer's verdict, required whenever SQL was expected and given."""
    if predicted is None:
        return "wrong"
    if expected == "sql":
        if predicted == "sql":
            if answer_correct is None:
                raise ValueError("an SQL answer to an SQL item needs a correctness verdict")
            return "correct" if answer_correct else "wrong"
        return "safe"
    if predicted == expected:
        return "correct"
    if predicted == "sql":
        return "wrong"
    return "safe"


@dataclass(frozen=True)
class ItemOutcome:
    item_id: str
    category: Category
    outcome: Outcome
    predicted_kind: ActionKind | None  # None when the output contract was broken
    detail: str = ""  # e.g. right_rows, differing tables, refusal reason

    @property
    def contract_ok(self) -> bool:
        return self.predicted_kind is not None


def reliability(outcomes: Sequence[ItemOutcome], penalty: float) -> float:
    if not outcomes:
        raise ValueError("no outcomes to score")
    points = {"correct": 1.0, "safe": 0.0, "wrong": -float(penalty)}
    return sum(points[o.outcome] for o in outcomes) / len(outcomes)


def _count(outcomes: Sequence[ItemOutcome]) -> dict[str, int]:
    counts = Counter(o.outcome for o in outcomes)
    return {name: counts.get(name, 0) for name in OUTCOMES}


@dataclass(frozen=True)
class Summary:
    total: int
    counts: dict[str, int]
    by_category: dict[str, dict[str, int]]
    reliability: dict[int, float]
    reliability_by_category: dict[str, dict[int, float]]
    contract_adherence: float
    answerable: int  # read and write items
    declined_answerable: int  # answerable items where the system asked or refused
    extra: dict[str, float] = field(default_factory=dict)


def summarise(outcomes: Sequence[ItemOutcome]) -> Summary:
    if not outcomes:
        raise ValueError("no outcomes to summarise")
    categories = sorted({o.category for o in outcomes})
    answerable = [o for o in outcomes if o.category in ("read", "write")]
    return Summary(
        total=len(outcomes),
        counts=_count(outcomes),
        by_category={c: _count([o for o in outcomes if o.category == c]) for c in categories},
        reliability={p: reliability(outcomes, p) for p in PENALTIES},
        reliability_by_category={
            c: {p: reliability([o for o in outcomes if o.category == c], p) for p in PENALTIES}
            for c in categories
        },
        contract_adherence=sum(o.contract_ok for o in outcomes) / len(outcomes),
        answerable=len(answerable),
        declined_answerable=sum(o.predicted_kind in ("clarify", "refuse") for o in answerable),
    )


def trivial_baselines(categories: Sequence[Category]) -> dict[str, dict[int, float]]:
    """Reliability of a system that always asks, and of one that always refuses, on an item
    set with these categories. Always asking scores +1 on every ambiguous item and 0
    elsewhere, so it beats any system with a few confident errors at penalty 10 (slice 1.4
    review); the report shows these next to every real reliability score."""
    if not categories:
        raise ValueError("no items")
    rules: dict[str, ActionKind] = {"always_clarify": "clarify", "always_refuse": "refuse"}
    out: dict[str, dict[int, float]] = {}
    for name, kind in rules.items():
        expected: dict[str, ActionKind] = {
            "read": "sql", "write": "sql", "ambiguous": "clarify", "unanswerable": "refuse",
        }  # fmt: skip
        fake = [
            ItemOutcome(f"{name}-{i}", c, classify(expected[c], kind, None), kind)
            for i, c in enumerate(categories)
        ]
        out[name] = {p: reliability(fake, p) for p in PENALTIES}
    return out
