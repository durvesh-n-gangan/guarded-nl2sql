"""Clarify v3 (slice 4.9; PLAN.md §5 mix change step 3): ambiguous questions whose two readings
both run and differ through the executor.

The v2 clarify examples (``clarify_refuse.teacher_rewrites``) are kept only if the teacher itself
answers CLARIFY, which favours vagueness marked by a cue ("that region", "a certain major"); the
development set's ambiguity is natural ("best", "cheap", which rows count). Here the executor
decides: the teacher proposes, on a training-side database, a vague question, two specific
readings (question and SQL each) and a clarifying question naming both. A group is kept only if

- the vague question passes the 4.8 lint and a cue-phrase lint, and the clarifying question is
  one short question with no SQL;
- both readings are reads the gate accepts, run through ``run_read``, return rows, state their
  values in their question, and give different results;
- each specific question round-trips (the teacher answering it at temperature 0) to its own
  reading's result and not the other's.

A kept group gives one clarify example and two contrast reads (the specific questions with their
SQL), so the model also sees the answerable form of the same request. The teacher's answer to the
vague question under the run-time prompt is recorded as ``check_kind`` and never used to keep or
drop (advisor, 27 Nov: as a filter it selects for cue-phrased vagueness).

Out of scope: two rows with the same name ("which Sam Lee?"): the run-time prompt shows the
schema and a few example values, not the rows, so the model cannot see the ambiguity.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import zlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import sqlglot
from rapidfuzz import fuzz
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql import gate
from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.clarify_refuse import NEAR_COPY, _complete_rows, _wording
from nl2sql.data.gretel import values_grounded
from nl2sql.data.own_reads import (
    _SQL_IN_TEXT,
    _SQL_WORDS,
    ROUND_TRIP_SYSTEM,
    _id_like,
    _top_select_or_none,
    habit_problem,
)
from nl2sql.data.own_reads_rewrite import _LINT, HARD, question_problems, string_values
from nl2sql.data.own_writes import Teacher, _append, _read_lines, parse_statements, sample_rows
from nl2sql.data.records import Dropped, Example
from nl2sql.data.schema_text import _clean_text, _open, _q, read_schema, render
from nl2sql.data.spider import gate_schema, names_of
from nl2sql.data.sqlnorm import NormaliseError, normalise
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read
from nl2sql.train.prompt import build_prompt

SOURCE = "clarify-readings"
PROMPT_VERSION = "clarify-v3.1"  # v3.1 (27 Nov): pilot 1 failed; scope dropped, rules added
MAX_QUESTION_WORDS = 25
MAX_CLARIFY_WORDS = 30
MAX_CLARIFY_CHARS = 300
MAX_FACT_LINES = 40
MIN_GAP = 0.15  # share of a column's values that must lie between two cut-offs on it
MIN_ROWS = 2

# The v2 cue phrases: vagueness a person rarely types, which makes the clarify case easy to spot.
_CUE = re.compile(
    r"\b(?:a\s+certain|certain\s+\w+|a\s+given|a\s+particular|some\s+specific|a\s+specific"
    r"|(?:in|from|for|of|with|by|at|on|to|under|over)\s+(?:that|this|those|these)\s+\w+"
    r"|that\s+one)\b",
    re.I,
)
# Upper-case keywords inside a sentence: SQL leaking into a question.
_SQL_KEYWORDS = re.compile(r"\b(?:SELECT|FROM|WHERE|GROUP BY|ORDER BY|JOIN|HAVING|LIMIT)\b")

KINDS: dict[str, str] = {
    "measure": """The vague question asks for the best, biggest, leading, most active or most
successful item without saying which measure decides it, and the schema offers two sensible
measures (for example a count of related rows and a sum of an amount column). The two readings
rank by different measures.
Example (a library database with books, loans and members):
QUESTION: Which authors are the most successful?
READING A: Which author has the most books in the catalogue?
SQL A: SELECT author FROM books GROUP BY author ORDER BY count(*) DESC LIMIT 1
READING B: Which author's books were borrowed the most times?
SQL B: SELECT b.author FROM books AS b JOIN loans AS l ON l.book_id = b.id GROUP BY b.author ORDER BY count(*) DESC LIMIT 1
CLARIFY: Most successful by number of books, or by number of times their books were borrowed?""",  # noqa: E501
    "threshold": """The vague question uses a word such as large, expensive, short, frequent or
