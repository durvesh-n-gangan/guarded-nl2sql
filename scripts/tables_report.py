"""Phase 5 slice 5.5: table retrieval measured as needed-table recall.

    uv run python scripts/tables_report.py        # -> results/context_5.5.md

Only one Spider database has more than 20 tables (baseball_1, 26), so retrieval is measured on
every Spider database with at least ``MIN_TABLES`` tables, with baseball_1 also shown alone.
For each question the tables its gold query reads (sqlglot) are compared with the tables
src/nl2sql/data/table_retrieval.py keeps at several sizes ``k`` (value matches included, as
deployed). Recall is the share of needed tables kept; "all kept" is the share of questions
whose needed tables are all kept, the one that matters, since a missing table kills the query.
No model run: the model never saw partial schemas in training (PLAN §6), and k is to be tuned
on the test set (PLAN §4.1). The rule was written before this script ran on these databases;
their questions were in the training data, which does not matter for a rule without a model.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from nl2sql.data.schema_text import read_schema
from nl2sql.data.table_retrieval import needed_tables, retrieve
from nl2sql.data.value_match import ValueIndex
from nl2sql.evaluation.manifest import git_state

REPO = Path(__file__).resolve().parents[1]
SPIDER = REPO / "data" / "raw" / "spider" / "spider_data"
RESULT = REPO / "results" / "context_5.5.md"
MIN_TABLES = 15
SIZES = (4, 6, 8, 10, 12)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit the code first: the report records the commit it ran on")
    files = [SPIDER / f for f in ("train_spider.json", "train_others.json", "dev.json")]
    questions = [q for f in files for q in json.loads(f.read_text())]
    by_db: dict[str, list[dict[str, str]]] = {}
    for q in questions:
        by_db.setdefault(q["db_id"], []).append(q)
    recall: dict[tuple[str, str, int], list[float]] = {}  # (db, rule, k) -> per question
    complete: dict[tuple[str, str, int], list[float]] = {}
    kept_sizes: dict[tuple[str, str, int], list[float]] = {}
    counts: dict[str, dict[str, int]] = {}
    for db_id in sorted(by_db):
        path = SPIDER / "database" / db_id / f"{db_id}.sqlite"
        if not path.exists():
            continue
        tables = read_schema(path)
        if len(tables) < MIN_TABLES:
            continue
        index = ValueIndex.from_sqlite(path, tables)
        if index.skipped_columns:
            raise SystemExit(f"{db_id}: values not read in time; the result would vary")
        c = {"tables": len(tables), "questions": 0, "not parsed": 0, "no schema table": 0}
        for q in by_db[db_id]:
            need = needed_tables(q["query"], tables)
            if need is None:
                c["not parsed"] += 1
                continue
            if not need:
                c["no schema table"] += 1
                continue
            c["questions"] += 1
            matches = index.match(q["question"])
            for k in SIZES:
                for rule, kept in (
                    ("retrieval", set(retrieve(tables, q["question"], matches, k=k))),
                    ("first k tables (baseline)", {t.name for t in tables[:k]}),
                ):
                    key = (db_id, rule, k)
                    recall.setdefault(key, []).append(len(need & kept) / len(need))
                    complete.setdefault(key, []).append(float(need <= kept))
                    kept_sizes.setdefault(key, []).append(len(kept))
        counts[db_id] = c

    def mean(xs: list[float]) -> str:
        return f"{sum(xs) / len(xs):.1%}" if xs else "-"

    def avg(xs: list[float]) -> str:
        return f"{sum(xs) / len(xs):.1f}" if xs else "-"

    groups = {f"all {len(counts)} databases with {MIN_TABLES}+ tables": sorted(counts),
              "baseball_1 (26 tables, the only one above 20)": ["baseball_1"]}  # fmt: skip
    out = ["# Phase 5 slice 5.5: table retrieval, needed-table recall on Spider", "",
           "Tables kept by src/nl2sql/data/table_retrieval.py (question words in table and "
           "column names, value matches, plus bridge tables joining two kept ones) against the "
           "tables each gold query reads, beside a baseline that keeps the first k tables. "
           "Only baseball_1 is above the 20 tables at which retrieval would run; databases with "
           f"{MIN_TABLES} to 20 tables are outside the deployed rule and are included only to "
           "have more questions, where large k keeps most of the schema. No model run: the "
           "model never saw partial schemas in training (PLAN §6), so retrieval is not judged "
           "by the keep rule; k is to be tuned on the test set (PLAN §4.1).", "",
           f"Code commit {commit[:7]}; Spider question files sha256 "
           + ", ".join(f"{f.name} {_sha256(f)[:12]}" for f in files) + ".", "",
           "| databases | questions | rule | k | tables kept (mean) | needed tables kept | "
           "questions with all needed tables kept |", "|---|---|---|---|---|---|---|"]  # fmt: skip
    for label, names in groups.items():
        n = sum(counts[d]["questions"] for d in names if d in counts)
        for rule in ("retrieval", "first k tables (baseline)"):
            for k in SIZES:
                keys = [(d, rule, k) for d in names if (d, rule, k) in recall]
                rec = [x for key in keys for x in recall[key]]
                allk = [x for key in keys for x in complete[key]]
                size = [x for key in keys for x in kept_sizes[key]]
                out.append(f"| {label} | {n} | {rule} | {k} | {avg(size)} | {mean(rec)} | "
                           f"{mean(allk)} |")  # fmt: skip
    out += ["", "| database | tables | questions scored | gold not parsed | gold reads no "
            "schema table |", "|---|---|---|---|---|"]  # fmt: skip
    for d in sorted(counts):
        c = counts[d]
        out.append(f"| {d} | {c['tables']} | {c['questions']} | {c['not parsed']} | "
                   f"{c['no schema table']} |")  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
