"""Spider dev with the official evaluator (test-suite-sql-eval), so the numbers can be set
beside published ones (approved 3 Dec, user: "yes, download it and make the review sheet").

    uv run python scripts/official_spider.py      # -> results/official_spider.md

Scores the recorded answers, without new model runs: the fine-tuned 7B greedy (phase 4 record),
read consensus (slice 6.1 decisions) and the untuned 7B base, all with the prompt as trained.
An answer that is not SQL (a question back or a refusal), or that the gate does not classify
as a read, is written as a query that returns nothing, so it counts as wrong, as in this
project's own scoring.

Safety (CLAUDE.md): the evaluator executes the predicted SQL itself, outside the executor
(approved with the evaluator), so the database enforces read-only: every connection it opens
is replaced by one opened with mode=ro, an authorizer that allows only reads (and PRAGMA
table_info for its schema step) and a 60-second limit per connection; it runs on copies of the
20 dev databases in a temporary folder whose files and folders are read-only, never on
data/raw. Only statements the gate classifies as reads reach it (the gate is a filter here,
not the safety layer). The evaluator's commit is checked before it runs.

Two departures from running evaluation.py by hand, both recorded in the result:
- nltk's word_tokenize needs the "punkt" data, which is not installed and not approved to
  download. It is called with preserve_line=True (the same Treebank tokenizer without the punkt
  sentence split; SQL has no sentences). The tokenizer only feeds the SQL parser (hardness
  levels and exact match); execution accuracy compares query results and does not use it.
- The test-suite databases (a separate download) are not used: execution accuracy is on the
  original Spider dev databases, the way most published Spider dev numbers are reported.
"""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from nl2sql.evaluation.manifest import git_state  # noqa: E402
from nl2sql.gate import GateRejected, statement_kind  # noqa: E402

