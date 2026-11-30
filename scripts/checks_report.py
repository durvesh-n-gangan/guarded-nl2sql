"""Phase 6 slice 6.4 report: silent-failure checks on reads (PLAN.md §4.8).

    uv run python scripts/checks_report.py        # -> results/checks_6.4.md

Each check (src/nl2sql/read_checks.py) runs on the recorded greedy answers of kaggle-7b-r3 at
its chosen step: the development-set reads (SQLite) and the 1,034 Spider dev questions. Every
greedy answer is first rescored with the same code and must match its recorded outcome, so the
comparison is paired. A check is a warning, so it is measured by how often it fires on answers
that were wrong against answers that were right, with how often it did not apply or could not
run its own query. Only answers that are a read that runs are checked; the rest are counted by
reason. Filter coverage's one regeneration attempt takes the first sampled candidate
(scripts/sample_candidates.py) that is a read, runs, and contains every missing value; the swap
is judged by the keep rule (more gained than lost, wrong rows not rising). Each check is
measured alone on the greedy answer, not stacked on consensus. Queries run with the generous
time limit of the consensus report. The development set guided round 3: its numbers are
optimistic. The sealed set is not used.
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path

from consensus_report import CANDIDATES, GREEDY, RUN, RUN_SECONDS, STEP, classify
from score_heldout import REPO
from score_own import ITEMS
from score_spider import ROOT, SPIDER

from nl2sql import sample_dbs
from nl2sql.contract import OutputContractError, parse_action
from nl2sql.evaluation.ablation import compare
from nl2sql.evaluation.items import load_items
from nl2sql.evaluation.manifest import git_state
from nl2sql.evaluation.runner import score_item
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read
from nl2sql.read_checks import Check, check_all, missing_filters
from nl2sql.train.heldout import score_answer
from nl2sql.train.spider_eval import load_spider_dev

RESULT = REPO / "results" / "checks_6.4.md"
CHECKS = ("rows", "filter coverage", "fan-out", "open choices")
Run = Callable[[str], ReadResult]


def read_sql(raw: str) -> str | None:
    try:
        action = parse_action(raw)
    except OutputContractError:
        return None
    return action.text if action.kind == "sql" and classify(action.text) == "read" else None


def runner(db: Path) -> Run:
    def run(sql: str) -> ReadResult:
        return run_read(db, sql, timeout_s=RUN_SECONDS)

    return run


def examine(question: str, raw: str, run: Run) -> tuple[dict[str, Check] | None, str]:
    """The checks on one answer, or None and why it was not checked."""
    sql = read_sql(raw)
    if sql is None:
        return None, "not a read"
    try:
        result = run(sql)
    except ReadRefused as exc:
        return None, "ran out of time" if "time limit" in str(exc) else "does not run"
    return check_all(question, sql, result, run), ""


def regenerate(question: str, outputs: list[str], run: Run) -> str | None:
    """The first sampled candidate that is a read, runs and covers every filter value."""
    for raw in outputs[1:]:
        sql = read_sql(raw)
        if sql is None or missing_filters(question, sql):
            continue
        try:
            run(sql)
        except ReadRefused:
            continue
        return raw
    return None


def candidates(items: str) -> dict[str, list[str]]:
    path = CANDIDATES / items / RUN / f"step-{STEP}.jsonl"
    return {json.loads(line)["id"]: json.loads(line)["outputs"]
            for line in path.read_text().splitlines()}  # fmt: skip


def table(rows: list[tuple[dict[str, Check], bool]], excluded: Counter[str]) -> list[str]:
    total, right = len(rows), sum(ok for _, ok in rows)
    out = [f"{total} answers checked ({right} right, {total - right} wrong); not checked: "
           f"{dict(sorted(excluded.items())) or 'none'}.", "",
           "| check | fires on right answers | fires on wrong answers | share of firings that "
           "are wrong | quiet | did not apply | could not run its query |",
           "|---|---|---|---|---|---|---|"]  # fmt: skip
    for check in CHECKS:
        st = [(c[check].status, ok) for c, ok in rows]
        on_right = sum(s == "fired" and ok for s, ok in st)
        on_wrong = sum(s == "fired" and not ok for s, ok in st)
        share = f"{on_wrong / (on_right + on_wrong):.0%}" if on_right + on_wrong else "-"
        counts = Counter(s for s, _ in st)
        out.append(f"| {check} | {on_right} | {on_wrong} | {share} | {counts['quiet']} | "
                   f"{counts['n/a']} | {counts['failed']} |")  # fmt: skip
    base = f"{(total - right) / total:.0%}" if total else "-"
    out += ["", f"For comparison, {base} of all checked answers are wrong."]
    return out


SUMMARY: dict[str, object] = {}


def verdict(before: Mapping[str, str], after: Mapping[str, str], same: int, key: str) -> str:
    c = compare(before, after)
    SUMMARY[key] = {"correct_before": c.correct_before, "correct_after": c.correct_after,
                    "gained": c.gained, "lost": c.lost, "wrong_rows_before": c.wrong_rows_before,
                    "wrong_rows_after": c.wrong_rows_after, "kept": c.kept,
                    "same": same}  # fmt: skip
    return (f"Filter-coverage regeneration: correct {c.correct_before} -> {c.correct_after}, "
            f"gained {c.gained}, lost {c.lost}, wrong rows {c.wrong_rows_before} -> "
            f"{c.wrong_rows_after} ({same} swaps returned the same outcome); kept by the keep "
            f"rule: {'yes' if c.kept else 'no'}.")  # fmt: skip


def spider() -> list[str]:
    dev = ROOT / SPIDER / "dev.json"
    questions = [row["question"] for row in json.loads(dev.read_text())]
    items = load_spider_dev(dev, ROOT, f"{SPIDER}/database")
    lines = GREEDY["spider"].with_suffix(".jsonl").read_text().splitlines()
    recorded = {json.loads(x)["id"]: json.loads(x) for x in lines}
    cands = candidates("spider")
    rows: list[tuple[dict[str, Check], bool]] = []
    excluded: Counter[str] = Counter()
    before, after, same = {}, {}, 0
    for n, item in enumerate(items):
        rec = recorded[item.id]
        outcome = score_answer(item, rec["output"], ROOT).outcome
        if outcome != rec["outcome"]:
            raise SystemExit(f"{item.id}: the greedy answer scores differently now")
        before[item.id] = after[item.id] = outcome
        run = runner(ROOT / item.db_path)
        checks, why = examine(questions[n], rec["output"], run)
        if checks is None:
            excluded[why] += 1
            continue
        rows.append((checks, outcome == "correct"))
        if checks["filter coverage"].status == "fired":
            swap = regenerate(questions[n], cands[item.id], run)
            if swap is not None:
                after[item.id] = score_answer(item, swap, ROOT).outcome
                same += after[item.id] == outcome
    return ["## Spider dev (1,034 questions)", "", *table(rows, excluded), "",
            verdict(before, after, same, "spider")]  # fmt: skip


def own() -> list[str]:
    items = [i for i in load_items(ITEMS) if i.category == "read"]
    lines = GREEDY["own"].with_suffix(".jsonl").read_text().splitlines()
    recorded = {json.loads(x)["id"]: json.loads(x) for x in lines}
    cands = candidates("own")
    rows: list[tuple[dict[str, Check], bool]] = []
    excluded: Counter[str] = Counter()
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    same = 0
    with tempfile.TemporaryDirectory(prefix="nl2sql-checks-") as tmp:
        dbs = {n: sample_dbs.build_sqlite(n, Path(tmp) / f"{n}.db") for n in {i.db for i in items}}
        for item in items:
            rec = recorded[item.id]
            db = dbs[item.db]
            outcome = score_item(item, rec["output"], db)[0].outcome
            if outcome != rec["sqlite"]["outcome"]:
                raise SystemExit(f"{item.id}: the greedy answer scores differently now")
            before[item.id] = after[item.id] = outcome
            run = runner(db)
            checks, why = examine(item.question, rec["output"], run)
            if checks is None:
                excluded[why] += 1
                continue
            rows.append((checks, outcome == "correct"))
            if checks["filter coverage"].status == "fired":
                swap = regenerate(item.question, cands[item.id], run)
                if swap is not None:
                    after[item.id] = score_item(item, swap, db)[0].outcome
                    same += after[item.id] == outcome
    return [f"## Development-set reads ({len(items)}, SQLite)", "", *table(rows, excluded), "",
            verdict(before, after, same, "own")]  # fmt: skip


def main() -> int:
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit the code first: the report records the commit it ran on")
    out = ["# Phase 6 slice 6.4: silent-failure checks on reads", "",
           f"{RUN} at step {STEP}, the recorded greedy answers (rescored, same outcomes), prompt "
           "as trained. Checks: rows (no rows, a cut-off result, or several rows for a one-value "
           "question); filter coverage (a quoted value or number of the question missing from "
           "the SQL); fan-out (SUM or AVG over a join that repeats the summed table's rows); "
           "open choices (for a count question COUNT(*) over a join against distinct rows of "
           "the first table; LIMIT against every tie; fired only when the answers differ). A "
           "warning never blocks an answer. Development-set outcomes are optimistic (it guided "
           f"round 3). Executor time limit {RUN_SECONDS:g} s. Code commit {commit[:7]}.", "",
           *own(), "", *spider()]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    summary = REPO / "runs" / "checks_6.4" / "summary.json"
    summary.parent.mkdir(parents=True, exist_ok=True)
    summary.write_text(json.dumps(SUMMARY | {"code_commit": commit}, indent=2) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
