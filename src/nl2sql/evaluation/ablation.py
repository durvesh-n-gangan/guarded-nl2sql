"""Paired comparison of two runs over the same questions, and the phase 5 keep rule.

Keep rule (phase 5 slice list, approved by the user 30 Nov): a context addition is kept only
if correct answers rise in the paired comparison (more questions gained than lost) and the
count of wrong-row reads (outcome ``wrong``: the query ran and returned different rows) does
not rise. The exact McNemar p-value is reported beside it, not used to decide, so a gain by a
few questions is visible as such.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

WRONG_ROWS = "wrong"


def mcnemar(gained: int, lost: int) -> float:
    """Exact two-sided McNemar test on the discordant pairs."""
    n, k = gained + lost, min(gained, lost)
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


@dataclass(frozen=True)
class Comparison:
    correct_before: int
    correct_after: int
    gained: int
    lost: int
    wrong_rows_before: int
    wrong_rows_after: int

    @property
    def p_value(self) -> float:
        return mcnemar(self.gained, self.lost)

    @property
    def kept(self) -> bool:
        return self.gained > self.lost and self.wrong_rows_after <= self.wrong_rows_before


def compare(before: Mapping[str, str], after: Mapping[str, str]) -> Comparison:
    """``before``, ``after``: question id -> outcome, for two runs on the same questions."""
    if set(before) != set(after):
        raise ValueError("the two runs did not answer the same questions")
    return Comparison(
        correct_before=sum(o == "correct" for o in before.values()),
        correct_after=sum(o == "correct" for o in after.values()),
        gained=sum(after[q] == "correct" and before[q] != "correct" for q in before),
        lost=sum(before[q] == "correct" and after[q] != "correct" for q in before),
        wrong_rows_before=sum(o == WRONG_ROWS for o in before.values()),
        wrong_rows_after=sum(o == WRONG_ROWS for o in after.values()),
    )
