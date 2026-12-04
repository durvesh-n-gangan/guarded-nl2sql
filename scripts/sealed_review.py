"""A hand-check sheet for 50 sealed items (requested 3 Dec, user: "yes, download it and make
the review sheet"), so a person checks a sample of the AI-drafted, AI-reviewed sealed set.

    uv run python scripts/sealed_review.py          # -> eval/items/sealed_v1_hand_check.md
    uv run python scripts/sealed_review.py --rest   # -> eval/items/sealed_v1_hand_check_rest.md

The sample is stratified by category in proportion to the set (90/50/30/30 of 200 gives
23 reads, 12 writes, 8 ambiguous, 7 unanswerable) and drawn with a fixed seed, so the same
50 items come out every time; the ids and the seed are written at the top of the sheet. The
sheet shows each question, expected action, gold query and its result on the sample database
(nl2sql.evaluation.review_sheet), never a model answer, so the check does not lean on the
system's output. The user ticks "correct as written" or writes the change.

--rest (requested 4 Dec, user: "yes, make the sheet for the rest 150") writes the other 150
items, those not in the sample, to a second sheet in the same layout, by category then id.
Neither mode overwrites an existing sheet, so ticks already made are never lost.
"""

from __future__ import annotations

import hashlib
import random
import sys
from collections.abc import Sequence

from score_heldout import REPO
from score_own import SEALED_ITEMS

from nl2sql.evaluation.review_sheet import render
from nl2sql.evaluation.sealed_check import load_quietly

SEED = 20261203
PER_CATEGORY = {"read": 23, "write": 12, "ambiguous": 8, "unanswerable": 7}
RESULT = REPO / "eval" / "items" / "sealed_v1_hand_check.md"
RESULT_REST = REPO / "eval" / "items" / "sealed_v1_hand_check_rest.md"


def pick(items: Sequence[object]) -> list[str]:
    rng = random.Random(SEED)  # noqa: S311 - a reproducible sample, not a secret
    ids: list[str] = []
    for category, n in PER_CATEGORY.items():
        pool = sorted(i.id for i in items if i.category == category)  # type: ignore[attr-defined]
        ids += sorted(rng.sample(pool, n))
    return ids


def rest(items: Sequence[object]) -> list[str]:
    """The items not in the sample, by category (as PER_CATEGORY) then id."""
    sample = set(pick(items))
    ids: list[str] = []
    for category in PER_CATEGORY:
        ids += sorted(
            i.id  # type: ignore[attr-defined]
            for i in items
            if i.category == category and i.id not in sample  # type: ignore[attr-defined]
        )
    return ids


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args not in ([], ["--rest"]):
        raise SystemExit("usage: sealed_review.py [--rest]")
    is_rest = args == ["--rest"]
    result = RESULT_REST if is_rest else RESULT
    if result.exists():
        raise SystemExit(f"{result.relative_to(REPO)} exists: not overwritten (it may hold ticks)")
    items, error = load_quietly(SEALED_ITEMS)
    if items is None:
        raise SystemExit(f"sealed items: load failed at {error}")
    ids = rest(items) if is_rest else pick(items)
    sha = hashlib.sha256(SEALED_ITEMS.read_bytes()).hexdigest()
    what = (
        f"the {len(ids)} sealed items not in the 50-item sample ({RESULT.name}), by category "
        "then id,"
        if is_rest
        else f"50 of the 200 sealed items, stratified by category and drawn with seed {SEED}"
    )
    intro = (
        f"Hand check of {what} by scripts/sealed_review.py from "
        f"{SEALED_ITEMS.relative_to(REPO)} (sha256 {sha[:12]}). For each item: is the question "
        "clear, is the expected action right (sql, clarify or refuse), and is the gold query's "
        'result the right answer? Tick "correct as written" or write the change. When done, '
        f"count the ticks per category.\n\nItems: {', '.join(ids)}."
    )
    try:
        sheet = render(SEALED_ITEMS, ids, intro)
    except Exception as exc:  # noqa: BLE001 - the message could quote a sealed item
        raise SystemExit(f"render failed: {type(exc).__name__}") from None
    result.write_text(sheet + "\n")
    print(f"wrote {result.relative_to(REPO)}: {len(ids)} items")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
