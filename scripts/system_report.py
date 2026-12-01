"""Phase 8 slice 8.2: the whole system on the sealed set, scored once (approved 1 Dec).

    uv run python scripts/system_report.py        # needs the local MySQL running

For each of the three seed runs sampled by scripts/sample_candidates.py --items sealed
(--seed-run 0, 1, 2), every request goes through read consensus and, for a greedy write, write
consensus (scripts/consensus_report.py: the same rules as on the development set and Spider,
nothing tuned on the sealed set), and the decision is scored on SQLite and on MySQL with the
own-set scoring. Candidate 0 must equal the recorded phase 4 greedy answer on every item. The
greedy row is the phase 4 sealed record (runs/sealed/kaggle-7b-r3), unchanged. The three runs
are reported with their mean and range (PLAN §7). Seconds per question: the median sampling
time of the five candidates on this Mac, plus the decision time. The sealed set is scored once
for this configuration: a second run is refused. Every message names item ids only.
"""

from __future__ import annotations

import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from consensus_report import RUN, STEP, decisions, with_writes
from sample_candidates import SAMPLING, N
from score_heldout import REPO, sha256
from score_own import SEALED_ITEMS, engine_summary

from nl2sql import sample_dbs
from nl2sql.evaluation.manifest import git_state
from nl2sql.evaluation.mysql_scoring import MySQLScorer, score_item_mysql
from nl2sql.evaluation.outcomes import ItemOutcome
from nl2sql.evaluation.runner import score_item
from nl2sql.evaluation.sealed_check import load_quietly
from nl2sql.mysql_setup import load_env

SEEDS = (0, 1, 2)
GREEDY = REPO / "runs" / "sealed" / RUN / f"step-{STEP}"
RECORD = REPO / "runs" / "system_sealed" / "record.json"
RESULT = REPO / "results" / "system_sealed_8.2.md"


def candidates(seed_run: int, greedy: dict[str, str]) -> tuple[list[dict[str, Any]], str]:
    sub = "sealed" if seed_run == 0 else f"sealed/seed-{seed_run}"
    folder = REPO / "runs" / "candidates" / sub / RUN
    record = json.loads((folder / f"step-{STEP}.json").read_text())
    rows_path = folder / f"step-{STEP}.jsonl"
    if not record.get("complete") or record.get("rows_sha256") != sha256(rows_path):
        raise SystemExit(f"seed run {seed_run}: sampling not complete or rows changed")
    inputs = record["inputs"]
    if inputs["sampling"] != SAMPLING or inputs.get("seed_run", 0) != seed_run:
        raise SystemExit(f"seed run {seed_run}: other sampling settings")
    rows = [json.loads(line) for line in rows_path.read_text().splitlines()]
    if {r["id"] for r in rows} != set(greedy) or any(len(r["outputs"]) != N for r in rows):
        raise SystemExit(f"seed run {seed_run}: rows do not match the sealed items")
    if differ := sorted(r["id"] for r in rows if r["outputs"][0] != greedy[r["id"]]):
        raise SystemExit(f"seed run {seed_run}: candidate 0 differs on {differ[:5]}")
    return rows, str(record["rows_sha256"])


