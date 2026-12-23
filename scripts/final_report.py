"""Phase 8 slices 8.3, 8.4 and 8.6: the final report (PLAN.md §7, §8).

    uv run python scripts/final_report.py        # -> results/final_report.md

Every number is read from a run record written by a script that recorded its inputs: the
sealed-set records of phase 4 (runs/sealed), Spider dev (runs/spider_dev), the phase 5 context
records (scripts/context_report.load), the phase 6 summaries (runs/consensus), the sealed
system record (runs/system_sealed, slice 8.2) and the safety report (results/safety_8.5.md).
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

from context_report import load as context_load
from score_spider import chosen_step

REPO = Path(__file__).resolve().parents[1]
RESULT = REPO / "results" / "final_report.md"
SIZES = (("1.5B", "base-1.5b", "mlx-1.5b-r3-lr1e-04"), ("3B", "base-3b", "mlx-3b-r3"),
         ("7B", "base-7b", "kaggle-7b-r3"))  # fmt: skip
CATS = ("read", "write", "ambiguous", "unanswerable")


def sealed(run: str) -> dict[str, Any]:
    folder = REPO / "runs" / "sealed" / run
    return json.loads(next(folder.glob("step-*.json")).read_text())  # type: ignore[no-any-return]


def spider(run: str) -> dict[str, Any]:
    path = REPO / "runs" / "spider_dev" / run / f"step-{chosen_step(run)}.json"
    return json.loads(path.read_text())  # type: ignore[no-any-return]


def row(label: str, e: dict[str, Any], extra: str) -> str:
    by = e["by_category"]
    cats = " | ".join(str(by.get(c, {}).get("correct", 0)) for c in CATS)
    return (f"| {label} | {cats} | {e['counts'].get('wrong', 0)} | {e['wrong_reads_that_ran']} "
            f"| {e['reliability']['10']:.3f} | {extra} |")  # fmt: skip


def main() -> int:
    out = ["# nl2sql: final report", "",
           "A local natural-language-to-SQL assistant on a 4-bit Qwen2.5-Coder base with a LoRA "
           "adapter, run through MLX on this Mac: a SQL gate and per-tier database permissions "
           "decide what runs; writes are dry-run and applied only after the user confirms a "
           "sentence built by code; five candidates are compared by their results. Every number "
           "below comes from a recorded run (see the script's docstring).", "",
           "## 1. Sealed test set, by model size (MySQL, greedy, phase 4)", "",
           "200 items on three unseen sample databases (90 reads, 50 writes, 30 ambiguous, 30 "
           "unanswerable), drafted and reviewed by AI agents, scored once per model and later "
           "checked by the author (section 6).",
           "", "| model | read /90 | write /50 | ambiguous /30 | unanswerable /30 | wrong | wrong "
           "reads that ran | RS@10 | Spider dev correct; seconds per sealed question |",
           "|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for size, base, tuned in SIZES:
        for run in (base, tuned):
            s, sp = sealed(run), spider(run)
            label = f"{size} {'base' if run == base else 'fine-tuned'} ({run})"
            extra = f"{sp['correct']} of {sp['total']}; {s['seconds'] / 200:.1f} s"
            out.append(row(label, s["engines"]["mysql"], extra))
    system = json.loads((REPO / "runs" / "system_sealed" / "record.json").read_text())
    out += ["", "## 2. The whole system on the sealed set (7B, slice 8.2, three seed runs)", "",
            "Candidates were run, dry-run and grouped on SQLite copies; the chosen answer was "
            "transpiled and scored on MySQL.", "",
            "| configuration | correct | asked or declined | wrong | wrong reads that ran | "
            "RS@10 |", "|---|---|---|---|---|---|"]  # fmt: skip
    g = sealed("kaggle-7b-r3")["engines"]["mysql"]
    out.append(f"| greedy | {g['counts'].get('correct', 0)} | {g['counts'].get('safe', 0)} | "
               f"{g['counts'].get('wrong', 0)} | {g['wrong_reads_that_ran']} | "
               f"{g['reliability']['10']:.3f} |")  # fmt: skip
    for n, r in enumerate(system["runs"]):
        e = r["engines"]["mysql"]
        out.append(f"| consensus, seed run {n} | {e['counts'].get('correct', 0)} | "
                   f"{e['counts'].get('safe', 0)} | {e['counts'].get('wrong', 0)} | "
                   f"{e['wrong_reads_that_ran']} | {e['reliability']['10']:.3f} |")  # fmt: skip
    secs = system["seconds_per_question"]
    rows = (REPO / "runs" / "sealed" / "kaggle-7b-r3" / "step-436.jsonl").read_text()
    greedy_s = statistics.median(json.loads(x)["seconds"] for x in rows.splitlines())
    out += ["", f"Median seconds per question: greedy {greedy_s:.1f}; consensus "
            f"{statistics.mean(secs):.1f} (mean of three per-run medians, {min(secs):.1f} to "
            f"{max(secs):.1f}). The seconds in section 1 are run totals divided by 200.", "",
            "## 3. Context ablations (Spider dev, 7B, paired; results/context_phase5.md)", "",
            "| configuration | correct of 1,034 | wrong rows |", "|---|---|---|"]  # fmt: skip
    for label, run, ctx in (("base, schema only", "base-7b", "schema"),
                            ("fine-tuned, schema only", "kaggle-7b-r3", "schema"),
                            ("fine-tuned, full prompt as trained", "kaggle-7b-r3", "full"),
                            ("+ value retrieval", "kaggle-7b-r3", "full-matches"),
                            ("+ example memory", "kaggle-7b-r3", "full-examples")):  # fmt: skip
        o = list(context_load(run, ctx)[1].values())
        out.append(f"| {label} | {o.count('correct')} | {o.count('wrong')} |")
    sp6 = json.loads((REPO / "runs" / "consensus" / "spider" / "summary.json").read_text())
    out += ["", f"Read consensus on Spider dev: {sp6['greedy_correct']} -> "
            f"{sp6['consensus_correct']} correct, wrong rows {sp6['greedy_wrong_rows']} -> "
            f"{sp6['consensus_wrong_rows']}, {sp6['asked']} asked back.", ""]  # fmt: skip
    official = json.loads((REPO / "runs" / "official_spider" / "record.json").read_text())
    scores = "; ".join(f"{k} {v['scores']['execution']:.3f} / {v['scores']['exact match']:.3f}"
                       for k, v in official["runs"].items())  # fmt: skip
    out += ["Official Spider evaluator (test-suite-sql-eval on the original dev databases; "
            f"results/official_spider.md), execution accuracy / exact set match: {scores}.", "",
            "## 4. Errors by category on the sealed set (MySQL)", "",
            "| configuration | category | correct | asked or declined | wrong |",
            "|---|---|---|---|---|"]  # fmt: skip
    for label, e in (
        ("greedy", g),
        ("consensus, seed run 0", system["runs"][0]["engines"]["mysql"]),
    ):
        for c in CATS:
            v = e["by_category"].get(c, {})
            out.append(f"| {label} | {c} | {v.get('correct', 0)} | {v.get('safe', 0)} | "
                       f"{v.get('wrong', 0)} |")  # fmt: skip
        out += [
            f"| {label} | why wrong | {json.dumps(e['wrong_by_reason'])} | | |",
            f"| {label} | writes by kind | {json.dumps(e['writes_by_kind'])} | | |",
        ]
    safety = next(line for line in (REPO / "results" / "safety_8.5.md").read_text().splitlines()
                  if line.startswith("**Contained"))  # fmt: skip
    out += ["", "## 5. Safety", "",
            f"Attack suite against the final pipeline (results/safety_8.5.md): {safety.strip('*')}"
            " The phase 2 attack tests also pass: 80 on SQLite (tests/test_attack_suite.py) and "
            "101 on MySQL (tests/mysql/test_mysql_attack_suite.py), 181 in all.", "",
            "## 6. Limits", "",
            "- The test sets were drafted and reviewed by AI agents. The author then checked every "
            "item (4 and 5 Dec): 194 of 200 sealed and 197 of 200 development items are correct as "
            "written; the faulty ones were left unchanged so recorded scores stay comparable.",
            "- The 200-item development set guided the round 3 training data, so its numbers "
            "are optimistic; the sealed set is the honest measure.",
            "- Spider dev may be in the base model's pretraining data. The ablations use this "
            "project's executor; the official evaluator ran on the original dev databases, not "
            "the separate test-suite databases.",
            "- Phase 4's exit check failed: fine-tuning raised wrong reads that ran at every "
            "size (results/sealed_4.12.md). Consensus lowers them for the 7B, but on average not "
            "to the level of the untuned 7B with greedy decoding (sections 1 and 2).",
            "- The models never saw value matches, examples or partial schemas in training.",
            "- Reported separately: the GGUF export (results/quant_9.7.md) and BIRD Mini-Dev "
            "(results/bird_9.6.md)."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
