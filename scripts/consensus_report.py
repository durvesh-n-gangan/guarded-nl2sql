"""Phase 6 slice 6.1 report: read consensus against the greedy answer.

    uv run python scripts/consensus_report.py --items own      # needs the local MySQL running
    uv run python scripts/consensus_report.py --items spider

Reads the candidates of scripts/sample_candidates.py and refuses unless: sampling is complete
with the settings in sample_candidates.SAMPLING; every row has N candidates; the adapter and
prompt version match the greedy run; and every candidate 0 equals the recorded greedy answer.
It applies nl2sql.consensus.decide (every candidate read runs through the SQLite executor with
a generous time limit, ``RUN_SECONDS``, so that a timeout is rare; any timeout makes the exit
check "not decidable", since a timeout depends on the machine) and scores the greedy answer and
the decision with the same current code:
- own: the 200 development items on SQLite and on MySQL (scripts/score_own.py's scoring). The
  decisions group SQLite results; the MySQL arm scores the chosen text transpiled. The
  development set guided round 3, so its numbers are optimistic;
- spider: execution accuracy on the 1,034 Spider dev questions, paired. The greedy answer is
  rescored and must match the recorded outcome; a question asked back counts as not correct
  (Spider questions are all answerable).
On the own set a third arm adds write consensus (slice 6.2): a request whose greedy answer is a
write goes through nl2sql.consensus.decide_write, each write candidate dry-run on SQLite (rolled
back; the sample database's triggers approved, as a user would at confirmation).
Exit check of phase 6 (approved 1 Dec): reliability at penalty 10 rises, and plain accuracy
drops by at most 2 points on Spider dev and on development-set reads; on the own set it is
judged on the whole system (read and write consensus), with the read-only arm shown beside it.
The script exits 2 when a part fails or cannot be decided.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from sample_candidates import SAMPLING, N
from score_heldout import REPO, sha256
from score_own import ITEMS, engine_summary
from score_spider import ROOT, SPIDER, chosen_step

from nl2sql import sample_dbs
from nl2sql.confirm_text import effect_of
from nl2sql.consensus import Decision, StatementKind, WriteEffect, decide, decide_write
from nl2sql.evaluation.ablation import compare
from nl2sql.evaluation.items import load_items
from nl2sql.evaluation.manifest import git_state
from nl2sql.evaluation.mysql_scoring import MySQLScorer, score_item_mysql
from nl2sql.evaluation.outcomes import ItemOutcome
from nl2sql.evaluation.runner import score_item
from nl2sql.executor.sqlite_read import ReadResult, run_read
from nl2sql.executor.sqlite_write import WriteRefused, dry_run
from nl2sql.gate import GateRejected, statement_kind
from nl2sql.mysql_setup import load_env
from nl2sql.train.heldout import score_answer
from nl2sql.train.spider_eval import load_spider_dev

RUN = "kaggle-7b-r3"
STEP = chosen_step(RUN)
CANDIDATES = REPO / "runs" / "candidates"
GREEDY = {"own": REPO / "runs" / "own" / RUN / f"step-{STEP}",
          "spider": REPO / "runs" / "spider_dev" / RUN / f"step-{STEP}"}  # fmt: skip
OUT = REPO / "runs" / "consensus"
RESULTS = REPO / "results"
MAX_DROP_POINTS = 2.0
RUN_SECONDS = 30.0  # per candidate query; the executor's default is 5 s


def classify(sql: str) -> StatementKind:
    """Read or write in either dialect the model might use; None if neither parses."""
    for dialect in ("sqlite", "mysql"):
        try:
            return "read" if statement_kind(sql, dialect=dialect) == "read" else "write"
        except GateRejected:
            continue
    return None


def load_candidates(items: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str]]:
    folder = CANDIDATES / items / RUN
    record = json.loads((folder / f"step-{STEP}.json").read_text())
    rows_path = folder / f"step-{STEP}.jsonl"
    if not record.get("complete") or record.get("rows_sha256") != sha256(rows_path):
        raise SystemExit(f"{folder}: sampling not complete or rows changed")
    if record["inputs"]["sampling"] != SAMPLING:
        raise SystemExit(f"{folder}: sampled with other settings than {SAMPLING}")
    greedy_record = json.loads(GREEDY[items].with_suffix(".json").read_text())["inputs"]
    for key in ("adapter_sha256", "prompt_version", "system_prompt_sha256"):
        if record["inputs"][key] != greedy_record[key]:
            raise SystemExit(f"{key} differs from the greedy run")
    rows = [json.loads(line) for line in rows_path.read_text().splitlines()]
    bad = [r["id"] for r in rows if len(r["outputs"]) != N or len(r["finish"]) != N]
    if bad:
        raise SystemExit(f"rows without {N} candidates: {bad[:5]}")
    lines = GREEDY[items].with_suffix(".jsonl").read_text().splitlines()
    greedy = {json.loads(line)["id"]: json.loads(line)["output"] for line in lines}
    ids = [r["id"] for r in rows]
    if len(ids) != len(set(ids)) or set(ids) != set(greedy):
        raise SystemExit("the candidate rows and the greedy record cover different items")
    differ = [r["id"] for r in rows if r["outputs"][0] != greedy[r["id"]]]
    if differ:
        raise SystemExit(f"candidate 0 differs from the greedy record on {len(differ)} items "
                         f"({differ[:5]}); not the same prompts or model")  # fmt: skip
    return rows, record, greedy


def decisions(rows: list[dict[str, Any]], db_of: dict[str, Path]) -> dict[str, Decision]:
    out = {}
    for r in rows:
        db = db_of[r["id"]]

        def run(sql: str, db: Path = db) -> ReadResult:
            return run_read(db, sql, timeout_s=RUN_SECONDS)

        out[r["id"]] = decide(r["outputs"], run, classify)
    return out


def triggers_of(db: Path) -> frozenset[str]:
    """Every trigger of a sample database, approved as a user would at confirmation (an
    evaluation harness only; the product shows each trigger to the user)."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("select name from sqlite_master where type = 'trigger'")
        return frozenset(str(r[0]) for r in rows)
    finally:
        con.close()


