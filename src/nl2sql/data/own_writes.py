"""Own write examples, generated statement first (PLAN.md §5 "Write queries, own"; slice 3.4).

Public write data is thin on schema changes, multi-table writes and writes that need a
subquery. These are generated on Spider train databases with a larger local teacher model
(qwen2.5-coder:14b, PLAN.md §5 "Teacher") in OmniSQL's order, SQL first:
1. the teacher proposes statements of one category for a schema plus a few sample rows;
2. each statement is normalised, gated, must be a write of the kinds the category asks for,
   and must change the database on a scratch copy (all through the executor);
3. the teacher writes the user's request from the verified statement; every value the
   statement uses must be stated in it (nl2sql.data.gretel.values_grounded);
4. round trip: a separate call turns the request back into SQL, which must leave the
   database in exactly the same state; otherwise the request is ambiguous or wrong and the
   example is dropped.
Teacher output is model output: it reaches a database only through ``run_on_scratch_copy``.
Generation appends to its output as it goes and records finished (database, category, round)
units, so it can be stopped (memory guard) and resumed without redoing work.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import sqlglot
from sqlglot import exp

from nl2sql import gate
from nl2sql.data.gretel import changed_parts, values_grounded
from nl2sql.data.records import Dropped, Example
from nl2sql.data.schema_text import _clean_text, _open, _q, read_schema, render
from nl2sql.data.spider import gate_schema, names_of
from nl2sql.data.sqlnorm import NormaliseError, normalise
from nl2sql.executor.db_state import DbState, snapshot
from nl2sql.executor.sqlite_scratch import ScratchRefused, run_on_scratch_copy
from nl2sql.executor.tiers import assign_tier


class Teacher(Protocol):
    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str: ...


@dataclass(frozen=True)
class Category:
    instruction: str
    kinds: frozenset[str]


CATEGORIES: dict[str, Category] = {
    "schema": Category(
        "a schema change: CREATE TABLE for a new table linked to an existing one by a "
        "foreign key, ALTER TABLE ... ADD COLUMN with a sensible type, ALTER TABLE ... RENAME "
        "COLUMN, CREATE INDEX, or DROP INDEX / DROP TABLE on something that exists. Mix them.",
        frozenset({"schema"}),
    ),
    "multi_table": Category(
        "a data change that needs a second table: INSERT INTO ... SELECT ... FROM another "
        "table, UPDATE ... WHERE ... IN (SELECT ... FROM another table), or DELETE ... WHERE "
        "... IN (SELECT ... FROM another table or a join).",
        frozenset({"insert", "update", "delete"}),
    ),
    "subquery": Category(
        "an UPDATE or DELETE whose condition or new value needs a subquery or an aggregate, "
        "for example setting a value from an average, or deleting rows above a maximum.",
        frozenset({"update", "delete"}),
    ),
    "plain": Category(
        "a single-table INSERT, UPDATE or DELETE that names specific values from the sample "
        "rows (UPDATE and DELETE always with a WHERE clause).",
        frozenset({"insert", "update", "delete"}),
    ),
    # INSERT top-up (17 Nov, user: "Please start do it"): the first run kept 53 inserts of
    # 1,001, mostly because proposed rows reused existing keys or pointed at missing parents.
    "insert_rows": Category(
        "an INSERT of one to three new rows into one table, with a value for every column. "
        "Use the next free ids given below for integer primary keys, and for a foreign key "
        "use a key that exists in the sample rows. Mix one-row and several-row inserts.",
        frozenset({"insert"}),
    ),
    "insert_select": Category(
        "an INSERT INTO one table ... SELECT ... FROM another table (or a join), copying or "
        "deriving rows, with a WHERE that names values from the sample rows. New integer "
        "primary keys must not clash: offset them past the next free id given below.",
        frozenset({"insert"}),
    ),
}
DEFAULT_CATEGORIES = ("schema", "multi_table", "subquery", "plain")
INSERT_CATEGORIES = ("insert_rows", "insert_select")

PROPOSE_SYSTEM = """You propose SQLite write statements for building training data.
Given a database schema and sample rows, propose {n} different statements of this kind:
{instruction}
Rules: SQLite syntax only. One statement per line, each line starting with "SQL: ". Use only
tables and columns from the schema. When a statement filters rows, use values that appear in
the sample rows, so that it really changes something. No comments and no explanations."""

QUESTION_SYSTEM = """You write the user request that a SQL statement carries out.
Rules: one line of plain English, as a person who does not know SQL would type it. State every
value the statement uses exactly as written in it (names, numbers, dates, text). Do not write
SQL. Name tables and columns in plain words where you can. Reply with the request only."""

ROUND_TRIP_SYSTEM = """You translate a user's request about a SQLite database into SQL.
Reply with exactly one line: SQL: <one SQLite statement on a single line>"""

_SQL_LINE = re.compile(r"^\s*SQL:\s*(.+?)\s*$")
_SQL_IN_TEXT = re.compile(r"\b(select|insert into|update \w+ set|delete from|alter table)\b", re.I)


def parse_statements(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        match = _SQL_LINE.match(line)
        if match and match.group(1):
            out.append(match.group(1))
    return out


def sample_rows(db_path: Path, per_table: int = 3, max_chars: int = 30) -> str:
    """A few rows per table for the teacher's prompt only (never for training)."""
    con = _open(db_path)
    try:
        lines = []
        for table in read_schema(db_path):
            rows = con.execute(f"select * from {_q(table.name)} limit ?", (per_table,)).fetchall()  # noqa: S608
            for row in rows:
                cells = tuple(
                    v if isinstance(v, int | float) or v is None
                    else (v[:max_chars] if isinstance(v, str) and _clean_text(v) else "?")
                    for v in row
                )  # fmt: skip
                lines.append(f"{table.name}: {cells!r}")
        return "\n".join(lines)
    finally:
        con.close()