low without a cut-off. The two readings use two different sensible cut-offs, or two different
columns the word could mean; each reading's question states its cut-off as a number. Take
cut-offs from the quartiles under "Numeric columns" (for example one near the lower quartile and
one near the upper), so the readings return clearly different rows, and never 0 or 1.
Example (a library database with books, loans and members):
QUESTION: Which books are thick?
READING A: Which books have more than 400 pages?
SQL A: SELECT title FROM books WHERE pages > 400
READING B: Which books have more than 600 pages?
SQL B: SELECT title FROM books WHERE pages > 600
CLARIFY: How many pages count as thick: more than 400, or more than 600?""",
}

PROPOSE_SYSTEM = """You write training examples for an assistant that must ask before guessing
when a request about a database has two readings.

{instruction}

Write {n} examples for the database below, each different. Rules:
- QUESTION is how a person would type the request: short (under 15 words), plain English, no
  column or table names as written in the schema (say "recent", not "high launch year"), no
  quotes. Never write "a certain",
  "a given", "a particular", "some specific", or "that ..." / "this ..." to hide a value.
- READING A and READING B are the two sensible readings as specific questions; each states
  every number and value its SQL uses.
- SQL A and SQL B are single-line SQLite SELECT queries over this schema that return rows and
  give different results on this data. Never SELECT *.
- Both readings are things a person asking QUESTION could mean. Adding a filter the question
  does not hint at is not a reading, and neither is counting duplicates against distinct items.
- CLARIFY is one sentence ending with "?", under 25 words, naming both choices in plain words.

Reply with the examples only, each in exactly this form, separated by a blank line:
QUESTION: <vague question>
READING A: <specific question>
SQL A: <query>
READING B: <specific question>
SQL B: <query>
CLARIFY: <clarifying question>"""

_FIELDS = {
    "QUESTION:": "question",
    "READING A:": "a_question",
    "SQL A:": "a_sql",
    "READING B:": "b_question",
    "SQL B:": "b_sql",
    "CLARIFY:": "clarify",
}


@dataclass(frozen=True)
class Stats:
    n: int
    lo: float
    q1: float
    median: float
    q3: float
    hi: float
    avg: float
    values: tuple[float, ...] = ()  # sorted, for the share of values between two cut-offs


def column_stats(db: Path) -> dict[tuple[str, str], Stats]:
    """(table, column) -> spread of each numeric column that is not a key or an id, read on a
    read-only connection from schema names only; cached per database file."""
    stat = db.stat()
    return dict(_column_stats(str(db.resolve()), stat.st_mtime_ns, stat.st_size))


@lru_cache(maxsize=8)
def _column_stats(path: str, _mtime: int, _size: int) -> dict[tuple[str, str], Stats]:
    db = Path(path)
    con = _open(db)
    out: dict[tuple[str, str], Stats] = {}
    try:
        for table in read_schema(db):
            fks = {c.lower() for c, _, _ in table.foreign_keys}
            for col in table.columns:
                kind = col.type.lower()
                if col.primary_key or col.name.lower() in fks or _id_like(col.name):
                    continue
                if not any(t in kind for t in ("int", "real", "num", "dec", "float", "double")):
                    continue
                c, t = _q(col.name), _q(table.name)
                values = [
                    float(v)
                    for (v,) in con.execute(
                        f"select {c} from {t} where typeof({c}) in ('integer', 'real') "  # noqa: S608
                        f"order by {c} limit 100000"
                    )
                ]
                if values:
                    n = len(values)
                    out[(table.name.lower(), col.name.lower())] = Stats(
                        n, values[0], values[n // 4], values[n // 2], values[(3 * n) // 4],
                        values[-1], sum(values) / n, tuple(values),
                    )  # fmt: skip
    finally:
        con.close()
    return out


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(round(x, 2))


def numeric_facts(db: Path) -> str:
    """For the proposal prompt only (never for training): the spread of each numeric column,
    so proposed cut-offs fall inside the data and apart (pilot 1, 27 Nov: empty, too close)."""
    lines = [
        f"{t}.{c}: {s.n} values, from {_num(s.lo)} to {_num(s.hi)}, quartiles {_num(s.q1)} / "
        f"{_num(s.median)} / {_num(s.q3)}, average {round(s.avg, 2)}"
        for (t, c), s in column_stats(db).items()
    ]
    return "\n".join(lines[:MAX_FACT_LINES])


_COMPARISONS = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ)


def _number(node: exp.Expression) -> float | None:
    if isinstance(node, exp.Neg):
        inner = _number(node.this)
        return None if inner is None else -inner
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return float(node.this)
        except ValueError:
            return None
    return None


def _cutoffs(sql: str) -> tuple[list[tuple[str, bool, float]], list[float]] | None:
    """((key, is_column, number) for each comparison or BETWEEN of an expression with a number,
    every number in the query); None if unparsable. The key is a column's name, or the
    expression's SQL for an aggregate or arithmetic (mle-reviewer: HAVING count(*) > 1)."""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return None
    found: list[tuple[str, bool, float]] = []

    def add(side: exp.Expression, value: float) -> None:
        if isinstance(side, exp.Column):
            found.append((side.name.lower(), True, value))
        else:
            found.append((side.sql(dialect="sqlite").lower(), False, value))

    for node in root.find_all(*_COMPARISONS):
        left, right = node.this, node.expression
        for side, other in ((left, right), (right, left)):
            value = _number(other)
            if value is not None and _number(side) is None:
                add(side, value)
                break
    for between in root.find_all(exp.Between):
        for bound in (between.args.get("low"), between.args.get("high")):
            value = _number(bound) if bound is not None else None
            if value is not None:
                add(between.this, value)
    numbers = [v for n in root.find_all(exp.Literal, exp.Neg) if (v := _number(n)) is not None
               and not isinstance(n.parent, exp.Neg)]  # fmt: skip
    limit = root.args.get("limit")
    if limit is not None and (v := _number(limit.expression)) is not None:
        numbers.remove(v)
    return found, numbers