def with_writes(
    rows: list[dict[str, Any]], made: dict[str, Decision], db_of: dict[str, Path]
) -> dict[str, Decision]:
    """Slice 6.2: requests whose greedy candidate is a write go through write consensus,
    each write candidate dry-run on SQLite (rolled back)."""
    out = dict(made)
    for r in rows:
        if made[r["id"]].kind != "pass":
            continue
        db = db_of[r["id"]]
        approved = triggers_of(db)

        def dry(sql: str, db: Path = db, approved: frozenset[str] = approved) -> WriteEffect | str:
            try:
                result = dry_run(db, sql, approved_triggers=approved, timeout_s=RUN_SECONDS)
            except WriteRefused as exc:
                return "timeout" if "time limit" in str(exc) else "broken"
            return effect_of(sql, result)  # any other error: decide_write counts it as broken

        out[r["id"]] = decide_write(r["outputs"], dry, classify)
    return out


def health(rows: list[dict[str, Any]], made: dict[str, Decision]) -> tuple[list[str], int]:
    """Lines on what consensus could not use, and the number of timeouts."""
    finish = Counter(str(f) for r in rows for f in r["finish"])
    empty = sum(not o.strip() for r in rows for o in r["outputs"])
    votes: Counter[str] = Counter()
    for d in made.values():
        votes.update(d.votes)
    kinds: Counter[str] = Counter(d.kind for d in made.values())
    order = ("answer", "answer_with_note", "clarify", "refuse", "pass", "keep", "confirm")
    lines = [
        "Decisions: " + ", ".join(f"{k} {kinds.get(k, 0)}" for k in order) + ".",
        f"Candidate votes over all requests: {dict(sorted(votes.items()))}; finish reasons "
        f"{dict(sorted(finish.items()))}; empty outputs {empty}. Executor time limit per "
        f"candidate {RUN_SECONDS:g} s.",
    ]
    return lines, votes["timeout"]


