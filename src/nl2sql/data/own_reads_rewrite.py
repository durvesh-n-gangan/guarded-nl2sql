"""New wording for the unnatural questions of the kept own reads (slice 4.8; user, 27 Nov:
"Rewrite questions first").

The exit-check review of the three kept patterns found the golds right (30/30) but too many
questions unnatural (20/30): quoted values, identifiers written into the question, arbitrary
ids, the cue "as a decimal", and one cue repeated across every left-join count. A mechanical
lint flags those questions. The local teacher (PLAN.md §11 decision 6) proposes new wording
with the same meaning; a candidate is accepted only if it passes the lint, states every value,
uses no SQL words, and a round trip from it through the executor returns the gold result and
not a naive one, the same bar the question first passed. The gold never changes.

A question with a hard problem and no accepted candidate drops its example. The repeated cue
alone is soft: the example keeps its question.
"""

from __future__ import annotations

import json
import re
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from nl2sql.data.gretel import values_grounded
from nl2sql.data.own_reads import _SQL_IN_TEXT, _SQL_WORDS, ROUND_TRIP_SYSTEM
from nl2sql.data.own_writes import Teacher, _append, _read_lines, parse_statements
from nl2sql.data.records import Dropped, Example
from nl2sql.data.schema_text import read_schema, render
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.sqlite_read import ReadRefused, run_read

_LINT: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("quoted value", re.compile(r"(?<!\w)['\"‘“][^'\"‘’“”]+['\"’”](?!\w)")),
    # snake_case, authID, StuID, uid: a column name, not a person's words
    ("identifier", re.compile(r"\b(?:\w+_\w+|[a-z]+[A-Z]{2}\w*|[A-Z][a-z]+[A-Z]\w*|uid)\b")),
    ("decimal cue", re.compile(r"\bas a decimal\b", re.I)),
    ("id number", re.compile(r"\bids?\s*#?\d+", re.I)),
    ("template", re.compile(r"\beven those without any\b", re.I)),
)
HARD = frozenset({"quoted value", "identifier", "decimal cue", "id number"})

REWRITE_SYSTEM = """You reword a user's question about a database so that it reads like
something a person would type. Keep the meaning exactly: the same rows, the same returned
columns, the same conditions and every value, as the SQL query shows. Fix these problems:
{problems}.
Rules: one line of plain English. Write values as plain words, without quotes (Grondzeiler,
not 'Grondzeiler'). Name things as a person would, never as column names (say "student", not
"StuID" or "student_id"). Do not say "as a decimal". Do not write SQL or the word null.
{hint}Reply with the question only."""

_CUES = (
    "Make clear that items with none are listed with zero, in your own words, for example "
    "'show 0 where there are none'.",
    "Make clear that items with none are included, for example 'how many ... each has, "
    "including those with no ...'.",
    "Make clear that every item is listed, for example 'list all ... and how many ... each "
    "one has (zero if none)'.",
)


def question_problems(question: str) -> tuple[str, ...]:
    """The lint's names for what makes a question unnatural; () if none."""
    return tuple(name for name, pattern in _LINT if pattern.search(question))


def _hint(example: Example, problems: Sequence[str]) -> str:
    if "template" not in problems:
        return ""
    return _CUES[zlib.crc32(example.id.encode()) % len(_CUES)] + "\n"


def _check(
    teacher: Teacher, db: Path, schema: str, example: Example, candidate: str, seed: int
) -> tuple[str, str]:
    """(reason, round-trip SQL); reason "accepted" if the candidate may replace the question."""
    problems = question_problems(candidate)
    if problems:
        return f"lint: {', '.join(problems)}", ""
    if _SQL_IN_TEXT.search(candidate) or _SQL_WORDS.search(candidate):
        return "question uses SQL words", ""
    if not values_grounded(candidate, example.target):
        return "values not in question", ""
    back = parse_statements(
        teacher.chat(
            ROUND_TRIP_SYSTEM,
            f"Database schema:\n{schema}\n\nRequest: {candidate}",
            temperature=0.0,
            seed=seed + 1,
        )  # fmt: skip
    )
    if len(back) != 1:
        return "round trip gave no statement", ""
    order = "ORDER BY" in example.target.upper()
    try:
        gold = run_read(db, example.target)
        again = run_read(db, back[0])
    except ReadRefused:
        return "round trip differs", back[0]
    if compare_read(again, [gold], order_matters=order).correct:
        return "accepted", back[0]
    for naive in example.meta.get("naive", []):
        try:
            if compare_read(again, [run_read(db, str(naive))], order_matters=order).correct:
                return "round trip gives the naive result", back[0]
        except ReadRefused:
            continue
    return "round trip differs", back[0]