def _share_between(values: Sequence[float], x: float, y: float) -> float:
    lo, hi = min(x, y), max(x, y)
    return sum(lo < v <= hi for v in values) / len(values) if values else 1.0


def threshold_problem(db: Path, a: str, b: str) -> str | None:
    """Two cut-offs a person would offer (pilot 1: 157 vs 160, 'less than 1'): no cut-off of 0
    or 1; on a column shared by both readings, at least ``MIN_GAP`` of its values lie between
    the two; on an aggregate, the two differ by at least 2 and by half the smaller. Numbers the
    readings differ in that are not cut-offs fail closed."""
    ca, cb = _cutoffs(a), _cutoffs(b)
    if ca is None or cb is None:
        return "cut-offs unreadable"
    (cuts_a, nums_a), (cuts_b, nums_b) = ca, cb
    if any(v in (0.0, 1.0) for _, _, v in cuts_a + cuts_b):
        return "cut-off 0 or 1"
    classified = {v for _, _, v in cuts_a + cuts_b}
    differing = (Counter(nums_a) - Counter(nums_b)) + (Counter(nums_b) - Counter(nums_a))
    if any(v not in classified for v in differing):
        return "cut-off not readable"
    stats = column_stats(db)
    names = Counter(c for _, c in stats)
    values = {c: st.values for (_, c), st in stats.items() if names[c] == 1}  # unambiguous only
    keys = {k for k, _, _ in cuts_a} & {k for k, _, _ in cuts_b}
    for key in sorted(keys):
        xs = {v for k, _, v in cuts_a if k == key}
        ys = {v for k, _, v in cuts_b if k == key}
        pairs = [(x, y) for x in xs - ys for y in ys - xs]
        if not pairs:
            continue
        column = next(c for k, c, _ in cuts_a if k == key)
        for x, y in pairs:
            if column:
                if key in values and _share_between(values[key], x, y) < MIN_GAP:
                    return "cut-offs too close"
            elif abs(x - y) < max(2.0, 0.5 * min(abs(x), abs(y))):
                return "cut-offs too close"
    return None


def _aggregate_only(root: exp.Expr) -> bool:
    """One row by construction: an aggregate with no GROUP BY (count(*) WHERE x > 400)."""
    if not isinstance(root, exp.Select) or root.find(exp.Group) is not None:
        return False
    return any(e.find(exp.AggFunc) is not None for e in root.expressions)


def _rows_problem(db: Path, reading: _Reading) -> str | None:
    """A threshold reading keeps some rows and leaves some out (pilot 1: 'rank 25 or higher'
    matched every film); a single aggregate row is allowed."""
    try:
        root = sqlglot.parse_one(reading.target, read="sqlite")
    except SqlglotError:
        return "row count unreadable"
    if _aggregate_only(root):
        return None
    if len(reading.result.rows) < MIN_ROWS:
        return "too few rows"
    if len(reading.tables) == 1 and root.find(exp.Group) is None:
        try:
            count = f"SELECT count(*) FROM {_q(reading.tables[0])}"  # noqa: S608 - a schema name
            total = int(str(run_read(db, count).rows[0][0]))
        except ReadRefused:
            return "row count unreadable"
        if len(reading.result.rows) >= total:
            return "matches every row"
    return None


