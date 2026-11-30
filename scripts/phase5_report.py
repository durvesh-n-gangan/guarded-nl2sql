"""Phase 5 ablation table (PLAN.md §7 and §8: "each addition measured in the ablation table").

    uv run python scripts/phase5_report.py        # -> results/context_phase5.md

Reads the Spider dev records of slices 5.1, 5.3 and 5.4 (through context_report.load, which
refuses partial, dirty or mismatched records) and puts every context addition beside the
configuration it was measured against, paired on the same 1,034 questions, with the keep
rule of nl2sql.evaluation.ablation. Each addition is measured against `full` (prompt-v2 as
trained) alone, never stacked on another addition, so the rows do not add up. Slices 5.2 and
5.5 change no prompt and are measured without the model; their results are linked.
"""

from __future__ import annotations

from pathlib import Path

from context_report import load

from nl2sql.evaluation.ablation import compare

RESULT = Path(__file__).resolve().parents[1] / "results" / "context_phase5.md"
# (configuration, model, context, slice)
ROWS = (("base model, schema only", "base-7b", "schema", "5.1"),
        ("base model, full prompt", "base-7b", "full", "5.1"),
        ("fine-tuned, schema only", "kaggle-7b-r3", "schema", "5.1"),
        ("fine-tuned, full prompt without types", "kaggle-7b-r3", "full-no-types", "5.1"),
        ("fine-tuned, full prompt (prompt-v2, as trained)", "kaggle-7b-r3", "full", "phase 4"),
        ("fine-tuned, full + value retrieval", "kaggle-7b-r3", "full-matches", "5.3"),
        ("fine-tuned, full + example memory", "kaggle-7b-r3", "full-examples", "5.4"))  # fmt: skip
# (addition, before, after, judged by the keep rule, note)
PAIRS = (
    ("fine-tuning (schema only)", ("base-7b", "schema"), ("kaggle-7b-r3", "schema"), False, ""),
    ("+ keys and example values", ("kaggle-7b-r3", "schema"), ("kaggle-7b-r3", "full"), True, ""),
    ("+ column types", ("kaggle-7b-r3", "full-no-types"), ("kaggle-7b-r3", "full"), True, ""),
    ("+ value retrieval", ("kaggle-7b-r3", "full"), ("kaggle-7b-r3", "full-matches"), True,
     "untrained use of the trained values syntax"),
    ("+ example memory", ("kaggle-7b-r3", "full"), ("kaggle-7b-r3", "full-examples"), True,
     "untrained prompt part; 876 prompts show an example with their own gold SQL, so most "
     "of the gain is recall; on the other 157 it is 128 -> 135 (results/context_5.4.md)"),
)  # fmt: skip


def main() -> int:
    data = {(run, ctx): load(run, ctx) for _, run, ctx, _ in ROWS}
    out = ["# Phase 5 ablation table: context pipeline on Spider dev", "",
           "Execution accuracy through this project's executor on the 1,034 Spider dev "
           "questions (not the official evaluator), greedy decoding; base-7b is the untuned "
           "Qwen2.5-Coder-7B-Instruct, the fine-tuned model is kaggle-7b-r3 at step 436. "
           "Spider dev is in-distribution for the base model's pretraining (PLAN §7); the "
           "own-set numbers come in phase 8. Wrong rows: the query ran and returned different "
           "rows.", "",
           "| configuration | correct | wrong rows | slice |", "|---|---|---|---|"]  # fmt: skip
    for label, run, ctx, slice_ in ROWS:
        o = list(data[(run, ctx)][1].values())
        out.append(f"| {label} | {o.count('correct')} | {o.count('wrong')} | {slice_} |")
    out += ["", "## Each addition, paired on the same questions", "",
            "Measured one at a time against the configuration before it, not stacked: value "
            "retrieval and example memory were each added to `full` alone. Keep rule (approved "
            "30 Nov): kept only if more questions are gained than lost and wrong-row reads do "
            "not rise; the exact McNemar p-value is shown, not used to decide.", "",
            "| addition | correct | gained | lost | p | wrong rows | kept | note |",
            "|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for label, before, after, judged, note in PAIRS:
        c = compare(data[before][1], data[after][1])
        kept = ("yes" if c.kept else "no") if judged else "not judged"
        out.append(f"| {label} | {c.correct_before} -> {c.correct_after} | {c.gained} | "
                   f"{c.lost} | {c.p_value:.3f} | {c.wrong_rows_before} -> "
                   f"{c.wrong_rows_after} | {kept} | {note} |")  # fmt: skip
    out += ["", "## Measured without the model", "",
            "- Foreign-key inference (5.2, results/context_5.2.md): on the 146 Spider training "
            "databases, 65.4% of declared keys recovered and 91.3% of proposed keys declared; "
            "inferred keys reach the prompt only after the user confirms them.",
            "- Table retrieval (5.5, results/context_5.5.md): above 20 tables only; on "
            "baseball_1 (26 tables) every needed table kept for 96.3% of questions at k = 6, "
            "against 0% for the first k tables. Off for every Spider dev database.",
            "",
            "The models never saw value matches, examples or partial schemas in training "
            "(PLAN §6, train as deployed). A retrained model with these parts in its training "
            "prompts could change the verdicts; that is outside phase 5."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