EVAL_DIR = REPO / "data" / "raw" / "test-suite-sql-eval"
SPIDER = REPO / "data" / "raw" / "spider" / "spider_data"
OUT = REPO / "runs" / "official_spider"
RESULT = REPO / "results" / "official_spider.md"
NOTHING = "SELECT 1 WHERE 1 = 0"
SOURCES = {
    "base 7B (untuned), greedy": REPO / "runs" / "spider_dev" / "base-7b",
    "fine-tuned 7B, greedy": REPO / "runs" / "spider_dev" / "kaggle-7b-r3" / "step-436.jsonl",
    "fine-tuned 7B, read consensus": REPO / "runs" / "consensus" / "spider" / "decisions.jsonl",
}
EVAL_COMMIT = "e97acc5"
# Runs evaluation.py as written, with the tokenizer call changed (see the docstring) and every
# sqlite3 connection opened read-only behind an authorizer and a time limit.
SHIM = """
import runpy, sqlite3, sys, time
import nltk
_connect = sqlite3.connect
_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_RECURSIVE}
def _auth(action, a1, a2, db, trigger):
    if action in _ALLOWED or (action == sqlite3.SQLITE_PRAGMA and a1 == "table_info"):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY
def _read_only(path, *args, **kwargs):
    conn = _connect(f"file:{path}?mode=ro", uri=True)
    conn.set_authorizer(_auth)
    deadline = time.monotonic() + 60
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 100000)
    return conn
sqlite3.connect = _read_only
sys.path.insert(0, sys.argv[1])
import process_sql
process_sql.word_tokenize = lambda s: nltk.word_tokenize(s, preserve_line=True)
sys.argv = [sys.argv[1] + "/evaluation.py", *sys.argv[2:]]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def source_file(path: Path) -> Path:
    if path.is_file():
        return path
    found = sorted(path.glob("step-*.jsonl"))
    if len(found) != 1:
        raise SystemExit(f"{path}: expected one step-*.jsonl, found {len(found)}")
    return found[0]


def predictions(path: Path) -> tuple[list[str], int, int]:
    out, not_read, not_sql = [], 0, 0
    for n, line in enumerate(path.read_text().splitlines()):
        row = json.loads(line)
        if row["id"] != f"spider-dev-{n}":
            raise SystemExit(f"{path.name}: line {n} is {row['id']}, not in dev order")
        text = " ".join(str(row["output"]).split())
        m = re.match(r"^SQL:\s*(.+)$", text)
        sql = m.group(1).rstrip(";").strip() if m else ""
        try:
            ok = bool(sql) and statement_kind(sql) == "read"
        except GateRejected:
            ok = False
        not_read += bool(sql) and not ok
        not_sql += not sql
        out.append(sql if ok else NOTHING)
    return out, not_read, not_sql


def read_only_copies(folder: Path, gold: list[str]) -> Path:
    dbs = folder / "database"
    for db_id in sorted({line.rsplit("\t", 1)[1] for line in gold}):
        target = dbs / db_id
        shutil.copytree(SPIDER / "database" / db_id, target)
    for f in sorted(dbs.rglob("*"), reverse=True):
        f.chmod(stat.S_IRUSR | (stat.S_IXUSR if f.is_dir() else 0))
    dbs.chmod(stat.S_IRUSR | stat.S_IXUSR)
    return dbs


def writable_again(dbs: Path) -> None:
    """So the temporary folder can be removed."""
    dbs.chmod(stat.S_IRWXU)
    for f in dbs.rglob("*"):
        f.chmod(stat.S_IRWXU)


def run(pred: Path, dbs: Path) -> dict[str, float]:
    done = subprocess.run(  # noqa: S603 - the approved evaluator, fixed arguments
        [sys.executable, "-I", "-c", SHIM, str(EVAL_DIR), "--gold", str(SPIDER / "dev_gold.sql"),
         "--pred", str(pred), "--db", str(dbs), "--table", str(SPIDER / "tables.json"),
         "--etype", "all"],
        capture_output=True, text=True, timeout=1800, cwd=dbs.parent,
    )  # fmt: skip
    if done.returncode != 0:
        raise SystemExit(f"evaluator failed ({done.returncode}):\n{done.stderr[-2000:]}")
    (pred.with_suffix(".log")).write_text(done.stdout)
    scores = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if parts[:1] == ["execution"] or parts[:2] == ["exact", "match"]:
            key = "execution" if parts[0] == "execution" else "exact match"
            scores[key] = float(parts[-1])
            scores[f"{key} by level"] = parts[-5:]  # type: ignore[assignment]
    return scores


def evaluator_commit() -> str:
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["git", "-C", str(EVAL_DIR), "rev-parse", "--short=7", "HEAD"],  # noqa: S607
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    if (found := done.stdout.strip()) != EVAL_COMMIT:
        raise SystemExit(f"evaluator at {found}, expected {EVAL_COMMIT}")
    return found


def main() -> int:
    commit, dirty = git_state(REPO)
    evaluator = evaluator_commit()
    gold = (SPIDER / "dev_gold.sql").read_text().splitlines()
    OUT.mkdir(parents=True, exist_ok=True)
    rows, record = [], {"code_commit": commit, "dirty": dirty, "evaluator_commit": evaluator,
                  "runs": {}}  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="nl2sql-official-") as tmp:
        dbs = read_only_copies(Path(tmp), gold)
        try:
            for name, src in SOURCES.items():
                path = source_file(src)
                preds, not_read, not_sql = predictions(path)
                if len(preds) != len(gold):
                    raise SystemExit(f"{name}: {len(preds)} answers for {len(gold)} questions")
                pred = OUT / f"{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}.txt"
                pred.write_text("\n".join(preds) + "\n")
                s = run(pred, dbs)
                record["runs"][name] = {"source": str(path.relative_to(REPO)), "scores": s,
                                        "not_sql": not_sql, "sql_not_read": not_read}  # fmt: skip
                ex = s["execution by level"]
                rows.append(f"| {name} | **{s['execution']:.3f}** | {' / '.join(ex[:4])} | "
                            f"{s['exact match']:.3f} | {not_sql + not_read} |")  # fmt: skip
        finally:
            writable_again(dbs)
    (OUT / "record.json").write_text(json.dumps(record, indent=2))
    out = ["# Spider dev with the official evaluator", "",
           f"test-suite-sql-eval (github.com/taoyds/test-suite-sql-eval, commit {evaluator}), "
           "`--etype all` on the 1,034 Spider dev questions, original dev databases (read-only "
           "copies opened read-only behind an authorizer; the separate test-suite databases "
           "were not used). Recorded answers, no new "
           "model runs, prompt as trained. A question back, a refusal or a non-read counts as "
           "wrong. nltk's tokenizer runs with preserve_line=True because the punkt data is not "
           "installed; it affects only parsing (levels, exact match), not execution accuracy. "
           f"Script commit {commit[:7]}{' (uncommitted changes)' if dirty else ''}; inputs in "
           "runs/official_spider/record.json.", "",
           "| configuration | execution accuracy | by level: easy / medium / hard / extra | "
           "exact set match | answered without SQL |", "|---|---|---|---|---|", *rows, "",
           "For comparison, PLAN cites 0.79 for an untuned 7B on Spider dev in one study "
           "(its own prompt; research_notes/), and the Spider annotation flaws found by "
           "SQLoom (PLAN §7) apply to every row."]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