def next_free_ids(db_path: Path) -> str:
    """For each table with a single integer primary key, one past its largest value."""
    con = _open(db_path)
    try:
        lines = []
        for table in read_schema(db_path):
            keys = [c for c in table.columns if c.primary_key]
            if len(keys) != 1 or affinity(keys[0].type) != "INTEGER":
                continue
            top = con.execute(f"select max({_q(keys[0].name)}) from {_q(table.name)}").fetchone()  # noqa: S608
            value = top[0] if top and isinstance(top[0], int) else 0
            lines.append(f"{table.name}.{keys[0].name}: next free {value + 1}")
        return "\n".join(lines)
    finally:
        con.close()


@dataclass(frozen=True)
class Verified:
    target: str
    decision: gate.GateDecision
    after: DbState
    changed: list[str]


def verify_statement(db: Path, sql: str) -> Verified | str:
    """The statement as a training target, or the reason it cannot be one."""
    try:
        target = normalise(sql, names_of(db))
    except NormaliseError as exc:
        return f"normalise: {exc}"
    try:
        decision = gate.check(target, gate_schema(db))
    except gate.GateRejected as exc:
        return f"gate: {exc.reason}"
    if decision.kind == "read":
        return "not a write"
    try:
        after = run_on_scratch_copy(db, target)
    except ScratchRefused as exc:
        return f"does not run: {exc}"
    changed = changed_parts(snapshot(db), after)
    if not changed:
        return "no change"
    return Verified(target, decision, after, changed)