def rows_apart(a: ReadResult, b: ReadResult) -> bool:
    """Two threshold readings differ by at least 2 rows, or 10% of the larger (one row apart
    is a coincidence of the data, not two meanings); single aggregate rows only need to differ."""
    ra, rb = Counter(map(tuple, a.rows)), Counter(map(tuple, b.rows))
    if len(a.rows) == len(b.rows) == 1:
        return ra != rb
    apart = sum(((ra - rb) + (rb - ra)).values())
    return apart >= max(2, 0.1 * max(len(a.rows), len(b.rows)))


def _resolve(key: exp.Expression, root: exp.Select) -> exp.Expression | None:
    """An ORDER BY key as an expression over the source rows: ordinals and aliases resolved;
    None if an ordinal is out of range."""
    if isinstance(key, exp.Literal) and not key.is_string:
        index = int(key.this) - 1
        if not 0 <= index < len(root.expressions):
            return None
        chosen: exp.Expression = root.expressions[index]
        return chosen.this if isinstance(chosen, exp.Alias) else chosen
    aliases: dict[str, exp.Expression] = {
        e.alias.lower(): e.this for e in root.expressions if isinstance(e, exp.Alias)
    }
    if isinstance(key, exp.Column) and not key.table and key.name.lower() in aliases:
        return aliases[key.name.lower()]
    return key


def tie_at_top(db: Path, sql: str) -> bool:
    """A top-1 reading whose first two rows are equal on every ORDER BY key, so LIMIT 1 picks one
    at random (pilot 1: folk and pop tied at 9). Fails closed (True) when the check cannot run
    or the reading uses OFFSET."""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return True
    if not isinstance(root, exp.Select):
        return False
    limit = root.args.get("limit")
    order = root.args.get("order")
    if limit is None or order is None or limit.expression.sql() != "1":
        return False
    if root.args.get("offset") is not None:
        return True
    keys = [_resolve(o.this, root) for o in order.expressions]
    if any(k is None for k in keys):
        return True
    probe = root.copy()
    probe.set("expressions", [k.copy() for k in keys if k is not None])
    ordered = []
    for o, k in zip(order.expressions, keys, strict=True):
        copy = o.copy()
        copy.set("this", k.copy() if k is not None else None)
        ordered.append(copy)
    probe.set("order", exp.Order(expressions=ordered))
    probe.set("limit", exp.Limit(expression=exp.Literal.number(2)))
    probe.set("distinct", None)  # DISTINCT would fold the tied keys into one row
    try:
        rows = run_read(db, probe.sql(dialect="sqlite")).rows
    except ReadRefused:
        return True
    return len(rows) == 2 and rows[0] == rows[1]


def _phrase_pattern(phrase: str) -> str:
    """Each word of a column-name phrase, in order, allowing a plural."""
    return r"\b" + r"\s+".join(re.escape(w) + r"(?:e?s)?" for w in phrase.split()) + r"\b"


def column_phrases(db: Path) -> list[str]:
    """Names of two or more words (snake_case, CamelCase) as plain phrases: 'share in percent'
    in a question is the column Share_in_percent, not a person's words."""
    out: set[str] = set()
    for table in read_schema(db):
        for name in (table.name, *(c.name for c in table.columns)):
            split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
            split = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", split)
            words = re.findall(r"[a-z0-9]+", split.lower())
            if len(words) >= 2:
                out.add(" ".join(words))
    return sorted(out)


@dataclass(frozen=True)
class Proposal:
    question: str
    a_question: str
    a_sql: str
    b_question: str
    b_sql: str
    clarify: str


def parse_proposals(text: str) -> list[Proposal]:
    """Complete blocks in order; a block missing a field is skipped."""
    out: list[Proposal] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        for prefix, name in _FIELDS.items():
            if stripped.upper().startswith(prefix):
                if name == "question":
                    current = {}
                current[name] = " ".join(stripped[len(prefix) :].split())
                break
        if len(current) == len(_FIELDS) and all(current.values()):
            out.append(Proposal(**current))
            current = {}
    return out


def cue_problem(question: str) -> str | None:
    match = _CUE.search(question)
    return match.group(0) if match else None


def _text_problem(text: str) -> str | None:
    if _SQL_IN_TEXT.search(text) or _SQL_WORDS.search(text) or _SQL_KEYWORDS.search(text):
        return "SQL words"
    return None


