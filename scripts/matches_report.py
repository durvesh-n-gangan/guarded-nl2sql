"""Phase 5 slice 5.3 report: value retrieval on Spider dev, kaggle-7b-r3 at its chosen step.

    uv run python scripts/matches_report.py --count   # before the run: prompts that change
    uv run python scripts/matches_report.py           # -> results/context_5.3.md

Compares runs/spider_dev/kaggle-7b-r3/step-<N>.json (``full``, phase 4) with
runs/spider_dev/kaggle-7b-r3/context-full-matches/step-<N>.json (scripts/score_spider.py
--context full-matches), paired on the same 1,034 questions, under the keep rule of
nl2sql.evaluation.ablation. Most prompts do not change (no question word equals a stored
value), so gains and losses are split by whether the prompt changed. An unchanged prompt
must give the same answer in both runs (greedy decoding); if any does not, the two runs differ
in something other than value retrieval and no keep verdict is given.

The model never saw value matches in training (PLAN §6, train as deployed), and a single
value on a column with many distinct values is an untrained use of the trained
``[values: ...]`` syntax; a result that is not kept means "not kept with this model", not
"value retrieval does not help".
"""

from __future__ import annotations

import argparse
from pathlib import Path

from context_report import SHARED, SHARED_PER_MODEL, load
from score_heldout import sha256
from score_spider import REPO, ROOT, SPIDER

from nl2sql.evaluation.ablation import compare
from nl2sql.train.spider_eval import load_spider_dev

RUN = "kaggle-7b-r3"
RESULT = Path(__file__).resolve().parents[1] / "results" / "context_5.3.md"
# the code that decides which prompts change: the scored run must have used these exact files
MATCHER = ("src/nl2sql/data/value_match.py", "src/nl2sql/data/context.py",
           "src/nl2sql/data/schema_text.py", "src/nl2sql/data/fk_infer.py",
           "src/nl2sql/train/spider_eval.py")  # fmt: skip


def changed_prompts(stats: dict[str, int]) -> set[str]:
    dev = ROOT / SPIDER / "dev.json"
    full = load_spider_dev(dev, ROOT, f"{SPIDER}/database")
    matched = load_spider_dev(
        dev, ROOT, f"{SPIDER}/database", context="full-matches", value_stats=stats
    )
    return {a.id for a, b in zip(full, matched, strict=True) if a.messages != b.messages}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", action="store_true", help="only count changed prompts")
    args = parser.parse_args()
    stats: dict[str, int] = {}
    changed = changed_prompts(stats)
    capped, not_read = stats.get("capped_columns", 0), stats.get("not_read_columns", 0)
    if args.count:
        print(f"{len(changed)} of 1034 Spider dev prompts change with value retrieval; "
              f"{capped} columns read only up to the cap, {not_read} not read")  # fmt: skip
        return 0
    (before, b_out), (after, a_out) = load(RUN, "full"), load(RUN, "full-matches")
    for f in MATCHER:
        if after["inputs"]["code_files"].get(f) != sha256(REPO / f):
            raise SystemExit(f"{f} changed since the full-matches run; the split would not match")
    if before["step"] != after["step"]:
        raise SystemExit("the two runs were scored at different steps")
    for key in SHARED + SHARED_PER_MODEL:
        if before["inputs"][key] != after["inputs"][key]:
            raise SystemExit(f"{key} differs; not a paired comparison")
    same = [q for q in b_out if q not in changed]
    moved = [q for q in same if b_out[q] != a_out[q]]
    every = compare(b_out, a_out)
    part = {
        "prompt changed": compare({q: b_out[q] for q in changed}, {q: a_out[q] for q in changed}),
        "prompt unchanged": compare({q: b_out[q] for q in same}, {q: a_out[q] for q in same}),
    }
    verdict = "withheld (unchanged prompts gave different answers)" if moved else (
        "yes" if every.kept else "no"
    )  # fmt: skip
    out = ["# Phase 5 slice 5.3: value retrieval on Spider dev", "",
           f"{RUN} at step {before['step']}, greedy decoding, execution accuracy through this "
           "project's executor on the 1,034 Spider dev questions. `full` is prompt-v2 as "
           "trained (phase 4 record); `full-matches` adds stored values equal to words of the "
           "question to their column's `[values: ...]` list (src/nl2sql/data/value_match.py). "
           f"{len(changed)} of 1,034 prompts change; {capped} columns were read only up to "
           f"the cap of 5,000 values and {not_read} not read (both the same on every run).", "",
           "The model never saw value matches in training (PLAN §6), and a single value on a "
           "column with many distinct values is an untrained use of the trained syntax, so a "
           "result that is not kept means \"not kept with this model\", not \"value retrieval "
           "does not help\".", "",
           "| questions | correct | gained | lost | p | wrong rows |",
           "|---|---|---|---|---|---|"]  # fmt: skip
    for label, c in (("all 1,034", every), *part.items()):
        out.append(f"| {label} | {c.correct_before} -> {c.correct_after} | {c.gained} | "
                   f"{c.lost} | {c.p_value:.3f} | {c.wrong_rows_before} -> "
                   f"{c.wrong_rows_after} |")  # fmt: skip
    out += ["", "An unchanged prompt must give the same outcome in both runs (greedy decoding); "
            "any difference withholds the verdict (a strict rule, chosen on purpose). "
            f"Unchanged prompts whose outcome differs: {len(moved)}"
            + (f" ({', '.join(sorted(moved)[:10])})" if moved else "") + ".", "",
            "Keep rule (approved 30 Nov): kept only if more questions are gained than lost and "
            f"wrong-row reads do not rise. **Kept: {verdict}.**"]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
