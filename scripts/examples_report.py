"""Phase 5 slice 5.4 report: example memory on Spider dev, kaggle-7b-r3 at its chosen step.

    uv run python scripts/examples_report.py --count   # before the run, from gold alone
    uv run python scripts/examples_report.py           # -> results/context_5.4.md

Compares the ``full`` record (phase 4) with runs/spider_dev/kaggle-7b-r3/context-full-examples/
(scripts/score_spider.py --context full-examples), paired on the same 1,034 questions, under
the keep rule of nl2sql.evaluation.ablation. The other dev questions of the same database
stand in for the user's confirmed pairs (only those whose gold query runs; never the scored
question). Spider often asks the same query twice in different words, so a shown example can
carry the scored question's own answer: results are split into prompts with such a same-SQL
example (recall of a stored answer), prompts with examples but none of the same SQL (what
examples do for a new question), and prompts with no example (unchanged; they must give the
same outcome in both runs, or no verdict is given). The model never saw examples in training
(PLAN §6), so "not kept" means "not kept with this model".
"""

from __future__ import annotations

import argparse
from pathlib import Path

from context_report import SHARED, SHARED_PER_MODEL, load
from score_heldout import REPO, sha256
from score_spider import ROOT, SPIDER

from nl2sql.data.example_memory import Pair, same_sql
from nl2sql.evaluation.ablation import compare
from nl2sql.train.spider_eval import load_spider_dev

RUN = "kaggle-7b-r3"
RESULT = Path(__file__).resolve().parents[1] / "results" / "context_5.4.md"
CHOOSER = ("src/nl2sql/data/example_memory.py", "src/nl2sql/data/context.py",
           "src/nl2sql/data/schema_text.py", "src/nl2sql/data/value_match.py",
           "src/nl2sql/train/spider_eval.py", "src/nl2sql/train/prompt.py")  # fmt: skip


def groups() -> dict[str, set[str]]:
    dev = ROOT / SPIDER / "dev.json"
    chosen: dict[str, list[Pair]] = {}
    items = load_spider_dev(
        dev, ROOT, f"{SPIDER}/database", context="full-examples", chosen_examples=chosen
    )
    out: dict[str, set[str]] = {"same-SQL example": set(), "examples, none of the same SQL": set(),
                                "no example (prompt unchanged)": set()}  # fmt: skip
    for item in items:
        picked = chosen[item.id]
        if not picked:
            out["no example (prompt unchanged)"].add(item.id)
        elif any(same_sql(p.sql, item.target) for p in picked):
            out["same-SQL example"].add(item.id)
        else:
            out["examples, none of the same SQL"].add(item.id)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", action="store_true", help="only count the groups")
    args = parser.parse_args()
    split = groups()
    if args.count:
        for name, ids in split.items():
            print(f"{name}: {len(ids)}")
        return 0
    (before, b_out), (after, a_out) = load(RUN, "full"), load(RUN, "full-examples")
    if before["step"] != after["step"]:
        raise SystemExit("the two runs were scored at different steps")
    for key in SHARED + SHARED_PER_MODEL:
        if before["inputs"][key] != after["inputs"][key]:
            raise SystemExit(f"{key} differs; not a paired comparison")
    for f in CHOOSER:
        if after["inputs"]["code_files"].get(f) != sha256(REPO / f):
            raise SystemExit(f"{f} changed since the full-examples run; the split would differ")
    same = split["no example (prompt unchanged)"]
    moved = sorted(q for q in same if b_out[q] != a_out[q])
    every = compare(b_out, a_out)
    verdict = "withheld (unchanged prompts gave different answers)" if moved else (
        "yes" if every.kept else "no"
    )  # fmt: skip
    out = ["# Phase 5 slice 5.4: example memory on Spider dev", "",
           f"{RUN} at step {before['step']}, greedy decoding, execution accuracy through this "
           "project's executor on the 1,034 Spider dev questions. `full` is prompt-v2 as "
           "trained (phase 4 record); `full-examples` adds up to five question-and-SQL pairs "
           "of the same database, chosen by word overlap (src/nl2sql/data/example_memory.py), "
           "in an `Examples:` block before the question. On Spider dev the other dev questions "
           "of the same database stand in for the user's confirmed pairs (only those whose "
           "gold query runs, never the scored question). Measured against `full` alone, not "
           "stacked on value retrieval.", "",
           "Spider often asks the same query twice in different words, so a shown example can "
           "carry the scored question's own answer. The first row below is recall of a stored "
           "answer; the second is what examples do for a new question. \"Same SQL\" is "
           "compared after folding case, spacing and quote style (so 'France' and 'france' "
           "count as one), without resolving aliases, so a few equivalent queries sit in the "
           "second row. Pairs longer than the store's caps are left out of the pool. The model "
           "never saw examples in training (PLAN §6).", "",
           "| questions | count | correct | gained | lost | p | wrong rows |",
           "|---|---|---|---|---|---|---|"]  # fmt: skip
    rows = [(name, ids) for name, ids in split.items()] + [("all", set(b_out))]
    for name, ids in rows:
        c = compare({q: b_out[q] for q in ids}, {q: a_out[q] for q in ids})
        out.append(f"| {name} | {len(ids)} | {c.correct_before} -> {c.correct_after} | "
                   f"{c.gained} | {c.lost} | {c.p_value:.3f} | {c.wrong_rows_before} -> "
                   f"{c.wrong_rows_after} |")  # fmt: skip
    out += ["", "An unchanged prompt must give the same outcome in both runs (greedy decoding); "
            f"any difference withholds the verdict. Unchanged prompts whose outcome differs: "
            f"{len(moved)}" + (f" ({', '.join(moved[:10])})" if moved else "") + ".", "",
            "Keep rule (approved 30 Nov), applied to all questions: kept only if more questions "
            "are gained than lost and wrong-row reads do not rise. "
            f"**Kept: {verdict}.**"]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
