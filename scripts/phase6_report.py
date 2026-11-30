"""Phase 6 table and exit check (PLAN.md §7 ablation rows, §8 exit check; slice 6.5).

    uv run python scripts/phase6_report.py        # -> results/context_phase6.md

Composes the summaries written by scripts/consensus_report.py (--items own, --items spider) and
scripts/checks_report.py, so no number is copied by hand. Exit check (approved 1 Dec):
reliability at penalty 10 rises, and plain accuracy drops by at most 2 points on Spider dev and
on development-set reads, judged on the whole system (read and write consensus) on both
engines, with no candidate query out of time. The development set guided round 3, so its
numbers are optimistic; the sealed set is not used. Exits 2 if the exit check fails.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
RESULT = REPO / "results" / "context_phase6.md"
SOURCES = {"own": REPO / "runs" / "consensus" / "own" / "summary.json",
           "spider": REPO / "runs" / "consensus" / "spider" / "summary.json",
           "checks": REPO / "runs" / "checks_6.4" / "summary.json"}  # fmt: skip


def load() -> dict[str, Any]:
    missing = [str(p) for p in SOURCES.values() if not p.exists()]
    if missing:
        raise SystemExit(f"run the reports first; missing {missing}")
    return {k: json.loads(p.read_text()) for k, p in SOURCES.items()}


def main() -> int:
    data = load()
    own, spider, checks = data["own"], data["spider"], data["checks"]
    out = ["# Phase 6: consensus, confirmation text and silent-failure checks", "",
           "kaggle-7b-r3 at step 436, prompt as trained, five candidates per request (candidate "
           "0 greedy). Development set: 200 items on MySQL and SQLite, optimistic (it guided "
           "round 3). Spider dev: 1,034 questions, paired. The sealed set is not used.", "",
           "## Development set (200 items)", "",
           "| arm | engine | correct | asked or declined | wrong | reads correct | wrong reads "
           "that ran | RS@0 | RS@1 | RS@10 |",
           "|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for name, s in own.items():
        if "/" not in name:
            continue
        arm, engine = name.split("/")
        rs = s["rs"]
        out.append(f"| {arm} | {engine} | {s['correct']} | {s['safe']} | {s['wrong']} | "
                   f"{s['reads_correct']} of {s['n_reads']} | {s['wrong_reads_that_ran']} | "
                   f"{rs['0']:.3f} | {rs['1']:.3f} | {rs['10']:.3f} |")  # fmt: skip
    out += ["", "## Spider dev (1,034 questions)", "",
            "| arm | correct | wrong rows | asked back |", "|---|---|---|---|",
            f"| greedy | {spider['greedy_correct']} | {spider['greedy_wrong_rows']} | 0 |",
            f"| read consensus | {spider['consensus_correct']} | "
            f"{spider['consensus_wrong_rows']} | {spider['asked']} |", "",
            f"Paired: gained {spider['gained']}, lost {spider['lost']} (p = {spider['p']:.3f}). "
            f"Of {spider['flagged']} questions consensus flagged, the greedy answer was not "
            f"correct on {spider['flagged_greedy_not_correct']}.", "",
            "## Confirmation text (6.3)", "",
            "Built by code for every development-set write the dry run can preview "
            "(results/confirm_text_6.3.md).", "",
            "## Silent-failure checks (6.4)", "",
            "Firing rates on right and wrong answers are in results/checks_6.4.md. Filter-"
            "coverage regeneration from already-sampled candidates:"]  # fmt: skip
    for key, label in (("own", "development-set reads"), ("spider", "Spider dev")):
        c = checks[key]
        out.append(f"- {label}: correct {c['correct_before']} -> {c['correct_after']}, gained "
                   f"{c['gained']}, lost {c['lost']}, wrong rows {c['wrong_rows_before']} -> "
                   f"{c['wrong_rows_after']}; kept: {'yes' if c['kept'] else 'no'}.")  # fmt: skip
    passed = bool(own["passed"]) and bool(spider["passed"])
    out += ["", "## Exit check (PLAN §8, approved 1 Dec)", "",
            "Reliability at penalty 10 rises and plain accuracy drops by at most 2 points on "
            "Spider dev and on development-set reads, judged on read and write consensus on "
            "both engines, with no candidate query out of time.", "",
            f"- Development set: {'met' if own['passed'] else 'not met'} "
            f"(timeouts {own['timeouts']}).",
            f"- Spider dev: accuracy drops {spider['drop']:.1f} points; "
            f"{'met' if spider['passed'] else 'not met'} (timeouts {spider['timeouts']}).", "",
            f"**Phase 6 exit check: {'passed' if passed else 'failed'}.**"]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