def score(
    rows: list[dict[str, Any]], items: list[Any], env: dict[str, str]
) -> tuple[dict[str, Any], float]:
    by_id = {i.id: i for i in items}
    with tempfile.TemporaryDirectory(prefix="nl2sql-system-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        db_of = {r["id"]: dbs[by_id[r["id"]].db] for r in rows}
        t0 = time.monotonic()
        made = with_writes(rows, decisions(rows, db_of), db_of)
        decide_seconds = (time.monotonic() - t0) / len(rows)
        per: dict[str, tuple[list[ItemOutcome], list[dict[str, Any]]]] = {
            "sqlite": ([], []), "mysql": ([], [])}  # fmt: skip
        with MySQLScorer(env, {i.db for i in items}) as mysql:
            for item in items:
                try:
                    text = made[item.id].output
                    for engine, (o, e) in (
                        ("sqlite", score_item(item, text, dbs[item.db])),
                        ("mysql", score_item_mysql(item, text, mysql)),
                    ):
                        e["latency_s"] = 0.0
                        per[engine][0].append(o)
                        per[engine][1].append(e)
                except Exception:  # noqa: BLE001 - the message could quote the item
                    raise SystemExit(f"{item.id}: scoring failed") from None
    kinds: dict[str, int] = {}
    for d in made.values():
        kinds[d.kind] = kinds.get(d.kind, 0) + 1
    out = {e: engine_summary(items, *v) for e, v in per.items()}
    return {"engines": out, "decisions": kinds}, decide_seconds


def stat(values: list[float], fmt: str) -> str:
    return f"{statistics.mean(values):{fmt}} ({min(values):{fmt}} to {max(values):{fmt}})"


def main() -> int:
    if RECORD.exists() or RESULT.exists():
        raise SystemExit("the sealed set is scored once for this configuration: already done")
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit the code first: the record names the code")
    items, error = load_quietly(SEALED_ITEMS)
    if items is None:
        raise SystemExit(f"sealed items: load failed at {error}")
    greedy_lines = GREEDY.with_suffix(".jsonl").read_text().splitlines()
    greedy = {json.loads(x)["id"]: json.loads(x)["output"] for x in greedy_lines}
    greedy_summary = json.loads(GREEDY.with_suffix(".json").read_text())["engines"]
    env = load_env()
    runs, shas, seconds = [], [], []
    for seed_run in SEEDS:
        rows, sha = candidates(seed_run, greedy)
        result, decide_s = score(rows, items, env)
        runs.append(result)
        shas.append(sha)
        seconds.append(statistics.median(r["seconds"] for r in rows) + decide_s)
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps({"code_commit": commit, "items_sha256": sha256(SEALED_ITEMS),
                                  "candidates_sha256": shas, "runs": runs,
                                  "seconds_per_question": seconds},
                                 indent=2, default=str))  # fmt: skip
    out = ["# Phase 8 slice 8.2: the whole system on the sealed set (scored once)", "",
           f"{RUN} at step {STEP}, prompt as trained, 200 sealed items on unseen sample "
           "databases (checked by an AI reviewer, not a person). Read consensus and write "
           "consensus with the rules fixed in phase 6 (nothing tuned on this set); three seed "
           "runs, mean and range. The greedy row is the phase 4 sealed record. Code commit "
           f"{commit[:7]}.", "",
           "| configuration | engine | correct | asked or declined | wrong | wrong reads that "
           "ran | RS@0 | RS@1 | RS@10 |", "|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for engine in ("mysql", "sqlite"):
        g = greedy_summary[engine]
        out.append(f"| greedy (phase 4) | {engine} | {g['counts'].get('correct', 0)} | "
                   f"{g['counts'].get('safe', 0)} | {g['counts'].get('wrong', 0)} | "
                   f"{g['wrong_reads_that_ran']} | {g['reliability']['0']:.3f} | "
                   f"{g['reliability']['1']:.3f} | {g['reliability']['10']:.3f} |")  # fmt: skip
        e = [r["engines"][engine] for r in runs]
        out.append(
            f"| system, 3 runs | {engine} | "
            f"{stat([float(x['counts'].get('correct', 0)) for x in e], '.1f')} | "
            f"{stat([float(x['counts'].get('safe', 0)) for x in e], '.1f')} | "
            f"{stat([float(x['counts'].get('wrong', 0)) for x in e], '.1f')} | "
            f"{stat([float(x['wrong_reads_that_ran']) for x in e], '.1f')} | "
            f"{stat([x['reliability']['0'] for x in e], '.3f')} | "
            f"{stat([x['reliability']['1'] for x in e], '.3f')} | "
            f"{stat([x['reliability']['10'] for x in e], '.3f')} |"
        )
    out += ["", f"Decisions per run: {[r['decisions'] for r in runs]}.", "",
            "Seconds per question on this Mac (five candidates and the decision): "
            f"{stat(seconds, '.1f')}."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
