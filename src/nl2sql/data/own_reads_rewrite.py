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

import hashlib
import json
import re
import zlib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql.data.clarify_refuse import _complete_rows
from nl2sql.data.gretel import values_grounded
from nl2sql.data.own_reads import _SQL_IN_TEXT, _SQL_WORDS, ROUND_TRIP_SYSTEM
from nl2sql.data.own_writes import Teacher, _append, parse_statements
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
STATUSES = frozenset({"unflagged", "kept", "rewritten", "dropped"})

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
_PAIRS = {"'": "'", '"': '"', "‘": "’", "“": "”"}


def string_values(sql: str) -> tuple[str, ...]:
    """The string literals a query uses (a value such as McDonald is not an identifier)."""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return ()
    return tuple(str(lit.this) for lit in root.find_all(exp.Literal) if lit.is_string)


def question_problems(question: str, values: Iterable[str] = ()) -> tuple[str, ...]:
    """The lint's names for what makes a question unnatural; () if none. An identifier-shaped
    word inside one of the query's string ``values`` is a value, not a column name."""
    lowered = [v.lower() for v in values]
    found = []
    for name, pattern in _LINT:
        hits = [m.group(0) for m in pattern.finditer(question)]
        if name == "identifier":
            hits = [h for h in hits if not any(h.lower() in v for v in lowered)]
        if hits:
            found.append(name)
    return tuple(found)


def config_digest(candidates: int, seed: int, extra: Mapping[str, Any]) -> str:
    """What a decision depends on: lint, prompts, settings and the caller's inputs (teacher
    digest, source sha); a cache written under another digest is refused."""
    parts = {"lint": [(n, p.pattern) for n, p in _LINT], "hard": sorted(HARD),
             "rewrite": REWRITE_SYSTEM, "cues": _CUES, "round_trip": ROUND_TRIP_SYSTEM,
             "candidates": candidates, "seed": seed, **extra}  # fmt: skip
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def load_decisions(path: Path) -> tuple[str, dict[str, dict[str, Any]]]:
    """(config digest, decisions by id) from a decisions file, a torn last line cut off."""
    rows = _complete_rows(path)
    if not rows:
        return "", {}
    header, *body = rows
    if not isinstance(header, dict) or "config" not in header:
        raise ValueError(f"{path.name} has no config header")
    decisions: dict[str, dict[str, Any]] = {}
    for row in body:
        if not isinstance(row, dict) or row.get("status") not in STATUSES:
            raise ValueError(f"{path.name}: bad decision {str(row)[:80]}")
        if row["id"] in decisions:
            raise ValueError(f"{path.name}: duplicate decision for {row['id']}")
        decisions[row["id"]] = row
    return str(header["config"]), decisions


def _unwrap(reply: str) -> str:
    """One line; a matched pair of quotes around the whole reply removed, nothing else."""
    text = " ".join(reply.split())
    if len(text) >= 2 and _PAIRS.get(text[0]) == text[-1]:
        text = text[1:-1].strip()
    return text


def _hint(example: Example, problems: Sequence[str]) -> str:
    if "template" not in problems:
        return ""
    return _CUES[zlib.crc32(example.id.encode()) % len(_CUES)] + "\n"


