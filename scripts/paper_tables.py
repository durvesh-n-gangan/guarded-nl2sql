"""The paper's tables, read from the recorded runs (user, 3 Dec: "okay do it that way, start
the outline and tables").

    uv run python scripts/paper_tables.py   # -> paper/tables.tex, tab_*.tex, tables.md

Every number is read from a run record, through the same loaders as scripts/final_report.py:
the sealed-set records of phase 4 (runs/sealed), Spider dev (runs/spider_dev), the phase 5
context records, the sealed system record (runs/system_sealed, slice 8.2), the official Spider
evaluator record (runs/official_spider, slice 8.9), the BIRD Mini-Dev records (runs/bird_minidev,
slice 9.6), the training-data statistics
(data/final_v3/train_stats.json). Nothing is
typed in by hand. tables.md is the same content for reading without LaTeX.
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path
from typing import Any

from context_report import load as context_load
from final_report import CATS, SIZES, sealed, spider

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "paper"
TRAIN_STATS = REPO / "data" / "final_v3" / "train_stats.json"
SOURCE_NAMES = {
    "spider/train_spider.json": "Spider train", "spider/train_others.json": "Spider train (others)",
    "spider-dated": "Spider train, dates shifted", "gretel": "Gretel synthetic (filtered)",
    "own-write": "own writes (built and checked by execution)", "own-read": "own reads",
    "refuse-missing": "refusals, missing table", "refuse-teacher": "refusals, teacher",
    "clarify-teacher": "clarifying questions, teacher",
}  # fmt: skip

Table = tuple[str, str, list[str], list[list[str]], str]  # label, caption, head, rows, note


def mean_range(values: list[float], fmt: str) -> str:
    return f"{statistics.mean(values):{fmt}} ({min(values):{fmt}} to {max(values):{fmt}})"


def t_data() -> Table:
    s = json.loads(TRAIN_STATS.read_text())
    rows = [[SOURCE_NAMES.get(k, k), str(v)] for k, v in
            sorted(s["by_source"].items(), key=lambda kv: -kv[1])]  # fmt: skip
    total = sum(s["by_category"].values())
    rows.append(["total", str(total)])
    cats = ", ".join(f"{k} {v}" for k, v in s["by_category"].items())
    kinds = ", ".join(f"{k} {v}" for k, v in s["by_write_kind"].items())
    return ("tab:data", "Training examples by source (round 3).", ["source", "examples"], rows,
            f"By action: {cats}. Writes by kind: {kinds}. {s['databases']} databases.")  # fmt: skip


def t_sizes() -> Table:
    rows = []
    for size, base, tuned in SIZES:
        for run in (base, tuned):
            e, sp = sealed(run)["engines"]["mysql"], spider(run)
            by = e["by_category"]
            rows.append([f"{size} {'base' if run == base else 'fine-tuned'}",
                         *(str(by.get(c, {}).get("correct", 0)) for c in CATS),
                         str(e["counts"].get("wrong", 0)), str(e["wrong_reads_that_ran"]),
                         f"{e['reliability']['10']:.2f}",
                         f"{sp['correct'] / sp['total']:.3f}"])  # fmt: skip
    return ("tab:sizes",
            "Greedy decoding by model size, base vs.\\ fine-tuned. Sealed set (MySQL, 200 items: "
            "90 read, 50 write, 30 ambiguous, 30 unanswerable), correct per category; Spider dev "
            "execution accuracy with this project's executor.",
            ["model", "read", "write", "ambig.", "unans.", "wrong", "wrong reads ran", "RS@10",
             "Spider dev"], rows,
            "RS@p: +1 correct, 0 asked back or refused, -p wrong, item mean.")  # fmt: skip


def t_system() -> Table:
    g = sealed("kaggle-7b-r3")["engines"]["mysql"]
    rec = json.loads((REPO / "runs" / "system_sealed" / "record.json").read_text())
    runs = [r["engines"]["mysql"] for r in rec["runs"]]

    def cells(es: list[dict[str, Any]], fmt_n: str, fmt_r: str, part: str = "mean") -> list[str]:
        def f(vals: list[float], fmt: str) -> str:
            if part == "range":
                return f"{min(vals):{fmt}}\u2013{max(vals):{fmt}}"
            return f"{statistics.mean(vals):{fmt}}"

        return [f([float(e["counts"].get(k, 0)) for e in es], fmt_n)
                for k in ("correct", "safe", "wrong")] + [
                f([float(e["wrong_reads_that_ran"]) for e in es], fmt_n)] + [
                f([e["reliability"][p] for e in es], fmt_r) for p in ("1", "10")]  # fmt: skip

    secs = rec["seconds_per_question"]  # median per run plus decision time (system_report.py)
    greedy_rows = REPO / "runs" / "sealed" / "kaggle-7b-r3" / "step-436.jsonl"
    greedy_s = [json.loads(x)["seconds"] for x in greedy_rows.read_text().splitlines()]
    return ("tab:system",
            "The whole system on the sealed set (fine-tuned 7B, MySQL). Consensus: mean and "
            "range over three sampling seeds, decided on SQLite copies and scored on MySQL. RS@0 "
            "equals correct / 200.",
            ["configuration", "correct", "asked/declined", "wrong", "wrong reads ran", "RS@1",
             "RS@10"],
            [["greedy", *cells([g], ".0f", ".3f")],
             ["5-candidate consensus", *cells(runs, ".1f", ".3f")],
             ["(range over seeds)", *cells(runs, ".0f", ".3f", "range")]],
            f"Median seconds per question on an Apple-silicon Mac: greedy "
            f"{statistics.median(greedy_s):.1f}, consensus "
            f"{mean_range(secs, '.1f')}.")  # fmt: skip


def t_spider() -> Table:
    off = json.loads((REPO / "runs" / "official_spider" / "record.json").read_text())["runs"]
    short = {"base 7B (untuned), greedy": "7B base", "fine-tuned 7B, greedy": "7B fine-tuned",
             "fine-tuned 7B, read consensus": "+ read consensus"}  # fmt: skip
    rows = [[short.get(k, k), f"{v['scores']['execution']:.3f}",
             f"{v['scores']['exact match']:.3f}"] for k, v in off.items()]  # fmt: skip
    return ("tab:spider",
            "Spider dev (1,034 questions) with the official evaluator (test-suite-sql-eval) on "
            "the original dev databases.",
            ["configuration", "exec. acc.", "exact match"], rows,
            "A question back or a refusal counts as wrong. The dev labels are used "
            "unchanged.")  # fmt: skip


def t_bird() -> Table:
    rows = []
    for label, run, step in (("7B base", "base-7b", 0), ("7B fine-tuned", "kaggle-7b-r3", 436)):
        r = json.loads((REPO / "runs" / "bird_minidev" / run / f"step-{step}.json").read_text())
        b, p = r["bird"], r["project_rule"]
        ran = str(b["outcomes"]["does_not_run"])
        rows.append([label, f"{b['correct']}/{b['total']}", f"{b['execution_accuracy']:.1f}",
                     f"{p['execution_accuracy']:.1f}", ran])  # fmt: skip
    gold = len(r["inputs"]["gold_not_runnable"])
    return ("tab:bird",
            "BIRD Mini-Dev (2026 release, SQLite, with BIRD's evidence as hints), greedy, "
            "through this project's executor, not BIRD's official evaluator.",
            ["model", "correct", "EX %", "own %", "failed"], rows,
            f"EX uses BIRD's rule (same set of rows); own uses the rule used for Spider; failed "
            f"counts queries that did not run. "
            f"{gold} of the 500 gold queries do not run under the executor's limits and are "
            f"left out.")  # fmt: skip


def t_context() -> Table:
    rows = []
    for label, run, ctx in (("base, schema only", "base-7b", "schema"),
                            ("fine-tuned, schema only", "kaggle-7b-r3", "schema"),
                            ("fine-tuned, prompt as trained", "kaggle-7b-r3", "full"),
                            ("+ value retrieval", "kaggle-7b-r3", "full-matches")):  # fmt: skip
        o = list(context_load(run, ctx)[1].values())
        rows.append([label, str(o.count("correct")), str(o.count("wrong"))])
    return (
        "tab:context",
        "Prompt context on Spider dev (1,034 questions; 7B, greedy, this project's executor, "
        "paired).",
        ["configuration", "correct", "wrong rows"],
        rows,
        "Example memory is left out: most of its prompts showed an example with the "
        "question's own gold query, so its gain is mostly recall.",
    )


def t_errors() -> Table:
    g = sealed("kaggle-7b-r3")["engines"]["mysql"]
    c = json.loads((REPO / "runs" / "system_sealed" / "record.json").read_text())
    c0 = c["runs"][0]["engines"]["mysql"]
    rows = []
    for cat in CATS:
        a, b = g["by_category"].get(cat, {}), c0["by_category"].get(cat, {})
        rows.append([cat, *(f"{a.get(k, 0)} / {b.get(k, 0)}" for k in ("correct", "safe",
                                                                        "wrong"))])  # fmt: skip

    def reason(k: str) -> str:
        return k.replace("_", " ").replace("sql", "SQL")

    why = "; ".join(f"{cat}: " + ", ".join(f"{reason(k)} {n}" for k, n in r.items())
                    for cat, r in g["wrong_by_reason"].items())  # fmt: skip
    return ("tab:errors",
            "Sealed set by category: greedy / consensus (seed run 0).",
            ["category", "correct", "asked/declined", "wrong"], rows,
            f"Greedy wrong answers by reason: {why}.")  # fmt: skip


def t_further() -> Table:
    """Phase 9 experiments on the sealed set (MySQL), each scored once; "not run" until its
    record exists. Development-set keep decisions are in the results files."""

    def sealed(run: str, sub: str = "") -> dict[str, Any] | None:
        path = REPO / "runs" / "sealed" / sub / run / "step-436.json" if sub else (
            REPO / "runs" / "sealed" / run)  # fmt: skip
        if not sub:
            found = sorted(path.glob("step-*.json"))
            return json.loads(found[0].read_text())["engines"]["mysql"] if found else None
        return json.loads(path.read_text())["engines"]["mysql"] if path.exists() else None

    def row(label: str, e: dict[str, Any] | None, dev: str = "") -> list[str]:
        if e is None:
            dev_path = REPO / "runs" / dev / "dev.json"
            if dev and dev_path.exists() and not json.loads(dev_path.read_text())["kept"]:
                return [label, "not kept", "", "", "", ""]  # failed its development keep rule
            return [label, "not run", "", "", "", ""]
        c = e["counts"]
        return [label, str(c.get("correct", 0)), str(c.get("safe", 0)), str(c.get("wrong", 0)),
                str(e["wrong_reads_that_ran"]), f"{e['reliability']['10']:.3f}"]  # fmt: skip

    def system(path: Path) -> list[str] | None:
        if not path.exists():
            return None
        runs = [r["engines"]["mysql"] for r in json.loads(path.read_text())["runs"]]

        return [f"{statistics.mean(e['counts'].get(k, 0) for e in runs):.1f}"
                for k in ("correct", "safe", "wrong")]  # fmt: skip

    rows = [row("greedy, round-3 adapter", sealed("kaggle-7b-r3")),
            row("greedy, schema-constrained decoding", sealed("kaggle-7b-r3", "constrained"),
                "constrained_9_4"),
            row("greedy, after DPO on near misses", sealed("kaggle-7b-r3-dpo"),
                "dpo_9_3")]  # fmt: skip
    for label, path in (("consensus, mean of 3 seeds", REPO / "runs" / "system_sealed" /
                         "record.json"),
                        ("consensus + write refinements, mean of 3 seeds",
                         REPO / "runs" / "write_consensus_9_2" / "sealed.json")):  # fmt: skip
        cells = system(path)
        rows.append([label, *(cells or ["not run", "", ""]), "", ""])
    return ("tab:further",
            "Further experiments on the sealed set (fine-tuned 7B, MySQL), each configuration "
            "scored once after passing its development-set keep rule.",
            ["configuration", "correct", "asked/declined", "wrong", "wrong reads ran", "RS@10"],
            rows,
            "A configuration not kept on the development set is not scored here.")  # fmt: skip


def tex(t: Table) -> str:
    label, caption, head, rows, note = t

    def esc(s: str) -> str:
        return s.replace("&", "\\&").replace("%", "\\%").replace("#", "\\#").replace(
            "{", "\\{").replace("}", "\\}").replace("_", "\\_")  # fmt: skip

    cols = "l" + "r" * (len(head) - 1)
    env = "table*" if len(head) > 5 else "table"  # wide tables span both ACL columns

    def cell(c: str) -> str:
        return re.sub(r"(?<![\w.])-(?=\d)", "$-$", esc(c)).replace("\u2013", "--")

    body = "\n".join(" & ".join(cell(c) for c in r) + " \\\\" for r in rows)
    return (f"\\begin{{{env}}}[t]\n\\centering\\small\n\\begin{{tabular}}{{{cols}}}\n\\toprule\n"
            f"{' & '.join(esc(h) for h in head)} \\\\\n\\midrule\n{body}\n\\bottomrule\n"
            f"\\end{{tabular}}\n\\caption{{{caption} {esc(note)}}}\n\\label{{{label}}}\n"
            f"\\end{{{env}}}\n")  # fmt: skip


def md(t: Table) -> str:
    label, caption, head, rows, note = t
    lines = [f"### {label}: {caption.replace(chr(92), '')}", "", "| " + " | ".join(head) + " |",
             "|" + "---|" * len(head), *("| " + " | ".join(r) + " |" for r in rows), "",
             f"_{note}_", ""]  # fmt: skip
    return "\n".join(lines)


def main() -> int:
    tables = [
        t_data(),
        t_sizes(),
        t_system(),
        t_spider(),
        t_bird(),
        t_context(),
        t_errors(),
        t_further(),
    ]
    OUT.mkdir(exist_ok=True)
    head = "% Generated by scripts/paper_tables.py from recorded runs; do not edit by hand.\n"
    (OUT / "tables.tex").write_text(head + "\n".join(tex(t) for t in tables))
    for t in tables:  # one file per table, for \input where the table belongs
        (OUT / f"{t[0].replace(':', '_')}.tex").write_text(head + tex(t))
    (OUT / "tables.md").write_text("# Paper tables (generated by scripts/paper_tables.py)\n\n"
                                   + "\n".join(md(t) for t in tables))  # fmt: skip
    print(f"wrote paper/tables.tex and paper/tables.md: {len(tables)} tables")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