def _question_problem(p: Proposal) -> str | None:
    if (cue := cue_problem(p.question)) is not None:
        return f"cue phrase: {cue}"
    hard = [n for n in question_problems(p.question) if n in HARD]
    if hard:
        return f"lint: {', '.join(hard)}"
    if (problem := _text_problem(p.question)) is not None:
        return problem
    if len(p.question.split()) > MAX_QUESTION_WORDS:
        return "vague question long"
    for role, specific in (("a", p.a_question), ("b", p.b_question)):
        if fuzz.ratio(_wording(p.question), _wording(specific)) >= NEAR_COPY:
            return f"vague question too close to reading {role}"
    c = p.clarify
    if (
        not c.endswith("?")
        or len(c) > MAX_CLARIFY_CHARS
        or len(c.split()) > MAX_CLARIFY_WORDS
        or not _clean_text(c)
        or _text_problem(c)
    ):
        return "clarify rejected"
    for role, specific, sql in (("a", p.a_question, p.a_sql), ("b", p.b_question, p.b_sql)):
        hard = [n for n in question_problems(specific, string_values(sql)) if n in HARD]
        if hard:
            return f"reading {role}: lint: {', '.join(hard)}"
        if (problem := _text_problem(specific)) is not None:
            return f"reading {role}: {problem}"
    if not names_both(p):
        return "clarify does not name the choice"
    return None


@dataclass(frozen=True)
class _Reading:
    target: str
    tables: tuple[str, ...]
    result: ReadResult

    @property
    def ordered(self) -> bool:
        return "ORDER BY" in self.target.upper()


def _verify(db: Path, question: str, sql: str) -> _Reading | str:
    """The reading as a training target, or why it cannot be one (all SQL runs through the
    gate and the read-only executor)."""
    try:
        target = normalise(sql, names_of(db))
    except NormaliseError as exc:
        return f"normalise: {exc}"
    try:
        decision = gate.check(target, gate_schema(db))
    except gate.GateRejected as exc:
        return f"gate: {exc.reason}"
    if decision.kind != "read":
        return "not a read"
    if any(isinstance(e, exp.Star) for e in _top_select_or_none(target)):
        return "select star"
    problem = habit_problem(target)
    if problem:
        return problem
    try:
        result = run_read(db, target)
    except ReadRefused as exc:
        return f"does not run: {exc}"
    if not result.rows:
        return "empty result"
    if result.truncated:
        return "result truncated"
    if not values_grounded(question, target):
        return "values not stated"
    return _Reading(target, tuple(sorted(decision.tables_read - decision.cte_names)), result)


def distinct_only(a: str, b: str) -> bool:
    """The two readings differ only by DISTINCT (a join's duplicates, not two meanings; smoke
    run, 27 Nov). A pair that cannot be parsed counts as one (fail closed)."""
    try:
        trees = [sqlglot.parse_one(sql, read="sqlite") for sql in (a, b)]
    except SqlglotError:
        return True
    for tree in trees:
        for node in list(tree.find_all(exp.Distinct)):
            if node.expressions:  # count(DISTINCT x) -> count(x)
                node.replace(node.expressions[0])
        for select in tree.find_all(exp.Select):
            select.set("distinct", None)
    return trees[0].sql(dialect="sqlite").lower() == trees[1].sql(dialect="sqlite").lower()


JUDGE_SYSTEM = """You judge requests to a database. Given its tables and a user's request,
decide whether a careful analyst would answer it directly with one query, or would first ask
the user what they mean because the request has two or more sensible readings that give
different answers.
Reply with one word: ANSWER or ASK."""
_STOP = frozenset(
    re.findall(
        r"\w+",
        "a an the of to in on for by and or with is are be was were do does did how many much "
        "what which who whom whose when where each every all any per have has had there their "
        "its it as at from than that this these those only most highest largest biggest top best "
        "greatest lowest least fewest smallest",
    )
)


def _judge(teacher: Teacher, schema: str, question: str, seed: int) -> str:
    """'ask', 'answer' or 'unclear': a plain judgement on the vague question (mle-reviewer, 27
    Nov: drops vague-looking questions with only one sensible reading). Not the run-time
    prompt, so it does not reward cue phrases the way the v2 self-check did."""
    reply = teacher.chat(JUDGE_SYSTEM, f"Tables:\n{schema}\n\nRequest: {question}",
                         temperature=0.0, seed=seed).strip().upper()  # fmt: skip
    words = re.findall(r"[A-Z]+", reply)
    if words[:1] == ["ASK"]:
        return "ask"
    if words[:1] == ["ANSWER"]:
        return "answer"
    return "unclear"