def _check(
    teacher: Teacher, db: Path, schema: str, example: Example, gold: Any, candidate: str, seed: int
) -> tuple[str, str]:
    """(reason, round-trip SQL); reason "accepted" if the candidate may replace the question."""
    problems = question_problems(candidate, string_values(example.target))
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
    values = string_values(example.target)
    problems = list(question_problems(example.question, values))
    row: dict[str, Any] = {"id": example.id, "pattern": example.meta.get("pattern"),
                           "problems": problems, "tried": []}  # fmt: skip
    if not problems:
        return {**row, "status": "unflagged"}
    db = data_root / example.db_path
    try:
        gold = run_read(db, example.target)
    except ReadRefused as exc:
        return {**row, "status": "dropped", "why": f"gold does not run: {exc}"}
    if not gold.rows:  # two empty results compare equal: nothing would check the meaning
        return {**row, "status": "dropped", "why": "empty gold"}
    schema = render(read_schema(db))
    system = REWRITE_SYSTEM.format(problems=", ".join(problems), hint=_hint(example, problems))
    user = (f"Database schema:\n{schema}\n\nSQL: {example.target}\n\n"
            f"Question: {example.question}")  # fmt: skip
    for k in range(candidates):
        candidate = _unwrap(teacher.chat(system, user, temperature=0.7, seed=seed * 10 + k))
        if not candidate:
            continue
        reason, back = _check(teacher, db, schema, example, gold, candidate, seed + k)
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
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One decision per example, appended to ``out`` as it goes; a rerun skips decided ids. The
    file starts with a digest of everything a decision depends on; a rerun under a different
    one is refused rather than mixing decisions."""
    digest = config_digest(candidates, seed, config or {})
    out.parent.mkdir(parents=True, exist_ok=True)
    found, decisions = load_decisions(out)
    if not found:
        out.write_text(json.dumps({"config": digest}) + "\n", encoding="utf-8")
    elif found != digest:
        raise ValueError(f"{out.name} was written under other settings; move it aside to redo")
    unknown = set(decisions) - {e.id for e in examples}
    if unknown:
        raise ValueError(f"{out.name} has decisions for unknown ids: {sorted(unknown)[:5]}")
    for example in examples:
        if example.id in decisions:
            continue
        row = _decide(teacher, example, data_root, candidates, seed)
        _append(out, json.dumps(row, ensure_ascii=False))
        decisions[example.id] = row
    by_pattern: dict[str, dict[str, int]] = {}
    for row in decisions.values():
        counts = by_pattern.setdefault(str(row.get("pattern")), {})
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"decisions": len(decisions), "config": digest, "candidates": candidates, "seed": seed,
            "by_status": dict(Counter(r["status"] for r in decisions.values())),
            "by_pattern": by_pattern}  # fmt: skip


def apply_rewrites(
    examples: Sequence[Example],
    decisions: Mapping[str, Mapping[str, Any]],
    review_drops: Mapping[str, str],
) -> tuple[list[Example], list[Dropped]]:
    """The examples with accepted wording; a rewrite the review rejects drops a hard-flagged
    example and gives a soft-flagged one its old question back. An accepted question is
    checked again here: it must be the candidate recorded as accepted, and pass the lint."""
    for drop_id in review_drops:
        if decisions.get(drop_id, {}).get("status") != "rewritten":
            raise ValueError(f"review drop for {drop_id}, which was not rewritten")
    kept: list[Example] = []
    dropped: list[Dropped] = []
    for e in examples:
        if e.id not in decisions:
            raise ValueError(f"no rewrite decision for {e.id}")
        d = decisions[e.id]
        if d.get("status") not in STATUSES:
            raise ValueError(f"unknown status for {e.id}: {d.get('status')!r}")
        if d["status"] == "rewritten":
            accepted = [t["question"] for t in d.get("tried", []) if t.get("reason") == "accepted"]
            if accepted != [d.get("question")]:
                raise ValueError(f"{e.id}: the rewritten question is not the accepted candidate")
            if question_problems(str(d["question"]), string_values(e.target)):
                raise ValueError(f"{e.id}: the rewritten question fails the lint")
        hard = any(p in HARD for p in d.get("problems", []))
        reason = ""
        if d["status"] == "dropped":
            reason = "no accepted rewrite" + (f" ({d['why']})" if d.get("why") else "")
        elif d["status"] == "rewritten" and e.id in review_drops and hard:
            reason = f"review: {review_drops[e.id]}"
        if reason:
            dropped.append(Dropped(e.id, e.db_id, e.question, e.target, reason))
            continue
        if d["status"] == "rewritten":
            if e.id in review_drops:  # soft: the old wording, the rejected one on record
                meta = {**e.meta, "rejected_rewrite": d["question"]}
                question = e.question
            else:
                meta = {**e.meta, "original_question": e.question,
                        "round_trip_sql": d["round_trip_sql"],
                        "rewrite_problems": list(d["problems"])}  # fmt: skip
                question = str(d["question"])
            e = Example.from_dict({**json.loads(e.to_json()), "question": question, "meta": meta})
        kept.append(e)
    return kept, dropped
