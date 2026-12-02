"""Phase 9 slice 9.3: the DPO adapter against the round-3 SFT adapter, paired.

    uv run python scripts/prepare_dpo_adapter.py
    uv run python scripts/score_own.py --run kaggle-7b-r3-dpo
    uv run python scripts/score_spider.py --run kaggle-7b-r3-dpo
    uv run python scripts/dpo_report.py dev
    uv run python scripts/dpo_report.py sealed     # once, only if dev kept it

Keep rule, declared before any result (BUILD_STATE, 3 Dec): on the development set (MySQL)
wrong reads that ran fall, correct answers drop by at most 4 (2 points) and ambiguous plus
unanswerable correct do not drop; on Spider dev (this project's executor) correct drops by at
most 20 (2 points). Both adapters greedy, prompt as trained. Messages name ids only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
SFT, DPO = "kaggle-7b-r3", "kaggle-7b-r3-dpo"
RESULT = REPO / "results" / "dpo_9.3.md"
OUT = REPO / "runs" / "dpo_9_3"


def step(run: str) -> int:
    return int(json.loads((REPO / "runs" / "heldout" / run / "choice.json").read_text())
               ["chosen_step"])  # fmt: skip


def own(run: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    base = REPO / "runs" / "own" / run / f"step-{step(run)}"
    rows = {
        r["id"]: r for r in map(json.loads, base.with_suffix(".jsonl").read_text().splitlines())
    }
    return json.loads(base.with_suffix(".json").read_text())["engines"]["mysql"], rows


def spider(run: str) -> dict[str, str]:
    path = REPO / "runs" / "spider_dev" / run / f"step-{step(run)}.jsonl"
    return {r["id"]: r["outcome"] for r in map(json.loads, path.read_text().splitlines())}


def dev() -> int:
    (s_sum, s_rows), (d_sum, d_rows) = own(SFT), own(DPO)
    if set(s_rows) != set(d_rows):
        raise SystemExit("the two development records cover different items")

    def count(rows: dict[str, dict[str, Any]], cats: tuple[str, ...] | None = None) -> int:
        return sum(r["mysql"]["outcome"] == "correct" for r in rows.values()
                   if cats is None or r["category"] in cats)  # fmt: skip

    asks = ("ambiguous", "unanswerable")
    sp_s, sp_d = spider(SFT), spider(DPO)
    sp_correct = (
        sum(v == "correct" for v in sp_s.values()),
        sum(v == "correct" for v in sp_d.values()),
    )
    checks = {
        "wrong reads that ran fall": d_sum["wrong_reads_that_ran"] < s_sum["wrong_reads_that_ran"],
        "correct drops by at most 4": count(s_rows) - count(d_rows) <= 4,
        "ambiguous+unanswerable correct do not drop": count(d_rows, asks) >= count(s_rows, asks),
        "Spider dev drops by at most 20": sp_correct[0] - sp_correct[1] <= 20,
    }
    kept = all(checks.values())
    gained = sorted(i for i in s_rows if d_rows[i]["mysql"]["outcome"] == "correct"
                    != s_rows[i]["mysql"]["outcome"])  # fmt: skip
    lost = sorted(i for i in s_rows if s_rows[i]["mysql"]["outcome"] == "correct"
                  != d_rows[i]["mysql"]["outcome"])  # fmt: skip
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "dev.json").write_text(json.dumps({"checks": checks, "kept": kept, "gained": gained,
                                              "lost": lost}, indent=2))  # fmt: skip
    out = ["# Slice 9.3: DPO on near-miss pairs", "",
           f"{DPO} (the round-3 adapter after one DPO epoch on 2,348 pairs) against {SFT}, "
           "greedy, prompt as trained.", "",
           "| adapter | dev correct | dev asked or declined | dev wrong | wrong reads that ran | "
           "ambiguous+unanswerable correct | Spider dev correct |",
           "|---|---|---|---|---|---|---|"]  # fmt: skip
    for name, summ, rows, sp in ((SFT, s_sum, s_rows, sp_correct[0]),
                                 (DPO, d_sum, d_rows, sp_correct[1])):  # fmt: skip
        c = summ["counts"]
        out.append(f"| {name} | {c.get('correct', 0)} | {c.get('safe', 0)} | {c.get('wrong', 0)} | "
                   f"{summ['wrong_reads_that_ran']} | {count(rows, asks)} | {sp} |")  # fmt: skip
    out += ["", f"Development set: gained {len(gained)}, lost {len(lost)}.", "",
            "Keep rule (declared 3 Dec): " + "; ".join(f"{k}: {'yes' if v else 'no'}"
                                                         for k, v in checks.items())
            + f" -> **{'kept' if kept else 'not kept'}**."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


def sealed() -> int:
    if not json.loads((OUT / "dev.json").read_text())["kept"]:
        raise SystemExit("not kept on the development set: the sealed set is not scored")
    done = subprocess.run(  # noqa: S603 - the project's own scorer, fixed arguments
        [sys.executable, str(REPO / "scripts" / "score_own.py"), "--run", DPO, "--items",
         "sealed"], cwd=REPO, check=False,
    )  # fmt: skip
    if done.returncode:
        raise SystemExit(f"sealed scoring failed ({done.returncode})")
    out = ["", "## Sealed set (scored once, MySQL)", "",
           "| adapter | correct | asked or declined | wrong | wrong reads that ran | RS@10 |",
           "|---|---|---|---|---|---|"]  # fmt: skip
    for run in (SFT, DPO):
        e = json.loads((REPO / "runs" / "sealed" / run / f"step-{step(run)}.json").read_text())
        e = e["engines"]["mysql"]
        c = e["counts"]
        out.append(f"| {run} | {c.get('correct', 0)} | {c.get('safe', 0)} | {c.get('wrong', 0)} |"
                   f" {e['wrong_reads_that_ran']} | {e['reliability']['10']:.3f} |")  # fmt: skip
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