def own(rows: list[dict[str, Any]], greedy: dict[str, str]) -> tuple[list[str], bool]:
    items = load_items(ITEMS)
    by_id = {i.id: i for i in items}
    n_reads = sum(i.category == "read" for i in items)
    env = load_env()
    with tempfile.TemporaryDirectory(prefix="nl2sql-cons-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        db_of = {r["id"]: dbs[by_id[r["id"]].db] for r in rows}
        made = decisions(rows, db_of)
        made_w = with_writes(rows, made, db_of)
        scored: dict[tuple[str, str], tuple[list[ItemOutcome], list[dict[str, Any]]]] = {}
        with MySQLScorer(env, {i.db for i in items}) as mysql:
            for item in items:
                arms = (("greedy", greedy[item.id]), ("read consensus", made[item.id].output),
                        ("read and write consensus", made_w[item.id].output))  # fmt: skip
                for arm, text in arms:
                    for engine, (o, e) in (
                        ("sqlite", score_item(item, text, dbs[item.db])),
                        ("mysql", score_item_mysql(item, text, mysql)),
                    ):
                        e["latency_s"] = 0.0  # not measured here (summarise_run needs it)
                        bucket = scored.setdefault((arm, engine), ([], []))
                        bucket[0].append(o)
                        bucket[1].append(e)
    summary = {k: engine_summary(items, *v) for k, v in scored.items()}
    _write(OUT / "own" / "decisions.jsonl", made_w)
    lines, timeouts = health(rows, made_w)
    out = [*lines, "",
           f"| arm | engine | correct | asked or declined | wrong | reads correct (of {n_reads}) "
           "| wrong reads that ran | transpile failed | RS@0 | RS@1 | RS@10 |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for (arm, engine), s in summary.items():
        c, rs = s["counts"], s["reliability"]
        out.append(f"| {arm} | {engine} | {c.get('correct', 0)} | {c.get('safe', 0)} | "
                   f"{c.get('wrong', 0)} | {s['by_category']['read'].get('correct', 0)} | "
                   f"{s['wrong_reads_that_ran']} | {s['transpile_failed']} | "
                   f"{rs['0']:.3f} | {rs['1']:.3f} | {rs['10']:.3f} |")  # fmt: skip
    by_cat: dict[str, Counter[str]] = {}
    for item in items:
        by_cat.setdefault(item.category, Counter())[made_w[item.id].kind] += 1
    out += ["", "Decisions by item category: " + "; ".join(
        f"{cat}: " + ", ".join(f"{k} {n}" for k, n in sorted(c.items()))
        for cat, c in sorted(by_cat.items())) + "."]  # fmt: skip
    writes = [i for i in items if made[i.id].kind == "pass"
              and made_w[i.id].kind in ("confirm", "clarify", "refuse")]  # fmt: skip
    refused = sum(made_w[i.id].kind == "refuse" for i in writes)
    g_out = dict(zip((i.id for i in items), scored[("greedy", "mysql")][0], strict=True))
    asked_wrong = sum(made_w[i.id].kind == "clarify" and g_out[i.id].outcome != "correct"
                      for i in writes)  # fmt: skip
    asked_right = sum(made_w[i.id].kind == "clarify" and g_out[i.id].outcome == "correct"
                      for i in writes)  # fmt: skip
    out += ["", f"Write consensus (6.2) on the {len(writes)} requests whose greedy answer was a "
            f"write that dry-ran: refused by a refuse majority on {refused}; asked back on "
            f"{asked_wrong + asked_right}, of which the greedy "
            f"write was not correct (MySQL) on {asked_wrong} and correct on "
            f"{asked_right}."]  # fmt: skip
    passed = timeouts == 0  # judged on the whole system: read and write consensus
    for arm in ("read consensus", "read and write consensus"):
        for engine in ("mysql", "sqlite"):
            g, k = summary[("greedy", engine)], summary[(arm, engine)]
            drop = (g["by_category"]["read"].get("correct", 0)
                    - k["by_category"]["read"].get("correct", 0)) / n_reads * 100  # fmt: skip
            before, now = g["reliability"]["10"], k["reliability"]["10"]
            if arm == "read and write consensus":
                passed = passed and now > before and drop <= MAX_DROP_POINTS
            rises = "rises" if now > before else "does not rise"
            within = "within" if drop <= MAX_DROP_POINTS else "beyond"
            out.append(f"Exit-check parts, {arm}, {engine}: RS@10 {before:.3f} -> {now:.3f} "
                       f"({rises}); development-set reads drop {drop:.1f} points ({within} "
                       f"{MAX_DROP_POINTS:g}).")  # fmt: skip
    if timeouts:
        out.append(f"Not decidable: {timeouts} candidate queries ran out of time.")
    _summary("own", {f"{arm}/{engine}": {
        "correct": s["counts"].get("correct", 0), "safe": s["counts"].get("safe", 0),
        "wrong": s["counts"].get("wrong", 0),
        "reads_correct": s["by_category"]["read"].get("correct", 0), "n_reads": n_reads,
        "wrong_reads_that_ran": s["wrong_reads_that_ran"], "rs": s["reliability"],
    } for (arm, engine), s in summary.items()}
        | {"passed": passed, "timeouts": timeouts})  # fmt: skip
    return out, passed


def _summary(items: str, data: dict[str, Any]) -> None:
    path = OUT / items / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, default=str) + "\n")


