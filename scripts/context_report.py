"""Phase 5 slice 5.1 ablation report: Spider dev under each context configuration.

    uv run python scripts/context_report.py        # -> results/context_5.1.md

Reads runs/spider_dev/<run>/step-<N>.json (the ``full`` context, prompt-v2 as trained, scored
in phase 4) and runs/spider_dev/<run>/context-<name>/step-<N>.json (scripts/score_spider.py
--context <name>), each at the run's chosen step. Refuses a partial, unverified or dirty record,
or one whose recorded context does not match its folder. Comparisons are paired on the same
1,034 questions; the keep rule is nl2sql.evaluation.ablation (approved 30 Nov).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from score_spider import OUT, chosen_step

from nl2sql.data.context import CONFIGS
from nl2sql.evaluation.ablation import Comparison, compare

RESULT = Path(__file__).resolve().parents[1] / "results" / "context_5.1.md"
ROWS = (("base-7b", "schema"), ("base-7b", "full"),
        ("kaggle-7b-r3", "schema"), ("kaggle-7b-r3", "full"),
        ("kaggle-7b-r3", "full-no-types"))  # fmt: skip
# (what is measured, before, after, judged by the keep rule)
PAIRS = (
    ("fine-tuning, schema only", ("base-7b", "schema"), ("kaggle-7b-r3", "schema"), False),
    ("+ keys and example values (base)", ("base-7b", "schema"), ("base-7b", "full"), False),
    ("+ keys and example values", ("kaggle-7b-r3", "schema"), ("kaggle-7b-r3", "full"), True),
    ("+ column types", ("kaggle-7b-r3", "full-no-types"), ("kaggle-7b-r3", "full"), True),
)


def load(run: str, context: str) -> tuple[dict[str, Any], dict[str, str]]:
    folder = OUT / run if context == "full" else OUT / run / f"context-{context}"
    record = folder / f"step-{chosen_step(run)}.json"
    if not record.exists():
        raise SystemExit(f"{run} / {context}: no record at the chosen step ({record})")
    s = json.loads(record.read_text())
    i = s["inputs"]
    if s["total"] != 1034 or not s["dbs_verified"] or i["code_dirty"]:
        raise SystemExit(f"{record}: not a full, verified Spider dev run on committed code")
    recorded = i.get("context")
    if recorded is None:  # phase 4 records predate the option; they used prompt-v2, = full
        if context != "full" or i["prompt_version"] != "prompt-v2":
            raise SystemExit(f"{record}: no context recorded")
    elif recorded != CONFIGS[context].as_record():
        raise SystemExit(f"{record}: recorded context {recorded} is not {context}")
    lines = record.with_suffix(".jsonl").read_text().splitlines()
    outcomes = {r["id"]: r["outcome"] for r in map(json.loads, lines)}
    if len(outcomes) != s["total"]:
        raise SystemExit(f"{record}: {len(outcomes)} answers for {s['total']} questions")
    return s, outcomes


# must be equal between the two records of a pair, or the comparison is not paired
SHARED = ("dev_json_sha256", "spider_db_sha256", "generation", "questions", "base_files")
SHARED_PER_MODEL = ("adapter_sha256",)


def check_paired(data: dict[tuple[str, str], tuple[dict[str, Any], dict[str, str]]]) -> None:
    for _, before, after, _ in PAIRS:
        a, b = data[before][0], data[after][0]
        keys = SHARED if before[0] != after[0] else SHARED + SHARED_PER_MODEL
        if before[0] == after[0] and a["step"] != b["step"]:
            raise SystemExit(f"{before} and {after}: scored at different steps")
        for key in keys:
            if a["inputs"][key] != b["inputs"][key]:
                raise SystemExit(f"{before} and {after}: {key} differs; not a paired comparison")


def main() -> int:
    data = {row: load(*row) for row in ROWS}
    check_paired(data)
    out = ["# Phase 5 slice 5.1: context ablations on Spider dev", "",
           "Execution accuracy through this project's executor on the 1,034 Spider dev "
           "questions (not the official evaluator), greedy decoding, each model at its chosen "
           "step. `full` is prompt-v2 as trained (phase 4 records); `schema` is tables and "
           "columns with types only; `full-no-types` is `full` without column types. Wrong "
           "rows: the query ran and returned different rows.", "",
           "| model | context | correct | wrong rows | does not run | other | code commit |",
           "|---|---|---|---|---|---|---|"]  # fmt: skip
    for (run, context), (s, outcomes) in data.items():
        o = list(outcomes.values())
        other = len(o) - o.count("correct") - o.count("wrong") - o.count("does_not_run")
        commit = s["inputs"]["code_commit"][:7]
        out.append(f"| {run} | {context} | {o.count('correct')} | {o.count('wrong')} | "
                   f"{o.count('does_not_run')} | {other} | {commit} |")  # fmt: skip
    out += ["", "## Paired comparisons", "",
            "Keep rule (approved 30 Nov): kept only if more questions are gained than lost and "
            "wrong-row reads do not rise. The exact McNemar p-value is shown, not used to "
            "decide.", "",
            "| change | before | after | correct | gained | lost | p | wrong rows | kept |",
            "|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for label, before, after, judged in PAIRS:
        c: Comparison = compare(data[before][1], data[after][1])
        verdict = ("yes" if c.kept else "no") if judged else "not judged"
        out.append(f"| {label} | {'/'.join(before)} | {'/'.join(after)} | "
                   f"{c.correct_before} -> {c.correct_after} | {c.gained} | {c.lost} | "
                   f"{c.p_value:.3f} | {c.wrong_rows_before} -> {c.wrong_rows_after} | "
                   f"{verdict} |")  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