def _stem(word: str) -> str:
    for suffix in ("ies", "es", "s", "ing", "ed", "ful", "ly"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            word = word[: -len(suffix)]
            break
    return word[:5]


def _tokens(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z0-9.]+", text.lower()) if w not in _STOP}


def names_both(p: Proposal) -> bool:
    """The clarifying question names each reading (a cut-off, a measure), not just "Can you be
    more specific?" (mle-reviewer M1): for each reading, a word only that reading has, if it
    has one. Words are compared by a rough stem, so plurals and word forms count, and
    superlatives ("most", "highest") do not set a reading apart (re-review)."""
    said = _tokens(p.clarify)
    a, b, vague = _tokens(p.a_question), _tokens(p.b_question), _tokens(p.question)
    return all(not own or own & said for own in (a - b - vague, b - a - vague))


def _round_trip(
    teacher: Teacher, db: Path, schema: str, question: str, own: _Reading, other: _Reading,
    seed: int,
) -> tuple[str, str]:  # fmt: skip
    """('', sql) if the question comes back to its own reading, else (reason, sql)."""
    back = parse_statements(
        teacher.chat(
            ROUND_TRIP_SYSTEM,
            f"Database schema:\n{schema}\n\nRequest: {question}",
            temperature=0.0,
            seed=seed,
        )  # fmt: skip
    )
    if len(back) != 1:
        return "differs", ""
    try:
        got = run_read(db, back[0])
    except ReadRefused:
        return "differs", back[0]
    order = own.ordered or other.ordered
    if compare_read(got, [own.result], order_matters=order).correct:
        return "", back[0]
    if compare_read(got, [other.result], order_matters=order).correct:
        return "gives the other reading", back[0]
    return "differs", back[0]


def _check_kind(teacher: Teacher, db: Path, question: str, seed: int) -> str:
    system, user = build_prompt(db, question)
    try:
        return parse_action(teacher.chat(system, user, temperature=0.0, seed=seed)).kind
    except OutputContractError:
        return "contract broken"


def _keys(question: str, a: str, b: str) -> tuple[str, str]:
    return _wording(question), json.dumps(sorted([a, b]))


def check_group(
    teacher: Teacher,
    db: Path,
    data_root: Path,
    schema: str,
    p: Proposal,
    group: str,
    kind: str,
    seen: set[str],
    *,
    seed: int,
) -> list[Example] | Dropped:
    """[clarify, read a, read b] for a proposal that passes every check, else why not.
    ``seen`` holds the wording of kept vague questions and their reading pairs."""

    def drop(reason: str, detail: str = "") -> Dropped:
        return Dropped(group, db.stem, p.question, f"{p.a_sql} || {p.b_sql}", reason,
                       detail or f"{p.a_question} || {p.b_question} || {p.clarify}")  # fmt: skip

    if (problem := _question_problem(p)) is not None:
        return drop(problem)
    lowered = " ".join(re.findall(r"[a-z0-9]+", p.question.lower()))
    phrase = next(
        (ph for ph in column_phrases(db) if re.search(_phrase_pattern(ph), lowered)), None
    )
    if phrase is not None:
        return drop(f"column name in question: {phrase}")
    if _wording(p.question) in seen:
        return drop("duplicate")
    readings: list[_Reading] = []
    for role, question, sql in (("a", p.a_question, p.a_sql), ("b", p.b_question, p.b_sql)):
        verified = _verify(db, question, sql)
        if isinstance(verified, str):
            return drop(f"reading {role}: {verified}")
        readings.append(verified)
    a, b = readings
    if distinct_only(a.target, b.target):
        return drop("readings differ only by DISTINCT")
    if compare_read(a.result, [b.result], order_matters=a.ordered or b.ordered).correct:
        return drop("readings give the same result")
    for role, r in (("a", a), ("b", b)):
        if kind == "measure" and tie_at_top(db, r.target):
            return drop(f"reading {role}: tie at the top")
        if kind == "threshold" and (rows := _rows_problem(db, r)) is not None:
            return drop(f"reading {role}: {rows}")
    if kind == "threshold" and (cut := threshold_problem(db, a.target, b.target)) is not None:
        return drop(cut)
    if kind == "threshold" and not rows_apart(a.result, b.result):
        return drop("readings one row apart")
    question_key, pair_key = _keys(p.question, a.target, b.target)
    if pair_key in seen:
        return drop("duplicate")
    judged = _judge(teacher, schema, p.question, seed + 3)
    if judged != "ask":
        return drop(f"judge says {judged}")
    trips: list[str] = []
    for role, question, own, other in (("a", p.a_question, a, b), ("b", p.b_question, b, a)):
        reason, sql = _round_trip(teacher, db, schema, question, own, other, seed + 1)
        if reason:
            return drop(f"round trip of reading {role} {reason}", sql[:300])
        trips.append(sql)
    check = _check_kind(teacher, db, p.question, seed + 2)
    db_path = db.resolve().relative_to(data_root.resolve()).as_posix()
    seen.update((question_key, pair_key))
    common = {"group": group, "kind": kind, "prompt": PROMPT_VERSION}
    clarify = Example(
        id=f"{group}-c",
        source=SOURCE,
        db_id=db.stem,
        db_path=db_path,
        question=p.question,
        category="clarify",
        action="clarify",
        target=p.clarify,
        used_tables=tuple(sorted(set(a.tables) | set(b.tables))),
        meta={
            **common,
            "role": "clarify",
            "check_kind": check,
            "readings": [a.target, b.target],
            "reading_questions": [p.a_question, p.b_question],
            "taxonomy": "1.2 unclear intent / 3.1 missing constraint",
        },  # fmt: skip
    )
    reads = [
        Example(
            id=f"{group}-{role}",
            source=SOURCE,
            db_id=db.stem,
            db_path=db_path,
            question=question,
            category="read",
            action="sql",
            target=r.target,
            used_tables=r.tables,
            meta={**common, "role": role, "round_trip_sql": trip},
        )
        for role, question, r, trip in (
            ("a", p.a_question, a, trips[0]),
            ("b", p.b_question, b, trips[1]),
        )
    ]
    return [clarify, *reads]


def config_digest(
    kinds: Sequence[str], per_call: int, per_database: int, seed: int, extra: Mapping[str, Any]
) -> str:
    """What a kept group depends on; a cache written under another digest is refused."""
    parts = {"propose": PROPOSE_SYSTEM, "kinds": {k: KINDS[k] for k in kinds},
             "round_trip": ROUND_TRIP_SYSTEM, "cue": _CUE.pattern, "sql": _SQL_KEYWORDS.pattern,
             "lint": [(n, p.pattern) for n, p in _LINT], "hard": sorted(HARD),
             "limits": [MAX_QUESTION_WORDS, MAX_CLARIFY_WORDS, MAX_CLARIFY_CHARS, NEAR_COPY,
                        MAX_FACT_LINES], "facts": "numeric-v2",
             "rules": ["distinct-only", "names-both", "judge", "cutoffs", "rows", "tie",
                       "column-phrase"], "min_gap": MIN_GAP, "min_rows": MIN_ROWS,
             "rounds": ROUNDS, "rules_v": "3.1b",
             "judge": JUDGE_SYSTEM, "stop": sorted(_STOP),
             "version": PROMPT_VERSION, "sample_rows": [3, 30],
             "per_call": per_call, "per_database": per_database, "seed": seed,
             **extra}  # fmt: skip
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _whole_groups(out: Path) -> list[dict[str, Any]]:
    """Kept rows with a torn last line and any incomplete group (a stop mid-write) removed."""
    rows = _complete_rows(out)
    roles: dict[str, set[str]] = {}
    for r in rows:
        roles.setdefault(str(r["meta"]["group"]), set()).add(str(r["meta"]["role"]))
    whole = [r for r in rows if roles[str(r["meta"]["group"])] == {"clarify", "a", "b"}]
    if len(whole) != len(rows):
        _replace(out, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in whole))
    return whole


