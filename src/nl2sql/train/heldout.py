"""Checkpoint scoring on the held-out set (PLAN.md §6; slice 4.3).

Each saved checkpoint answers the 100 held-out examples (data/kaggle/heldout.jsonl, drawn from
the validation split, never trained on) and every answer is checked by running it, never by
comparing text:

- read: the answer and the target both run through ``run_read`` (gate, read-only connection,
  authorizer, deadline); correct when the result rows agree (``compare_read``; order matters
  only when the target has ORDER BY).
- write: the answer and the target each run on their own scratch copy through
  ``verify_statement`` (gate, scratch copy, deadline); correct when the resulting databases
  are the same (``same_effect``; column types compared by affinity).
- refuse / clarify: correct when the answer takes the same action; the wording is not scored.

An answer outside the output contract is its own outcome ("contract"), counted apart from
wrong SQL (PLAN.md §7). A target that does not run is a test-set error and stops the run.

The checkpoint is chosen by reads plus writes correct (80 of the 100 examples; the 10 refuse
and 10 clarify examples are too few to rank on). One example is 1.25 points and the standard
error near 80% is about 4.5 points, so neighbouring checkpoints are rarely distinguishable.
The final checkpoint is kept unless an earlier one has more than ``BAND`` more correct; then
the best is chosen (the earlier step on a tie). The margin and the steps within the band of
the best are reported with it. (19 Nov: the first rule, "earliest step within the band",
picked the 7B's step 50, trained on 12% of the data, because all nine 7B checkpoints were
within the band; the user left the choice of rule to the session.) Because the choice is made
on these examples, their score flatters the chosen checkpoint: reported numbers come from
the own test set, never from here.

Known strictness: "order by" anywhere in the target (also in a subquery or window) makes row
order count, which can only under-count correct answers. A write target that changes nothing
is refused by ``verify_statement`` ("no change") and raises ``GoldError``, so a no-op answer
can never score correct.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.own_writes import same_effect, verify_statement
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.sqlite_read import ReadRefused, run_read

CATEGORIES = ("read", "write", "refuse", "clarify")
ACTIONS = {"read": "sql", "write": "sql", "refuse": "refuse", "clarify": "clarify"}
OUTCOMES = ("correct", "wrong", "does_not_run", "wrong_action", "contract")
BAND = 2  # examples: a smaller gain than this is not a reason to leave the final checkpoint


class GoldError(RuntimeError):
    """A held-out target does not run: the held-out set is broken, not the model."""


@dataclass(frozen=True)
class HeldoutItem:
    id: str
    db_path: str
    category: str
    write_kind: str | None
    action: str
    messages: tuple[dict[str, str], ...]
    target: str


@dataclass(frozen=True)
class Verdict:
    id: str
    category: str
    outcome: str
    detail: str

    @property
    def correct(self) -> bool:
        return self.outcome == "correct"


def load_heldout(path: Path) -> list[HeldoutItem]:
    items = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        row = json.loads(line)
        if row["category"] not in CATEGORIES:
            raise ValueError(f"line {n}: unknown category {row['category']!r}")
        rel = Path(row["db_path"])
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"line {n}: db_path must stay inside the databases folder")
        if row["action"] != ACTIONS[row["category"]]:
            raise ValueError(f"line {n}: action {row['action']!r} does not fit {row['category']}")
        items.append(HeldoutItem(
            id=row["id"], db_path=row["db_path"], category=row["category"],
            write_kind=row.get("write_kind"), action=row["action"],
            messages=tuple(row["messages"]), target=row["target"],
        ))  # fmt: skip
    return items


def score_answer(item: HeldoutItem, raw: str, root: Path) -> Verdict:
    """One model output against one held-out example; all SQL runs through the executor."""
    db = root / item.db_path

    def verdict(outcome: str, detail: str = "") -> Verdict:
        return Verdict(item.id, item.category, outcome, detail)

    if item.category == "read":
        try:
            gold = run_read(db, item.target)
        except ReadRefused as exc:
            raise GoldError(f"{item.id}: target does not run: {exc}") from exc
    gold_after = None
    if item.category == "write":
        gold_write = verify_statement(db, item.target)
        if isinstance(gold_write, str):
            raise GoldError(f"{item.id}: target does not verify: {gold_write}")
        gold_after = gold_write.after
    try:
        action = parse_action(raw)
    except OutputContractError as exc:
        return verdict("contract", str(exc))
    if action.kind != item.action:
        return verdict("wrong_action", f"answered {action.kind}, expected {item.action}")
    if item.category == "read":
        try:
            mine = run_read(db, action.text)
        except ReadRefused as exc:
            return verdict("does_not_run", str(exc))
        order = "order by" in item.target.lower()
        same = compare_read(mine, [gold], order_matters=order).correct
        return verdict("correct") if same else verdict("wrong", "different result rows")
    if gold_after is not None:
        mine_write = verify_statement(db, action.text)
        if isinstance(mine_write, str):
            return verdict("does_not_run", mine_write)
        if same_effect(gold_after, mine_write.after):
            return verdict("correct")
        return verdict("wrong", "different resulting database")
    return verdict("correct")


def summarise(verdicts: Sequence[Verdict]) -> dict[str, Any]:
    categories = {
        c: {"correct": sum(v.correct for v in verdicts if v.category == c),
            "total": sum(v.category == c for v in verdicts)}
        for c in CATEGORIES
    }  # fmt: skip
    outcomes = Counter(v.outcome for v in verdicts)
    return {
        "categories": categories,
        "outcomes": {o: outcomes.get(o, 0) for o in OUTCOMES},
        "decides": categories["read"]["correct"] + categories["write"]["correct"],
        "correct": sum(v.correct for v in verdicts),
        "total": len(verdicts),
    }


def choose(scored: Sequence[tuple[int, dict[str, Any]]]) -> dict[str, Any]:
    """The final checkpoint unless an earlier one beats it by more than ``BAND`` reads plus
    writes, with what the choice rests on: the best count, the runner-up's margin, the final
    checkpoint's count and the steps within the band of the best."""
    if not scored:
        raise ValueError("no scored checkpoints")
    ranked = sorted(scored, key=lambda s: (-s[1]["decides"], s[0]))
    best_step, best = ranked[0][0], ranked[0][1]["decides"]
    final_step, final = max(scored, key=lambda s: s[0])
    chosen = final_step if best - final["decides"] <= BAND else best_step
    band = sorted(step for step, s in scored if best - s["decides"] <= BAND)
    margin = best - ranked[1][1]["decides"] if len(ranked) > 1 else None
    return {"chosen_step": chosen, "final_step": final_step,
            "final_decides": final["decides"], "best_step": best_step, "best_decides": best,
            "margin_to_runner_up": margin, "band": BAND, "steps_within_band": band}  # fmt: skip