def affinity(declared: str) -> str:
    """SQLite's column affinity rules (datatype3.html §3.1): INT and INTEGER are the same."""
    t = declared.upper()
    if "INT" in t:
        return "INTEGER"
    if any(k in t for k in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in t or not t:
        return "BLOB"
    if any(k in t for k in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def _schema_by_affinity(state: DbState) -> tuple[Any, ...]:
    out: list[Any] = []
    for entry in state.schema:
        item: Any = entry
        if item and item[0] == "table" and len(item) > 2:
            columns = tuple((c[0], affinity(str(c[1])), *c[2:]) for c in item[2])
            item = (item[0], item[1], columns, *item[3:])
        out.append(item)
    return tuple(out)


def same_effect(a: DbState, b: DbState) -> bool:
    """The same resulting database; column types compared by affinity, not spelling."""
    differing = changed_parts(a, b)
    if not differing:
        return True
    if differing != ["schema"]:
        return False
    return _schema_by_affinity(a) == _schema_by_affinity(b)


def structure_matches(category: str, verified: Verified) -> bool:
    """The category is a fact about the statement, not the teacher's claim."""
    d = verified.decision
    tables = (d.tables_read | d.tables_written) - d.cte_names
    if category == "multi_table":
        return len(tables) >= 2
    if category == "subquery":
        root = sqlglot.parse_one(verified.target, read="sqlite")
        return root.find(exp.Subquery) is not None or root.find(exp.AggFunc) is not None
    if category in ("plain", "insert_rows"):
        return len(tables) == 1
    if category == "insert_select":
        return len(tables) >= 2
    return True


def _append(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8") as out:
        out.write(line + "\n")  # one write per record; a torn tail is cut on resume
        out.flush()


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def generate(
    teacher: Teacher,
    dbs: Sequence[Path],
    data_root: Path,
    out: Path,
    *,
    target: int,
    categories: Sequence[str] | None = None,
    rounds: int = 3,
    per_call: int = 5,
    seed: int = 0,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """``max_seconds`` stops before the next unit once that much time has passed (resumable)."""
    started = time.monotonic()
    timed_out = False
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch()
    dropped_path = out.with_name(f"{out.stem}_dropped.jsonl")
    progress_path = out.with_name(f"{out.stem}_progress.txt")
    from nl2sql.data.clarify_refuse import _complete_rows

    done = set(_read_lines(progress_path))
    kept_rows = _complete_rows(out)
    _complete_rows(dropped_path)
    kept_count = len(kept_rows)
    seen = {str(r["target"]) for r in kept_rows}
    names = list(categories or DEFAULT_CATEGORIES)
    per_category = Counter(str(r["meta"]["teacher_category"]) for r in kept_rows)
    quota = -(-target // len(names))  # each category gets an equal share of the target
    for r in range(rounds):
        for db in dbs:
            schema = render(read_schema(db))
            rows = sample_rows(db)
            ids = next_free_ids(db) if set(names) & set(INSERT_CATEGORIES) else ""
            for name in names:
                unit = f"{db.stem}|{name}|{r}"
                if unit in done or kept_count >= target or per_category[name] >= quota:
                    continue
                if max_seconds is not None and time.monotonic() - started >= max_seconds:
                    timed_out = True
                    break
                spec = CATEGORIES[name]
                extra = f"\n\nNext free ids:\n{ids}" if spec.kinds == {"insert"} and ids else ""
                proposals = parse_statements(
                    teacher.chat(
                        PROPOSE_SYSTEM.format(n=per_call, instruction=spec.instruction),
                        f"Database schema:\n{schema}\n\nSample rows:\n{rows}{extra}",
                        temperature=0.8,
                        seed=seed * 1000 + r,
                    )
                )
                for k, sql in enumerate(proposals[:per_call]):
                    example_id = f"own-{db.stem}-{name}-r{r}-{k}"
                    result = _one(teacher, db, data_root, schema, sql, example_id, name, spec,
                                  seen, seed)  # fmt: skip
                    if isinstance(result, Example):
                        _append(out, result.to_json())
                        seen.add(result.target)
                        kept_count += 1
                        per_category[name] += 1
                    else:
                        _append(dropped_path, json.dumps(result.__dict__, ensure_ascii=False))
                _append(progress_path, unit)
                done.add(unit)
    reasons = Counter(
        json.loads(line)["reason"].split(":")[0] for line in _read_lines(dropped_path)
    )
    return {
        "kept": kept_count,
        "by_category": dict(per_category),
        "quota_per_category": quota,
        "dropped": dict(reasons),
        "units_done": len(done),
        "stopped_at_time_limit": timed_out,
    }


def _one(
    teacher: Teacher,
    db: Path,
    data_root: Path,
    schema: str,
    sql: str,
    example_id: str,
    category: str,
    spec: Category,
    seen: set[str],
    seed: int,
) -> Example | Dropped:
    def drop(reason: str, question: str = "") -> Dropped:
        return Dropped(example_id, db.stem, question, sql, reason)

    verified = verify_statement(db, sql)
    if isinstance(verified, str):
        return drop(verified)
    kind = verified.decision.kind
    if kind == "read" or kind not in spec.kinds:  # verify_statement already refused reads
        return drop(f"kind not asked: {kind}")
    if not structure_matches(category, verified):
        return drop(f"structure not {category}")
    if verified.target in seen:
        return drop("duplicate statement")
    question = " ".join(
        teacher.chat(
            QUESTION_SYSTEM,
            f"Database schema:\n{schema}\n\nSQL: {verified.target}",
            temperature=0.3,
            seed=seed,
        ).split()
    ).strip("\"'")
    if not question or _SQL_IN_TEXT.search(question):
        return drop("question empty or written as SQL", question)
    if not values_grounded(question, verified.target):
        return drop("values not in question", question)
    back = parse_statements(
        teacher.chat(
            ROUND_TRIP_SYSTEM,
            f"Database schema:\n{schema}\n\nRequest: {question}",
            temperature=0.0,
            seed=seed,
        )  # fmt: skip
    )
    if len(back) != 1:
        return drop("round trip gave no statement", question)
    again = verify_statement(db, back[0])
    if isinstance(again, str) or not same_effect(verified.after, again.after):
        return drop(f"round trip differs: {back[0][:150]}", question)
    return Example(
        id=example_id,
        source="own-write",
        db_id=db.stem,
        db_path=db.resolve().relative_to(data_root.resolve()).as_posix(),
        question=question,
        category="write",
        action="sql",
        target=verified.target,
        write_kind=kind,
        used_tables=tuple(
            sorted(
                (verified.decision.tables_read | verified.decision.tables_written)
                - verified.decision.cte_names
            )
        ),  # fmt: skip
        meta={
            "teacher_category": category,
            "tier": assign_tier(verified.decision).name,
            "changed": verified.changed,
            "has_where": verified.decision.has_where,
            "round_trip": True,
            "round_trip_sql": back[0],
        },
    )
