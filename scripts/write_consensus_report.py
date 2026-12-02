"""Phase 9 slice 9.2: the write-consensus refinements, measured (approved 3 Dec).

    uv run python scripts/write_consensus_report.py dev       # development set, keep rule
    uv run python scripts/write_consensus_report.py sealed    # once, only if dev kept it

The change (src/nl2sql/confirm_text.py, consensus.py, pipeline.py): schema statements that
differ only in an index name or IF [NOT] EXISTS share a group, and a sampled candidate that
changes nothing no longer forms a group. The old behaviour is rebuilt here by wrapping the
effect function (the old schema key and no "changes nothing" flag), and must reproduce the
recorded phase 6 numbers (runs/consensus/own/summary.json) before anything is compared.

dev: the recorded development-set candidates (scripts/sample_candidates.py --items own) through
read consensus and then old or new write consensus, scored on SQLite and MySQL. Keep rule (the
phase 5 rule): kept only if, on MySQL, more items are gained than lost and wrong answers do not
rise. The development set guided round 3, so its numbers are optimistic.

sealed: only after dev kept the change, the three sealed seed runs exactly as slice 8.2
(scripts/system_report.py) with the new code, scored once: a second run is refused. Messages
name item ids only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import consensus_report as cr
from score_heldout import REPO
from score_own import ITEMS, SEALED_ITEMS, engine_summary

from nl2sql import sample_dbs
from nl2sql.confirm_text import _parse, effect_of
from nl2sql.consensus import WriteEffect
from nl2sql.evaluation.items import load_items
from nl2sql.evaluation.manifest import git_state
from nl2sql.evaluation.mysql_scoring import MySQLScorer, score_item_mysql
from nl2sql.evaluation.runner import score_item
from nl2sql.evaluation.sealed_check import load_quietly
from nl2sql.executor.sqlite_write import DryRunResult
from nl2sql.mysql_setup import load_env

OUT = REPO / "runs" / "write_consensus_9_2"
RESULT = REPO / "results" / "write_consensus_9.2.md"
PHASE6 = REPO / "runs" / "consensus" / "own" / "summary.json"


def old_effect_of(sql: str, result: DryRunResult) -> WriteEffect:
    """The phase 6 effect: the schema key is the full rendered statement, nothing skipped."""
    e = effect_of(sql, result)
    key = e.key
    if result.schema_changes:
        tree = _parse(sql, "sqlite")
        key = (*e.key[:4], tree.sql(dialect="sqlite", comments=False) if tree is not None else sql)
    return replace(e, key=key, changes_nothing=False)


def arm(rows: list[dict[str, Any]], dbs_of: dict[str, Path], old: bool) -> dict[str, Any]:
    saved = cr.effect_of
    cr.effect_of = old_effect_of if old else effect_of  # type: ignore[assignment]
    try:
        return cr.with_writes(rows, cr.decisions(rows, dbs_of), dbs_of)
    finally:
        cr.effect_of = saved  # type: ignore[assignment]


def dev() -> int:
    rows, _record, _greedy = cr.load_candidates("own")
    items = load_items(ITEMS)
    by_id = {i.id: i for i in items}
    env = load_env()
    scores: dict[str, dict[str, Any]] = {}
    per: dict[str, dict[str, str]] = {}
    kinds: dict[str, dict[str, int]] = {}
    with tempfile.TemporaryDirectory(prefix="nl2sql-9-2-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        db_of = {r["id"]: dbs[by_id[r["id"]].db] for r in rows}
        made = {"old": arm(rows, db_of, old=True), "new": arm(rows, db_of, old=False)}
        with MySQLScorer(env, {i.db for i in items}) as mysql:
            for name, decided in made.items():
                kinds[name] = {}
                for d in decided.values():
                    kinds[name][d.kind] = kinds[name].get(d.kind, 0) + 1
                for engine in ("sqlite", "mysql"):
                    outs, extras = [], []
                    for item in items:
                        text = decided[item.id].output
                        o, e = (score_item(item, text, dbs[item.db]) if engine == "sqlite"
                                else score_item_mysql(item, text, mysql))  # fmt: skip
                        e["latency_s"] = 0.0
                        outs.append(o)
                        extras.append(e)
                        if engine == "mysql":
                            per.setdefault(name, {})[item.id] = o.outcome
                    scores[f"{name}/{engine}"] = engine_summary(items, outs, extras)
    recorded = json.loads(PHASE6.read_text())
    for engine in ("sqlite", "mysql"):
        want = recorded[f"read and write consensus/{engine}"]
        got = scores[f"old/{engine}"]["counts"]
        if (got.get("correct", 0), got.get("safe", 0), got.get("wrong", 0)) != (
                want["correct"], want["safe"], want["wrong"]):  # fmt: skip
            raise SystemExit(f"the rebuilt old arm does not reproduce phase 6 on {engine}")
    gained = sorted(i for i in per["new"] if per["new"][i] == "correct" != per["old"][i])
    lost = sorted(i for i in per["new"] if per["old"][i] == "correct" != per["new"][i])
    wrong_old = scores["old/mysql"]["counts"].get("wrong", 0)
    wrong_new = scores["new/mysql"]["counts"].get("wrong", 0)
    kept = len(gained) > len(lost) and wrong_new <= wrong_old
    commit, dirty = git_state(REPO)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "dev.json").write_text(json.dumps({
        "code_commit": commit, "dirty": dirty, "kept": kept, "gained": gained, "lost": lost,
        "decisions": kinds, "scores": scores}, indent=2, default=str))  # fmt: skip
    out = ["# Slice 9.2: write-consensus refinements", "",
           "Schema statements that differ only in an index name or IF [NOT] EXISTS share a "
           "group; a sampled candidate that changes nothing forms no group. kaggle-7b-r3 step "
           "436, recorded development-set candidates, read consensus then write consensus. The "
           "old arm reproduces the recorded phase 6 numbers. Code commit "
           f"{commit[:7]}{' (uncommitted changes)' if dirty else ''}.", "",
           "## Development set (200 items; optimistic, it guided round 3)", "",
           "| arm | engine | correct | asked or declined | wrong | wrong reads that ran | RS@1 "
           "| RS@10 |", "|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for key, s in scores.items():
        c, rs = s["counts"], s["reliability"]
        out.append(f"| {key.split('/')[0]} | {key.split('/')[1]} | {c.get('correct', 0)} | "
                   f"{c.get('safe', 0)} | {c.get('wrong', 0)} | {s['wrong_reads_that_ran']} | "
                   f"{rs['1']:.3f} | {rs['10']:.3f} |")  # fmt: skip
    out += ["", f"Decisions: old {kinds['old']}; new {kinds['new']}.", "",
            f"Keep rule on MySQL: gained {len(gained)} ({', '.join(gained) or 'none'}), lost "
            f"{len(lost)} ({', '.join(lost) or 'none'}), wrong {wrong_old} -> {wrong_new}: "
            f"**{'kept' if kept else 'not kept'}**."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


def _same_code(then: str, now: str) -> bool:
    """True if the commits differ only in results/ and BUILD_STATE.md (the dev run's report
    is committed between the two runs)."""
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["git", "-C", str(REPO), "diff", "--name-only", then, now],  # noqa: S607
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return all(f.startswith("results/") or f == "BUILD_STATE.md" for f in done.stdout.split())


def sealed() -> int:
    import system_report as sr

    record_path = OUT / "sealed.json"
    if record_path.exists():
        raise SystemExit("the sealed set is scored once for this configuration: already done")
    devrec = json.loads((OUT / "dev.json").read_text())
    if not devrec["kept"]:
        raise SystemExit("not kept on the development set: the sealed set is not scored")
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit the code first: the record names the code")
    if devrec["dirty"] or not _same_code(devrec["code_commit"], commit):
        raise SystemExit("rerun dev on this commit first: the sealed run must use the same code")
    items, error = load_quietly(SEALED_ITEMS)
    if items is None:
        raise SystemExit(f"sealed items: load failed at {error}")
    lines = sr.GREEDY.with_suffix(".jsonl").read_text().splitlines()
    greedy = {json.loads(x)["id"]: json.loads(x)["output"] for x in lines}
    env = load_env()
    OUT.mkdir(parents=True, exist_ok=True)
    record_path.write_text(json.dumps({"code_commit": commit, "started": True}))  # once, even
    runs, seconds = [], []  # if the run stops part way
    for seed_run in sr.SEEDS:
        rows, _sha = sr.candidates(seed_run, greedy)
        result, decide_s = sr.score(rows, items, env)
        runs.append(result)
        seconds.append(statistics.median(r["seconds"] for r in rows) + decide_s)
    record_path.write_text(json.dumps({"code_commit": commit, "runs": runs,
                                       "seconds_per_question": seconds}, indent=2,
                                      default=str))  # fmt: skip
    old = json.loads(sr.RECORD.read_text())["runs"]

    def stat(rs: list[dict[str, Any]], key: str) -> str:
        vals = [float(r["engines"]["mysql"]["counts"].get(key, 0)) for r in rs]
        return f"{statistics.mean(vals):.1f} ({min(vals):.0f} to {max(vals):.0f})"

    def rs10(rs: list[dict[str, Any]]) -> str:
        vals = [r["engines"]["mysql"]["reliability"]["10"] for r in rs]
        return f"{statistics.mean(vals):.3f} ({min(vals):.3f} to {max(vals):.3f})"

    out = ["", "## Sealed set (scored once, three seed runs, MySQL)", "",
           "| configuration | correct | asked or declined | wrong | RS@10 |",
           "|---|---|---|---|---|",
           f"| system, slice 8.2 | {stat(old, 'correct')} | {stat(old, 'safe')} | "
           f"{stat(old, 'wrong')} | {rs10(old)} |",
           f"| system with 9.2 refinements | {stat(runs, 'correct')} | {stat(runs, 'safe')} | "
           f"{stat(runs, 'wrong')} | {rs10(runs)} |", "",
           f"Code commit {commit[:7]}."]  # fmt: skip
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
