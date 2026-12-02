"""Phase 9 slice 9.4: schema-constrained decoding against plain greedy decoding, paired.

    uv run python scripts/constrained_report.py dev     # after the scorers' --constrained runs
    uv run python scripts/constrained_report.py sealed  # once, only if dev kept it

dev: kaggle-7b-r3 step 436, the development set (runs/own/...; MySQL outcomes) and Spider dev
(runs/spider_dev/...; this project's executor), plain greedy records against the --constrained
records. Keep rule, declared before any result (BUILD_STATE, 3 Dec): on the development set more
items gained than lost and wrong answers do not rise, and Spider dev drops by at most 2 points.
sealed: only if kept, runs `score_own.py --items sealed --constrained` (scored once; the scorer
refuses a second run) and compares it with the phase 4 sealed record. Messages name ids only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
RUN, STEP = "kaggle-7b-r3", 436
OWN = REPO / "runs" / "own"
SPIDER = REPO / "runs" / "spider_dev"
SEALED = REPO / "runs" / "sealed"
RESULT = REPO / "results" / "constrained_9.4.md"
OUT = REPO / "runs" / "constrained_9_4"


def rows(path: Path) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in map(json.loads, path.read_text().splitlines())}


def own_outcome(r: dict[str, Any]) -> str:
    return str(r["mysql"]["outcome"])


def compare(plain: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]],
            outcome: Any) -> dict[str, Any]:  # fmt: skip
    if set(plain) != set(new):
        raise SystemExit("the two records cover different items")
    count = {name: {k: sum(outcome(r) == k for r in recs.values())
                    for k in ("correct", "safe", "wrong")}
             for name, recs in (("plain", plain), ("constrained", new))}  # fmt: skip
    gained = sorted(i for i in plain if outcome(new[i]) == "correct" != outcome(plain[i]))
    lost = sorted(i for i in plain if outcome(plain[i]) == "correct" != outcome(new[i]))
    changed = sum(plain[i]["output"] != new[i]["output"] for i in plain)
    return {"counts": count, "gained": gained, "lost": lost, "answers_changed": changed}


def dev() -> int:
    own = compare(rows(OWN / RUN / f"step-{STEP}.jsonl"),
                  rows(OWN / "constrained" / RUN / f"step-{STEP}.jsonl"), own_outcome)  # fmt: skip

    def spider_outcome(r: dict[str, Any]) -> str:
        return "correct" if r["outcome"] == "correct" else "wrong"

    new_spider = rows(SPIDER / RUN / "constrained" / f"step-{STEP}.jsonl")
    sp = compare(rows(SPIDER / RUN / f"step-{STEP}.jsonl"), new_spider, spider_outcome)
    n_spider = sum(sp["counts"]["plain"].values())
    drop = (sp["counts"]["plain"]["correct"] - sp["counts"]["constrained"]["correct"]) / n_spider
    kept = (len(own["gained"]) > len(own["lost"])
            and own["counts"]["constrained"]["wrong"] <= own["counts"]["plain"]["wrong"]
            and drop * 100 <= 2.0)  # fmt: skip
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "dev.json").write_text(json.dumps({"own": own, "spider": sp, "kept": kept}, indent=2))
    out = ["# Slice 9.4: schema-constrained decoding", "",
           f"{RUN} step {STEP}, greedy, prompt as trained; the constraint keeps every word after "
           "SQL: to keywords, functions, the prompt's schema names, numbers, quoted text and "
           "aliases, and leaves CLARIFY/REFUSE open (src/nl2sql/constrained.py). It blocks none "
           "of the 1,034 Spider dev gold queries at any prefix.", "",
           "| set | decoding | correct | asked or declined | wrong | answers changed |",
           "|---|---|---|---|---|---|"]  # fmt: skip
    for label, res in (("development set (MySQL)", own), ("Spider dev", sp)):
        for name in ("plain", "constrained"):
            c = res["counts"][name]
            ch = res["answers_changed"] if name == "constrained" else ""
            out.append(f"| {label} | {name} | {c['correct']} | {c['safe']} | {c['wrong']} | {ch} |")
    gained = ", ".join(own["gained"]) or "none"
    out += ["", f"Development set: gained {len(own['gained'])} ({gained}),"
            f" lost {len(own['lost'])} ({', '.join(own['lost']) or 'none'}). Spider dev: gained "
            f"{len(sp['gained'])}, lost {len(sp['lost'])}, change {-drop * 100:+.1f} points.", "",
            f"Keep rule (declared 3 Dec): **{'kept' if kept else 'not kept'}**."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


def sealed() -> int:
    if not json.loads((OUT / "dev.json").read_text())["kept"]:
        raise SystemExit("not kept on the development set: the sealed set is not scored")
    done = subprocess.run(  # noqa: S603 - the project's own scorer, fixed arguments
        [sys.executable, str(REPO / "scripts" / "score_own.py"), "--run", RUN, "--items",
         "sealed", "--constrained"], cwd=REPO, check=False,
    )  # fmt: skip
    if done.returncode:
        raise SystemExit(f"sealed scoring failed ({done.returncode})")
    plain = json.loads((SEALED / RUN / f"step-{STEP}.json").read_text())["engines"]["mysql"]
    new = json.loads((SEALED / "constrained" / RUN / f"step-{STEP}.json").read_text())["engines"]
    new = new["mysql"]
    out = ["", "## Sealed set (scored once, MySQL)", "",
           "| decoding | correct | asked or declined | wrong | wrong reads that ran | RS@10 |",
           "|---|---|---|---|---|---|"]  # fmt: skip
    for name, e in (("plain (phase 4)", plain), ("constrained", new)):
        c = e["counts"]
        out.append(f"| {name} | {c.get('correct', 0)} | {c.get('safe', 0)} | {c.get('wrong', 0)}"
                   f" | {e['wrong_reads_that_ran']} | {e['reliability']['10']:.3f} |")  # fmt: skip
    with RESULT.open("a") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["dev", "sealed"])
    return dev() if parser.parse_args().mode == "dev" else sealed()


if __name__ == "__main__":
    raise SystemExit(main())
