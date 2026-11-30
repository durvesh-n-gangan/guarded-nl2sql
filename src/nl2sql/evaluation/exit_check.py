"""Phase 4 exit check (PLAN.md §8), judged on the sealed set (slice 4.12).

"Fine-tuned beats base on writes and on the three-action output, does not regress on Spider
reads, and the count of wrong-row answers does not rise. For the 7B ... 'not worse than base'
on writes is enough." Made exact here, before any model saw the sealed set:

- writes: correct writes, tuned > base (tuned >= base with ``writes_not_worse``, the 7B);
- three_action: correct ambiguous (asked) + correct unanswerable (declined), tuned > base;
- wrong_rows: reads that ran and returned wrong rows, tuned <= base;
- spider_reads: Spider dev questions answered correctly (of the same 1,034), tuned >= base;
  exact counts, not the rounded percentage.

A summary missing a category or count raises KeyError: nothing defaults to zero.

Counts are compared as they are; the report prints exact McNemar p-values beside them, so a
pass by one item is visible as such.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Criterion:
    name: str
    base: float
    tuned: float
    rule: str
    passed: bool


@dataclass(frozen=True)
class ExitCheck:
    criteria: tuple[Criterion, ...]

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.criteria)


def _correct(summary: Mapping[str, Any], category: str) -> int:
    return int(summary["by_category"][category]["correct"])


def judge(
    base: Mapping[str, Any],
    tuned: Mapping[str, Any],
    *,
    spider_base: int,
    spider_tuned: int,
    writes_not_worse: bool = False,
) -> ExitCheck:
    """`base`, `tuned`: one engine's summary from scripts/score_own.py (MySQL for 4.12)."""
    writes_b, writes_t = _correct(base, "write"), _correct(tuned, "write")
    three_b = _correct(base, "ambiguous") + _correct(base, "unanswerable")
    three_t = _correct(tuned, "ambiguous") + _correct(tuned, "unanswerable")
    wrong_b, wrong_t = int(base["wrong_reads_that_ran"]), int(tuned["wrong_reads_that_ran"])
    return ExitCheck(
        (
            Criterion(
                "writes", writes_b, writes_t,
                "tuned >= base" if writes_not_worse else "tuned > base",
                writes_t >= writes_b if writes_not_worse else writes_t > writes_b,
            ),
            Criterion("three_action", three_b, three_t, "tuned > base", three_t > three_b),
            Criterion("wrong_rows", wrong_b, wrong_t, "tuned <= base", wrong_t <= wrong_b),
            Criterion(
                "spider_reads", spider_base, spider_tuned, "tuned >= base",
                spider_tuned >= spider_base,
            ),
        )
    )  # fmt: skip
