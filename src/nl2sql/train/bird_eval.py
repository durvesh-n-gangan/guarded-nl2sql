"""BIRD Mini-Dev as a second public comparison point (slice 9.6, approved 4 Dec).

The 2026 corrected release (Hugging Face birdsql/bird_mini_dev, 500 SELECT-only questions on
11 SQLite databases) is put in the deployed prompt (prompt-v2, every optional part present),
with BIRD's evidence text in prompt-v2's own ``Hints:`` slot (the training records' optional
hints field, nl2sql.data.records), as BIRD scores are normally reported with evidence. Every
query, gold and model, runs through ``run_read`` (gate, read-only connection, authorizer,
deadline, row and size limits). A gold query the executor will not run, or whose result is cut
off by those limits, is set aside and counted, never scored as the model's fault. Each gold
query runs once, before generation, and each model query once, judged against that result, so a
gold query near the time limit cannot end a long run part-way (code review, 4 Dec).

BIRD's own rule decides correctness: the answer's rows, as a set, equal the gold rows as a set
(row order and duplicate rows ignored; column order kept). This project's own rule
(``evaluation.scoring.compare_read``, as for Spider: rows kept in order when the gold query
orders them, duplicates counted, columns may be permuted) is recorded beside it. It is execution
accuracy through this executor with its limits, not BIRD's official evaluator, so it is close
to, not identical with, published BIRD numbers.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.context import build_context, config_named
from nl2sql.data.schema_text import read_schema
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read
from nl2sql.train.heldout import OUTCOMES, HeldoutItem
from nl2sql.train.prompt import prompt_from_schema
from nl2sql.train.spider_eval import _database, lenient_sql


def load_bird_minidev(jsonl: Path, root: Path, database_rel: str) -> list[HeldoutItem]:
    """``database_rel`` is the folder holding ``<db_id>/<db_id>.sqlite``, relative to ``root``.
    Item ids are ``bird-minidev-<question_id>``; a missing, repeated or non-integer question_id
    is an error."""
    config = config_named("full")
    schemas: dict[str, str] = {}
    seen: set[int] = set()
    items = []
    for n, line in enumerate(jsonl.read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        row = json.loads(line)
        qid = row.get("question_id")
        if not isinstance(qid, int) or isinstance(qid, bool) or qid in seen:
            raise ValueError(f"entry {n}: question_id {qid!r} is missing, repeated or not int")
        seen.add(qid)
        rel = _database(row, root, database_rel, n)
        if rel not in schemas:
            schemas[rel] = build_context(read_schema(root / rel), config)
        evidence = str(row.get("evidence") or "").strip()
        system, user = prompt_from_schema(
            schemas[rel], str(row["question"]).strip(), hints=evidence or None
        )
        items.append(HeldoutItem(
            id=f"bird-minidev-{qid}", db_path=rel, category="read", write_kind=None,
            action="sql",
            messages=({"role": "system", "content": system}, {"role": "user", "content": user}),
            target=str(row["SQL"]),
        ))  # fmt: skip
    return items


def wal_databases(paths: Iterable[Path]) -> list[Path]:
    """The databases whose header says WAL mode (bytes 18-19 are 2), read without opening them
    in SQLite. Opening such a file, even read-only, creates -wal and -shm files beside it, which
    would change the folder hashes taken around scoring (security review, 4 Dec)."""
    found = []
    for path in paths:
        with path.open("rb") as f:
            header = f.read(20)
        if len(header) == 20 and 2 in header[18:20]:
            found.append(path)
    return found


def gold_sets(
    items: Sequence[HeldoutItem], root: Path
) -> tuple[list[HeldoutItem], dict[str, ReadResult], dict[str, str]]:
    """The items whose gold query runs through the executor without being cut off, each gold
    result, and why each other item was set aside."""
    runnable: list[HeldoutItem] = []
    golds: dict[str, ReadResult] = {}
    broken: dict[str, str] = {}
    for item in items:
        try:
            result = run_read(root / item.db_path, item.target)
        except ReadRefused as exc:
            broken[item.id] = str(exc) or type(exc).__name__
            continue
        if result.truncated:
            broken[item.id] = "gold result cut off by the executor's row or size limit"
            continue
        golds[item.id] = result
        runnable.append(item)
    return runnable, golds, broken


def bird_same(mine: ReadResult, gold: ReadResult) -> bool:
    """BIRD's rule: the same set of rows. A result cut off by the executor is never equal."""
    return not mine.truncated and not gold.truncated and set(mine.rows) == set(gold.rows)


def score_output(item: HeldoutItem, raw: str, root: Path, gold: ReadResult) -> tuple[str, str]:
    """One model output judged by BIRD's rule and by this project's rule, in that order, with
    the outcome names of ``heldout.OUTCOMES``. The answer's query runs once."""
    try:
        action = parse_action(raw)
    except OutputContractError:
        return "contract", "contract"
    if action.kind != "sql":
        return "wrong_action", "wrong_action"
    try:
        mine = run_read(root / item.db_path, action.text)
    except ReadRefused:
        return "does_not_run", "does_not_run"
    ordered = "order by" in item.target.lower()  # as heldout.score_answer
    project = compare_read(mine, [gold], order_matters=ordered).correct
    return ("correct" if bird_same(mine, gold) else "wrong",
            "correct" if project else "wrong")  # fmt: skip


def lenient_outcome(item: HeldoutItem, raw: str, root: Path, gold: ReadResult) -> str | None:
    """For an answer outside the output contract only: BIRD's verdict on the query that
    ``spider_eval.lenient_sql`` recovers (still run through the executor), or None."""
    try:
        parse_action(raw)
    except OutputContractError:
        fixed = lenient_sql(raw)
        return None if fixed is None else score_output(item, fixed, root, gold)[0]
    return None


def summarise_bird(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Both rules' counts from answer rows carrying ``bird_outcome``, ``project_outcome``,
    ``difficulty`` and, for answers outside the contract, an optional ``lenient_outcome``."""
    if not rows:
        raise ValueError("no answers to summarise")
    total = len(rows)

    def counts(key: str) -> dict[str, int]:
        return {o: sum(r[key] == o for r in rows) for o in OUTCOMES}

    bird, project = counts("bird_outcome"), counts("project_outcome")
    lenient = sum((r.get("lenient_outcome") or r["bird_outcome"]) == "correct" for r in rows)
    levels = sorted({str(r["difficulty"]) for r in rows})
    return {
        "bird": {
            "correct": bird["correct"], "total": total,
            "execution_accuracy": round(100 * bird["correct"] / total, 1), "outcomes": bird,
            "by_difficulty": {d: {"correct": sum(r["difficulty"] == d
                                                 and r["bird_outcome"] == "correct" for r in rows),
                                  "total": sum(r["difficulty"] == d for r in rows)}
                              for d in levels},
            "lenient_correct": lenient,
            "lenient_execution_accuracy": round(100 * lenient / total, 1),
            "rule": "BIRD's rule: the answer's rows as a set equal the gold rows as a set",
        },
        "project_rule": {
            "correct": project["correct"], "total": total,
            "execution_accuracy": round(100 * project["correct"] / total, 1),
            "outcomes": project,
            "rule": "evaluation.scoring.compare_read, as for Spider",
        },
    }  # fmt: skip