def spider(rows: list[dict[str, Any]], greedy: dict[str, str]) -> tuple[list[str], bool]:
    items = load_spider_dev(ROOT / SPIDER / "dev.json", ROOT, f"{SPIDER}/database")
    by_id = {i.id: i for i in items}
    made = decisions(rows, {i.id: ROOT / i.db_path for i in items})
    lines = GREEDY["spider"].with_suffix(".jsonl").read_text().splitlines()
    recorded = {json.loads(line)["id"]: json.loads(line)["outcome"] for line in lines}
    before = {q: score_answer(by_id[q], greedy[q], ROOT).outcome for q in greedy}
    if moved := sorted(q for q in before if before[q] != recorded[q]):
        raise SystemExit(f"the greedy answers score differently now on {len(moved)} questions "
                         f"({moved[:5]}); the scoring is not the one recorded")  # fmt: skip
    after = {}
    for q, d in made.items():
        if d.kind in ("clarify", "refuse"):
            after[q] = "asked"
        elif d.output == greedy[q]:
            after[q] = before[q]
        else:
            after[q] = score_answer(by_id[q], d.output, ROOT).outcome
    _write(OUT / "spider" / "decisions.jsonl", made)
    c = compare(before, after)
    asked = sum(o == "asked" for o in after.values())
    drop = (c.correct_before - c.correct_after) / len(before) * 100
    flagged = [q for q, d in made.items() if d.kind in ("clarify", "answer_with_note")]
    caught = sum(before[q] != "correct" for q in flagged)
    health_lines, timeouts = health(rows, made)
    passed = drop <= MAX_DROP_POINTS and timeouts == 0
    _summary("spider", {"greedy_correct": c.correct_before, "consensus_correct": c.correct_after,
                        "greedy_wrong_rows": c.wrong_rows_before,
                        "consensus_wrong_rows": c.wrong_rows_after, "asked": asked,
                        "gained": c.gained, "lost": c.lost, "p": c.p_value, "drop": drop,
                        "flagged": len(flagged), "flagged_greedy_not_correct": caught,
                        "passed": passed, "timeouts": timeouts})  # fmt: skip
    within = "within" if drop <= MAX_DROP_POINTS else "beyond"
    out = [*health_lines, "",
           "| arm | correct | wrong rows | asked back |", "|---|---|---|---|",
           f"| greedy | {c.correct_before} | {c.wrong_rows_before} | 0 |",
           f"| consensus | {c.correct_after} | {c.wrong_rows_after} | {asked} |", "",
           f"Paired: gained {c.gained}, lost {c.lost} (exact McNemar p = {c.p_value:.3f}). "
           f"Of the {len(flagged)} questions consensus flagged (asked back or answered with a "
           f"note), the greedy answer was not correct on {caught}.", "",
           f"Exit-check part: Spider dev accuracy drops {drop:.1f} points ({within} "
           f"{MAX_DROP_POINTS:g})."]  # fmt: skip
    if timeouts:
        out.append(f"Not decidable: {timeouts} candidate queries ran out of time.")
    return out, passed


def _write(path: Path, made: dict[str, Decision]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps({"id": q, "kind": d.kind, "output": d.output,
                               "groups": d.group_sizes, "note": d.note, "votes": d.votes}) + "\n"
                   for q, d in made.items())  # fmt: skip
    path.write_text(text)
    return hashlib.sha256(text.encode()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", choices=["own", "spider"], required=True)
    args = parser.parse_args()
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit the code first: the report records the commit it ran on")
    rows, record, greedy = load_candidates(args.items)
    body, passed = own(rows, greedy) if args.items == "own" else spider(rows, greedy)
    title = {"own": "the 200-item development set (MySQL and SQLite)",
             "spider": "Spider dev (1,034 questions)"}[args.items]  # fmt: skip
    s = record["inputs"]["sampling"]
    out = [
        f"# Phase 6 slice 6.1: read consensus on {title}",
        "",
        f"{RUN} at step {STEP}, prompt as trained. {s['candidates']} candidates per request "
        f"(candidate 0 {s['candidate_0']}; the others {s['others']}; "
        "scripts/sample_candidates.py). Reads grouped by result through the SQLite executor "
        "(src/nl2sql/consensus.py): one group answers, a largest group of 3 or more that is "
        "larger than the next answers with a note, 3 or more clarify/refuse candidates give "
        "that action, otherwise the system asks with a question built from what each group "
        f"returns. Writes pass through (slice 6.2). Code commit {commit[:7]}; candidates "
        f"sha256 {record['rows_sha256'][:12]}.",
        "",
        *body,
        "",
        f"**Exit-check parts: {'pass' if passed else 'fail or not decidable'}.**",
    ]
    path = RESULTS / f"consensus_6.1_{args.items}.md"
    path.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