def _decide(
    teacher: Teacher, example: Example, data_root: Path, candidates: int, seed: int
) -> dict[str, Any]:
    problems = list(question_problems(example.question))
    row: dict[str, Any] = {"id": example.id, "problems": problems, "tried": []}
    if not problems:
        return {**row, "status": "unflagged"}
    db = data_root / example.db_path
    schema = render(read_schema(db))
    system = REWRITE_SYSTEM.format(problems=", ".join(problems), hint=_hint(example, problems))
    user = (f"Database schema:\n{schema}\n\nSQL: {example.target}\n\n"
            f"Question: {example.question}")  # fmt: skip
    for k in range(candidates):
        reply = teacher.chat(system, user, temperature=0.7, seed=seed * 10 + k)
        candidate = " ".join(reply.split()).strip("\"'")
        if not candidate:
            continue
        reason, back = _check(teacher, db, schema, example, candidate, seed)
        row["tried"].append({"question": candidate, "reason": reason, "round_trip_sql": back})
        if reason == "accepted":
            return {**row, "status": "rewritten", "question": candidate, "round_trip_sql": back}
    hard = any(p in HARD for p in problems)
    return {**row, "status": "dropped" if hard else "kept"}


def rewrite(
    teacher: Teacher,
    examples: Sequence[Example],
    data_root: Path,
    out: Path,
    *,
    candidates: int = 3,
    seed: int = 0,
) -> dict[str, Any]:
    """One decision per example, appended to ``out`` as it goes; a rerun skips decided ids."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch()
    done = {json.loads(line)["id"] for line in _read_lines(out)}
    for example in examples:
        if example.id in done:
            continue
        _append(out, json.dumps(_decide(teacher, example, data_root, candidates, seed),
                                ensure_ascii=False))  # fmt: skip
        done.add(example.id)
    rows = [json.loads(line) for line in _read_lines(out)]
    statuses: dict[str, int] = {}
    for r in rows:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    return {"decisions": len(rows), "by_status": statuses, "candidates": candidates, "seed": seed}


def apply_rewrites(
    examples: Sequence[Example],
    decisions: Mapping[str, Mapping[str, Any]],
    review_drops: Mapping[str, str],
) -> tuple[list[Example], list[Dropped]]:
    """The examples with accepted wording; a rewrite the review rejects drops a hard-flagged
    example and gives a soft-flagged one its old question back."""
    for drop_id in review_drops:
        if decisions.get(drop_id, {}).get("status") != "rewritten":
            raise ValueError(f"review drop for {drop_id}, which was not rewritten")
    kept: list[Example] = []
    dropped: list[Dropped] = []
    for e in examples:
        if e.id not in decisions:
            raise ValueError(f"no rewrite decision for {e.id}")
        d = decisions[e.id]
        hard = any(p in HARD for p in d.get("problems", []))
        reason = ""
        if d["status"] == "dropped":
            reason = "no accepted rewrite"
        elif d["status"] == "rewritten" and e.id in review_drops and hard:
            reason = f"review: {review_drops[e.id]}"
        if reason:
            dropped.append(Dropped(e.id, e.db_id, e.question, e.target, reason))
            continue
        if d["status"] == "rewritten" and e.id not in review_drops:
            meta = {**e.meta, "original_question": e.question,
                    "round_trip_sql": d["round_trip_sql"],
                    "rewrite_problems": list(d["problems"])}  # fmt: skip
            e = Example.from_dict({**json.loads(e.to_json()), "question": d["question"],
                                   "meta": meta})  # fmt: skip
        kept.append(e)
    return kept, dropped
