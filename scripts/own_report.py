"""Build results/own_set_4.6.md from the own-test-set records (phase 4 slice 4.6; PLAN.md §8).

Every number comes from runs/own/<run>/step-<N>.json and .jsonl, written by
scripts/score_own.py. The report lists each record's inputs (items hash, adapter hash, code
commit, versions) so it can be regenerated and checked, and refuses a record that does not
cover all 200 items, was made from uncommitted code or found a leak.
Paired comparisons use an exact two-sided McNemar test on the items one model gets right and
the other wrong. Usage: uv run python scripts/own_report.py

`--items sealed` (slice 4.12) reads runs/sealed/<run>/ instead and writes
results/sealed_4.12.md, adding the phase 4 exit check (PLAN.md §8, nl2sql.evaluation.exit_check)
for the pairs in EXIT_PAIRS, which were fixed before any model saw the sealed set.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from nl2sql.evaluation.exit_check import judge

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_spider import chosen_step  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
OWN = REPO / "runs" / "own"
OUT = REPO / "results" / "own_set_4.6.md"
SEALED = REPO / "runs" / "sealed"
SEALED_OUT = REPO / "results" / "sealed_4.12.md"
SPIDER = REPO / "runs" / "spider_dev"
ORDER = ("base-1.5b", "mlx-1.5b-lr1e-04", "mlx-1.5b-r3-lr1e-04",
         "kaggle-1.5b", "base-3b", "mlx-3b", "mlx-3b-r2",
         "mlx-3b-r3", "base-7b", "kaggle-7b", "kaggle-7b-r3")  # fmt: skip
# mlx-3b-r2: the 3B retrained on round-2 data step 1 (slice 4.7); its pairs are with the base
# and with the round-1 3B; mlx-3b-r3 (slice 4.8, own reads added) is paired with mlx-3b-r2;
# mlx-1.5b-r3-lr1e-04 (slice 4.10, round-3 data) with the round-1 1.5B; kaggle-7b-r3 (Kaggle
# run on round-3 data, 30 Nov) with the base and the round-1 7B
PAIRS = (("base-1.5b", "mlx-1.5b-lr1e-04"), ("base-1.5b", "kaggle-1.5b"),
         ("base-3b", "mlx-3b"), ("base-3b", "mlx-3b-r2"), ("mlx-3b", "mlx-3b-r2"),
         ("mlx-3b-r2", "mlx-3b-r3"), ("mlx-1.5b-lr1e-04", "mlx-1.5b-r3-lr1e-04"),
         ("base-7b", "kaggle-7b"), ("base-7b", "kaggle-7b-r3"),
         ("kaggle-7b", "kaggle-7b-r3"))  # fmt: skip
CATS = ("read", "write", "ambiguous", "unanswerable")
# Phase 4 exit check on the sealed set (slice 4.12), fixed 30 Nov before any model saw it:
# per size, the untuned base against the round-3 model (the final training data); the 7B
# needs writes only "not worse" (PLAN §8, changed 21 Nov). Round-1 models are reported
# beside them, not judged.
EXIT_PAIRS = (("base-1.5b", "mlx-1.5b-r3-lr1e-04", False), ("base-3b", "mlx-3b-r3", False),
              ("base-7b", "kaggle-7b-r3", True))  # fmt: skip


def load(run: str, root: Path = OWN) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    found = sorted((root / run).glob("step-*.json"))
    if len(found) != 1:
        raise SystemExit(f"{run}: expected one record in {root / run}, found {len(found)}")
    (record,) = found
    s = json.loads(record.read_text())
    if root == SEALED:
        i = s["inputs"]
        if i["items"] != "eval/items/sealed_v1.jsonl" or not i.get("sealed_dbs_sha256"):
            raise SystemExit(f"{record}: not a sealed-set record")
        if s["step"] != chosen_step(run):
            raise SystemExit(f"{record}: step {s['step']} is not the chosen step")
    if s["inputs"]["n_items"] != 200 or s["inputs"]["code_dirty"]:
        raise SystemExit(f"{record}: not a full run on committed code")
    if s["inputs"]["leak_check"]["leaks"]:
        raise SystemExit(f"{record}: the leak check found leaks")
    lines = record.with_suffix(".jsonl").read_text().splitlines()
    return s, {r["id"]: r for r in map(json.loads, lines)}


def mcnemar(gained: int, lost: int) -> float:
    n, k = gained + lost, min(gained, lost)
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def spider(run: str) -> str:
    found = sorted((SPIDER / run).glob("step-*.json"))
    return str(json.loads(found[0].read_text())["execution_accuracy"]) if found else "-"


def spider_correct(run: str) -> int:
    """Spider dev questions answered correctly at the run's chosen step (the step its sealed
    record was scored at); refuses a missing, partial or dirty record."""
    record = SPIDER / run / f"step-{chosen_step(run)}.json"
    if not record.exists():
        raise SystemExit(f"{run}: no Spider dev record at the chosen step ({record})")
    s = json.loads(record.read_text())
    if s["total"] != 1034 or not s["dbs_verified"] or s["inputs"]["code_dirty"]:
        raise SystemExit(f"{record}: not a full, verified Spider dev run on committed code")
    return int(s["correct"])


def wrong_share(e: dict[str, Any]) -> str:
    """Wrong-row reads among reads whose query ran (PLAN §8 judges the count; user, 30 Nov:
    keep the literal count, report the share beside it)."""
    ran = e["by_category"].get("read", {}).get("correct", 0) + e["wrong_reads_that_ran"]
    return f"{e['wrong_reads_that_ran']}/{ran}" if ran else "0/0"


def exit_section(data: dict[str, Any]) -> list[str]:
    out = ["## Phase 4 exit check (PLAN §8), MySQL", "",
           "Fixed before any model saw the sealed set (EXIT_PAIRS, "
           "nl2sql.evaluation.exit_check). Each cell: base -> tuned. Three-action counts "
           "items scored correct only (asked on ambiguous, declined on unanswerable).", "",
           "| pair | writes | three-action (asked + declined) | wrong reads that ran | "
           "Spider dev correct /1034 | result | wrong-row share of reads that ran (not judged) |",
           "|---|---|---|---|---|---|---|"]  # fmt: skip
    for base, tuned, not_worse in EXIT_PAIRS:
        check = judge(data[base][0]["engines"]["mysql"], data[tuned][0]["engines"]["mysql"],
                      spider_base=spider_correct(base), spider_tuned=spider_correct(tuned),
                      writes_not_worse=not_worse)  # fmt: skip
        cells = [f"{c.base:g} -> {c.tuned:g} ({c.rule}: {'pass' if c.passed else 'FAIL'})"
                 for c in check.criteria]  # fmt: skip
        verdict = "PASS" if check.passed else "FAIL"
        share = " -> ".join(wrong_share(data[r][0]["engines"]["mysql"]) for r in (base, tuned))
        out.append(f"| {base} -> {tuned} | " + " | ".join(cells) + f" | {verdict} | {share} |")
    return [*out, ""]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", choices=["dev", "sealed"], default="dev")
    sealed = parser.parse_args().items == "sealed"
    data = {r: load(r, SEALED if sealed else OWN) for r in ORDER}
    out = [
        "# Sealed test set: final scoring (slice 4.12)", "",
        "200 items on 3 new sample databases never used before (eval/items/sealed_v1.jsonl: "
        "90 reads, 50 writes, 30 ambiguous, 30 unanswerable), drafted by a fresh agent from "
        "PLAN §7 and reviewed by a second fresh agent; checked by AI agents, not by a person "
        "(PLAN §7). Each model scored once, before anyone read the items. One greedy answer "
        "per item, prompt-v2, MLX 4-bit, scored on MySQL (the answer transpiled from SQLite "
        "with sqlglot, run only through the MySQL executor) and on SQLite.", "",
    ] if sealed else [
        "# Own test set: base against fine-tuned (slice 4.6)", "",
        "200 items on 3 unseen sample databases (eval/items/own_v1.jsonl: 90 reads, 50 writes, "
        "30 ambiguous, 30 unanswerable). Every item was reviewed by an independent AI agent and "
        "every gold runs through the executor; none was checked by the user (PLAN §7, changed "
        "20 Nov). One greedy answer per item, prompt-v2 (as in training, no hints), MLX 4-bit, "
        "scored on MySQL (the answer transpiled from SQLite with sqlglot, run only through the "
        "MySQL executor) and on SQLite. A repeat of base-1.5b gave the same 200 outputs.", "",
    ]  # fmt: skip
    for engine in ("mysql", "sqlite"):
        out += [f"## Correct per category, {engine}", "",
                "| model | read /90 | write /50 | ambiguous /30 | unanswerable /30 | "
                "reads+writes /140 | wrong reads that ran | contract | Spider dev EX % |",
                "|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
        for run in ORDER:
            e = data[run][0]["engines"][engine]
            c = " | ".join(str(e["by_category"].get(k, {}).get("correct", 0)) for k in CATS)
            out.append(f"| {run} | {c} | {e['reads_plus_writes_correct']} | "
                       f"{e['wrong_reads_that_ran']} | {e['contract_adherence']:.2f} | "
                       f"{spider(run)} |")  # fmt: skip
        out.append("")
    if sealed:
        out += exit_section(data)
    out += ["## Paired on MySQL: items gained / lost by fine-tuning (exact McNemar p)", "",
            "| pair | " + " | ".join(CATS) + " |", "|---|" + "---|" * len(CATS)]  # fmt: skip
    for base, tuned in PAIRS:
        a, b = data[base][1], data[tuned][1]
        cells = []
        for cat in CATS:
            ids = [i for i in a if a[i]["category"] == cat]
            ok_a = {i for i in ids if a[i]["mysql"]["outcome"] == "correct"}
            ok_b = {i for i in ids if b[i]["mysql"]["outcome"] == "correct"}
            gained, lost = len(ok_b - ok_a), len(ok_a - ok_b)
            cells.append(f"+{gained} / -{lost} (p={mcnemar(gained, lost):.3f})")
        out.append(f"| {base} -> {tuned} | " + " | ".join(cells) + " |")
    out += ["", "## Inputs", "",
            "| run | step | items sha256 | adapter sha256 | commit | answers sha256 |",
            "|---|---|---|---|---|---|"]  # fmt: skip
    for run in ORDER:
        s = data[run][0]
        i = s["inputs"]
        out.append(f"| {run} | {s['step']} | {i['items_sha256'][:12]} | "
                   f"{(i['adapter_sha256'] or 'none')[:12]} | {i['code_commit'][:9]} | "
                   f"{s['answers_sha256'][:12]} |")  # fmt: skip
    first = data[ORDER[0]][0]["inputs"]
    out += ["", f"Versions: {first['versions']}. Leak check: {first['leak_check']['checked']} "
            f"training and validation examples, {first['leak_check']['leaks']} leaks. Spider dev "
            "EX is from runs/spider_dev (this project's executor, not the official evaluator).",
            ""]  # fmt: skip
    target = SEALED_OUT if sealed else OUT
    target.write_text("\n".join(out))
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