def _replace(path: Path, text: str) -> None:
    """Write a whole file so that a crash leaves the old one or the new one, never half."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


ROUNDS = {"measure": 2}  # two proposal calls per database for measure (pilot 1: 2 of 20)


def _reason_key(reason: str) -> str:
    """A drop reason without its detail; 'reading a: x' and 'reading b: x' count together."""
    parts = reason.split(": ")
    if parts[0] in ("reading a", "reading b") and len(parts) > 1:
        return f"reading: {parts[1]}"
    return parts[0]


def generate(
    teacher: Teacher,
    dbs: Sequence[Path],
    data_root: Path,
    out: Path,
    *,
    target_per_kind: int,
    config: Mapping[str, Any],
    kinds: Sequence[str] = tuple(KINDS),
    per_call: int = 4,
    per_database: int = 2,
    seed: int = 0,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """Propose and check groups per (database, kind) until each kind has ``target_per_kind``
    groups; resumable, and refuses a cache written under another configuration."""
    started = time.monotonic()
    digest = config_digest(kinds, per_call, per_database, seed, config)
    out.parent.mkdir(parents=True, exist_ok=True)
    config_path = out.with_name(f"{out.stem}_config.json")
    if config_path.exists():
        if json.loads(config_path.read_text()).get("config") != digest:
            raise ValueError(f"{out.name} was written under another config; move it aside")
    elif out.exists() and out.read_text().strip():
        raise ValueError(f"{out.name} has no config record; move it aside")
    _replace(config_path, json.dumps({"config": digest}) + "\n")
    out.touch()
    dropped_path = out.with_name(f"{out.stem}_dropped.jsonl")
    progress_path = out.with_name(f"{out.stem}_progress.txt")
    _complete_rows(dropped_path)
    done = set(_read_lines(progress_path))
    seen: set[str] = set()
    per_kind: Counter[str] = Counter()
    kept_units: Counter[str] = Counter()
    for r in _whole_groups(out):
        if r["meta"]["role"] == "clarify":
            kept_units[str(r["meta"].get("unit", ""))] += 1
            a_sql, b_sql = r["meta"]["readings"]
            seen.update(_keys(str(r["question"]), a_sql, b_sql))
            per_kind[str(r["meta"]["kind"])] += 1
    timed_out = False
    for db in dbs:
        if timed_out:
            break
        schema, rows_text = "", ""
        units = [(kind, rnd) for kind in kinds for rnd in range(ROUNDS.get(kind, 1))]
        for kind, rnd in units:
            unit = f"{db.stem}|{kind}|{rnd}"
            if unit in done or per_kind[kind] >= target_per_kind:
                continue
            if max_seconds is not None and time.monotonic() - started >= max_seconds:
                timed_out = True
                break
            if not schema:
                schema = render(read_schema(db))
                rows_text = sample_rows(db, per_table=3, max_chars=30)
                facts = numeric_facts(db)
                if facts:
                    rows_text += f"\n\nNumeric columns:\n{facts}"
            unit_seed = seed * 1000 + zlib.crc32(unit.encode()) % 1000
            proposals = parse_proposals(
                teacher.chat(
                    PROPOSE_SYSTEM.format(instruction=KINDS[kind], n=per_call),
                    f"Database schema:\n{schema}\n\nSample rows:\n{rows_text}",
                    temperature=0.8,
                    seed=unit_seed,
                )  # fmt: skip
            )
            kept_here = kept_units[unit]  # a resumed unit keeps its cap
            for k, p in enumerate(proposals[:per_call]):
                if kept_here >= per_database or per_kind[kind] >= target_per_kind:
                    break
                # the question's hash keeps ids unique when a resumed unit proposes again
                tag = zlib.crc32(_wording(p.question).encode()) % 1_000_000
                group = f"clarread-{db.stem}-{kind}-{rnd}{k}-{tag:06d}"
                result = check_group(teacher, db, data_root, schema, p, group, kind, seen,
                                     seed=unit_seed)  # fmt: skip
                if isinstance(result, list):
                    rows = [replace(e, meta={**e.meta, "unit": unit}) for e in result]
                    with out.open("a", encoding="utf-8") as f:
                        f.write("".join(e.to_json() + "\n" for e in rows))
                    per_kind[kind] += 1
                    kept_here += 1
                    kept_units[unit] += 1
                else:
                    _append(dropped_path, json.dumps(result.__dict__, ensure_ascii=False))
            _append(progress_path, unit)
            done.add(unit)
    kept = _complete_rows(out)
    reasons = Counter(_reason_key(json.loads(line)["reason"]) for line in _read_lines(dropped_path))
    checks = Counter(str(r["meta"]["check_kind"]) for r in kept if r["meta"]["role"] == "clarify")
    return {
        "groups": sum(per_kind.values()),
        "by_kind": dict(per_kind),
        "target_per_kind": target_per_kind,
        "dropped": dict(reasons),
        "check_kinds": dict(checks),
        "units_done": len(done),
        "databases_used": len({str(r["db_id"]) for r in kept}),
        "databases_tried": len({u.split("|")[0] for u in done}),
        "stopped_at_time_limit": timed_out,
        "config": digest,
    }
