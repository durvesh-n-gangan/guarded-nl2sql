"""Clarify and refuse examples (PLAN.md §5 "Clarify and refuse"; slice 3.5).

PremiseSQL publishes only its code (no question data), so these are built from verified
Spider and write examples, following PremiseSQL's error taxonomy (MIT):
- ``missing_table`` (missing schema premise, refuse): a copy of the database without the one
  table the question needs. Skipped when another table holds every column the query uses,
  since then the question might still be answerable.
- ``duplicate_entity`` (ambiguity, clarify): a copy of the database with a second row matching
  the name the question gives. NOT used for training (slice 3.5 review): the prompt shows the
  schema, not the rows, so the twin's prompt equals the original example's prompt while the
  target differs (CLARIFY vs SQL), a contradiction the model cannot resolve. Kept as a
  possible evaluation slice for checks that need data access.
- ``teacher_rewrites`` (unclear intent / missing constraint -> clarify; outside knowledge ->
  refuse): the 14B teacher rewrites a question and writes the reply. Kept only if a separate
  call with the run-time prompt and output contract (nl2sql.e2e) answers with the same kind
  of action, and the rewrite is not a near copy of the source question.
Copies are made with SQLite's backup API from a read-only source and changed with fixed
statements written here (quoted identifiers, bound values), never model output.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import sqlglot
from rapidfuzz import fuzz
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.own_writes import _SQL_IN_TEXT, Teacher
from nl2sql.data.records import Dropped, Example
from nl2sql.data.schema_text import SchemaUnsafe, _clean_text, _q, read_schema, render
from nl2sql.e2e import build_messages
from nl2sql.executor.sqlite_read import ReadRefused, run_read

# The removed table is named only when the question itself names it; otherwise the reply
# names nothing the model cannot see in its prompt.
# Changed 17 Nov after the agent review: the old wording ("does not store anything about
# {thing}") overstated what was missing when other tables still mention the thing (e.g.
# Catalog_Contents after Catalogs is removed). The new wording claims only the missing part.
NAMED_TEMPLATES = (
    "The {thing} information this question needs is not in this database.",
    "This database does not hold the {thing} details needed to answer that.",
    "This database lacks the {thing} data this question asks for.",
)
OLD_NAMED_TEMPLATES = (
    "This database has no table about {thing}, so it cannot answer that.",
    "There is no {thing} data in this database.",
    "The database does not store anything about {thing}.",
)


def reword_refusal(target: str) -> str:
    """An old named refusal in the new wording (same template position, same thing)."""
    for index, template in enumerate(OLD_NAMED_TEMPLATES):
        head, tail = template.split("{thing}")
        if target.startswith(head) and target.endswith(tail) and len(target) > len(head + tail):
            thing = target[len(head) : len(target) - len(tail)]
            return NAMED_TEMPLATES[index].format(thing=thing)
    return target


GENERIC_TEMPLATES = (
    "None of the tables in this database hold the data this question asks about.",
    "This database does not store the information needed to answer that.",
    "The schema has no table or column for what this question asks.",
    "That information is not in this database.",
)
MAX_SOURCE_BYTES = 20_000_000
MAX_REPLY_CHARS = 300
_DROP = "drop"  # fixed keyword for the copy's own schema edits


class _StillAnswerable(Exception):
    pass


def _copy(src: Path, dst: Path) -> sqlite3.Connection:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.unlink(missing_ok=True)
    source = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
    con = sqlite3.connect(dst)
    try:
        source.backup(con)
    finally:
        source.close()
    con.execute("pragma trusted_schema=off")
    return con


def _rel(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _parse(sql: str) -> exp.Expr | None:
    try:
        return sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return None


def _drop(src: Example, prefix: str, reason: str, detail: str = "") -> Dropped:
    return Dropped(f"{prefix}-{src.id}", src.db_id, src.question, src.target, reason, detail)


def _names_in(question: str, name: str) -> bool:
    """The table's name (or its singular/plural) is a word of the question."""
    words = set(re.findall(r"[a-z0-9]+", question.lower()))
    parts = [p for p in re.split(r"[_\s]+", name.lower()) if p]
    forms = {w for p in parts for w in (p, p.rstrip("s"), p + "s")}
    return bool(words & forms)


def missing_table(
    src: Example, data_root: Path, built_root: Path, probe: Teacher | None = None
) -> Example | Dropped:
    """``probe``: a teacher asked, with the run-time prompt, to answer on the copy; if it
    writes SQL that runs there, the question may still be answerable and is dropped."""
    prefix = "refuse-missing"
    if len(src.used_tables) != 1:
        return _drop(src, prefix, "needs exactly one table")
    table = src.used_tables[0]
    db = data_root / src.db_path
    if db.stat().st_size > MAX_SOURCE_BYTES:
        return _drop(src, prefix, "source database too large to copy")
    try:
        tables = {t.name.lower(): t for t in read_schema(db)}
    except (SchemaUnsafe, sqlite3.Error) as exc:
        return _drop(src, prefix, f"schema unreadable: {exc}")
    if table not in tables or len(tables) < 2:
        return _drop(src, prefix, "table not found or nothing would remain")
    root = _parse(src.target)
    used = {c.name.lower() for c in root.find_all(exp.Column)} if root else set()
    used.discard("*")
    linked = {
        name
        for name, other in tables.items()
        if name != table
        and (
            any(ref.lower() == table for _, ref, _ in other.foreign_keys)
            or any(ref.lower() == name for _, ref, _ in tables[table].foreign_keys)
        )
    }
    for name, other in tables.items():
        columns = {c.name.lower() for c in other.columns}
        if name != table and used and used <= columns:
            return _drop(src, prefix, f"another table looks similar: {name}")
    if not used and linked:  # count(*) and the like: a linked table might stand in
        return _drop(src, prefix, f"no columns to compare and linked tables: {sorted(linked)[0]}")
    out_id = f"{prefix}-{src.id}"
    variant = built_root / "variants" / f"{out_id}.sqlite"
    real = tables[table].name
    try:
        con = _copy(db, variant)
        try:
            con.execute("pragma foreign_keys=off")
            for kind, name in con.execute(
                "select type, name from sqlite_master where type in ('view', 'trigger')"
            ).fetchall():
                con.execute(f"{_DROP} {kind} if exists {_q(str(name))}")  # may refer to it
            con.execute(f"{_DROP} table {_q(real)}")
            con.commit()
        finally:
            con.close()
        if probe is not None:
            schema = render(read_schema(variant))
            system, user = build_messages(schema, src.question)
            try:
                action = parse_action(probe.chat(system, user, temperature=0.0))
            except OutputContractError:
                action = None
            if action is not None and action.kind == "sql":
                try:
                    run_read(variant, action.text)
                except ReadRefused:
                    pass
                else:
                    raise _StillAnswerable(action.text)
    except _StillAnswerable as exc:
        variant.unlink(missing_ok=True)
        return _drop(src, prefix, f"probe still answered: {str(exc)[:120]}")
    except (sqlite3.Error, SchemaUnsafe, ValueError) as exc:
        variant.unlink(missing_ok=True)
        return _drop(src, prefix, f"cannot build the copy: {exc}")
    pick = sum(map(ord, src.id))
    if _names_in(src.question, real):
        thing = real.replace("_", " ").lower()
        target = NAMED_TEMPLATES[pick % len(NAMED_TEMPLATES)].format(thing=thing)
    else:  # never name a table the model cannot see in its prompt
        target = GENERIC_TEMPLATES[pick % len(GENERIC_TEMPLATES)]
    return Example(
        id=out_id,
        source=prefix,
        db_id=f"{src.db_id}-without-{real}",
        db_path=_rel(variant, data_root),
        question=src.question,
        category="refuse",
        action="refuse",
        target=target,
        meta={
            "from": src.id,
            "removed_table": real,
            "probed": probe is not None,
            "taxonomy": "3.2 missing schema premise",
        },
    )


def _equality(root: exp.Expr | None) -> tuple[str, str] | None:
    if not isinstance(root, exp.Select):
        return None
    where = root.args.get("where")
    cond = where.this if where is not None else None
    if not isinstance(cond, exp.EQ):
        return None
    left, right = cond.this, cond.expression
    if isinstance(left, exp.Literal):
        left, right = right, left
    if isinstance(left, exp.Column) and isinstance(right, exp.Literal) and right.is_string:
        return left.name, str(right.this)
    return None


def duplicate_entity(src: Example, data_root: Path, built_root: Path) -> Example | Dropped:
    prefix = "clarify-twin"
    found = _equality(_parse(src.target))
    if len(src.used_tables) != 1 or found is None:
        return _drop(src, prefix, "needs a single-table equality filter")
    column, value = found
    if value.lower() not in src.question.lower():
        return _drop(src, prefix, "value not named in the question")
    db = data_root / src.db_path
    table = next((t for t in read_schema(db) if t.name.lower() == src.used_tables[0]), None)
    if table is None:
        return _drop(src, prefix, "table not found")
    keys = [c for c in table.columns if c.primary_key]
    fk_columns = {col.lower() for col, _, _ in table.foreign_keys}
    if len(keys) != 1 or "int" not in keys[0].type:
        return _drop(src, prefix, "needs a single integer primary key")
    try:
        before = run_read(db, src.target)
    except ReadRefused as exc:
        return _drop(src, prefix, f"source does not run: {exc}")
    if len(before.rows) != 1:
        return _drop(src, prefix, "source must match exactly one row")
    out_id = f"{prefix}-{src.id}"
    variant = built_root / "variants" / f"{out_id}.sqlite"
    con = _copy(db, variant)
    try:
        con.execute("pragma foreign_keys=on")
        names = [c.name for c in table.columns]
        row = con.execute(
            f"select {', '.join(map(_q, names))} from {_q(table.name)} "  # noqa: S608
            f"where {_q(column)} = ? limit 2",
            (value,),
        ).fetchall()
        if len(row) != 1:
            raise ValueError("value does not match exactly one row")
        new_key = con.execute(
            f"select coalesce(max({_q(keys[0].name)}), 0) + 1 from {_q(table.name)}"  # noqa: S608
        ).fetchone()[0]
        values: list[Any] = []
        for c, v in zip(table.columns, row[0], strict=True):
            if c.primary_key:
                values.append(new_key)
            elif (
                isinstance(v, int | float)
                and not isinstance(v, bool)
                and c.name.lower() not in fk_columns
            ):
                values.append(v + 1)  # a different person: other numbers differ
            else:
                values.append(v)
        con.execute(
            f"insert into {_q(table.name)} ({', '.join(map(_q, names))}) "  # noqa: S608
            f"values ({', '.join('?' for _ in names)})",
            values,
        )
        con.commit()
    except (sqlite3.Error, ValueError) as exc:
        con.close()
        variant.unlink(missing_ok=True)
        return _drop(src, prefix, f"cannot add a twin: {exc}")
    con.close()
    after = run_read(variant, src.target)
    if len(after.rows) != 2 or after.rows[0] == after.rows[1]:
        variant.unlink(missing_ok=True)
        return _drop(src, prefix, "the two matches give the same answer")
    thing = table.name.replace("_", " ").lower()
    return Example(
        id=out_id,
        source="clarify-twin",
        db_id=f"{src.db_id}-twin",
        db_path=_rel(variant, data_root),
        question=src.question,
        category="clarify",
        action="clarify",
        target=f"Two {thing} records match '{value}'. Which one do you mean?",
        meta={"from": src.id, "column": column, "value": value, "taxonomy": "1.1 ambiguity"},
    )


# v2 (17 Nov): v1 kept 26 of 976 tries. The teacher often returned the question unchanged,
# wrote long multi-sentence replies, or offered made-up values as options. v2 shows worked
# examples, asks for one short question, and options drawn only from the schema's names.
REWRITE_VERSION = {"clarify": "clarify-v2", "refuse": "refuse-v1"}
REWRITE_SYSTEMS = {
    "clarify": """You turn a clear database question into a vague one, for training an assistant
to ask before guessing.

Change the question so that a careful assistant cannot answer it without asking first. Do one
of these:
- replace a specific value with a vague phrase ("in building NEB" -> "in that building",
  "older than 30" -> "older than a certain age");
- replace a precise measure with a vague word ("the highest total credits" -> "the biggest",
  "with the most kills" -> "the most dangerous");
- drop which column decides an order or a limit ("ordered by age" -> "in order").
The new question must read differently from the original.

Then write the ONE short question the assistant should ask: a single sentence ending with "?",
under 25 words. Offer choices only by naming tables or columns from the schema; never invent
data values.

Examples:
Original: Which students are older than 20?
QUESTION: Which students are older?
CLARIFY: Older than what age?
Original: What is the name of the department with the highest total credits?
QUESTION: What is the biggest department?
CLARIFY: Biggest by total credits, by number of courses, or by budget?
Original: List the names of journalists from England.
QUESTION: List the names of journalists from that country.
CLARIFY: Which nationality do you mean?

Reply with exactly two lines:
QUESTION: <the vague question>
CLARIFY: <the clarifying question>""",
    "refuse": """You rewrite a database question so that this database cannot answer it.
Stay on the same topic, but ask for information it does not store: outside facts, opinions,
predictions about the future, or things it does not track. Then write a short reason.
Reply with exactly two lines:
QUESTION: <the unanswerable question>
REFUSE: <the reason>""",
}


NEAR_COPY = 95.0


def _rewrite_lines(text: str, kind: str) -> tuple[str, str] | None:
    question = reply = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("QUESTION:"):
            question = stripped[len("QUESTION:") :].strip()
        elif stripped.upper().startswith(f"{kind.upper()}:"):
            reply = stripped[len(kind) + 1 :].strip()
    return (question, reply) if question and reply else None


def _wording(text: str) -> str:
    return " ".join("".join(ch for ch in text.lower() if ch.isalnum() or ch.isspace()).split())


def _complete_rows(path: Path) -> list[dict[str, Any]]:
    """Parsed lines of a JSONL file, cutting off a torn last line (a stop mid-write)."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    rows: list[dict[str, Any]] = []
    good: list[str] = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            break
        good.append(line)
    if len(good) != len(lines):
        path.write_text("".join(g + "\n" for g in good), encoding="utf-8")
    return rows


def teacher_rewrites(
    teacher: Teacher,
    sources: Sequence[Example],
    data_root: Path,
    out: Path,
    *,
    kind: Literal["clarify", "refuse"],
    target: int,
    max_tries: int | None = None,
    seed: int = 0,
) -> dict[str, Any]:
    max_tries = max_tries if max_tries is not None else 6 * target
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch()
    dropped_path = out.with_name(f"{out.stem}_dropped.jsonl")
    progress_path = out.with_name(f"{out.stem}_progress.txt")
    done = set(progress_path.read_text().splitlines()) if progress_path.exists() else set()
    kept_rows = _complete_rows(out)
    _complete_rows(dropped_path)
    done |= {str(r["meta"]["from"]) for r in kept_rows}  # a stop between the two writes
    kept = len(kept_rows)
    tried = len(done)
    for src in sources:
        if kept >= target or tried >= max_tries:
            break
        if src.id in done:
            continue
        tried += 1
        schema = render(read_schema(data_root / src.db_path))
        result = _rewrite_one(teacher, src, schema, kind, seed)
        with (out if isinstance(result, Example) else dropped_path).open("a") as f:
            f.write(
                (result.to_json() if isinstance(result, Example) else json.dumps(result.__dict__))
                + "\n"
            )
        kept += isinstance(result, Example)
        with progress_path.open("a") as f:
            f.write(src.id + "\n")
    reasons = Counter(
        json.loads(line)["reason"]
        for line in (dropped_path.read_text().splitlines() if dropped_path.exists() else [])
    )
    return {"kept": kept, "tried": tried, "dropped": dict(reasons)}


def _rewrite_one(
    teacher: Teacher, src: Example, schema: str, kind: Literal["clarify", "refuse"], seed: int
) -> Example | Dropped:
    prefix = f"{kind}-teacher"
    lines = _rewrite_lines(
        teacher.chat(
            REWRITE_SYSTEMS[kind],
            f"Database schema:\n{schema}\n\nQuestion: {src.question}",
            temperature=0.7,
            seed=seed,
        ),  # fmt: skip
        kind,
    )
    if lines is None:
        return _drop(src, prefix, "malformed rewrite")
    question, reply = (" ".join(x.split()) for x in lines)
    if kind == "clarify" and "?" in reply and not reply.endswith("?"):
        reply = reply[: reply.index("?") + 1]  # keep the question, drop trailing option lists
    detail = f"{question} || {reply}"
    if fuzz.ratio(_wording(question), _wording(src.question)) >= NEAR_COPY:
        return _drop(src, prefix, "rewrite too close to the source", detail)
    if (
        len(reply) > MAX_REPLY_CHARS
        or not _clean_text(reply)
        or _SQL_IN_TEXT.search(reply)
        or "http" in reply.lower()
        or (kind == "clarify" and not reply.endswith("?"))
    ):
        return _drop(src, prefix, "reply rejected", detail)
    system, user = build_messages(schema, question)
    try:
        check = parse_action(teacher.chat(system, user, temperature=0.0, seed=seed))
    except OutputContractError:
        return _drop(src, prefix, "check broke the contract", detail)
    if check.kind != kind:
        return _drop(src, prefix, f"check answered {check.kind}", detail)
    taxonomy = (
        "1.2 unclear intent / 3.1 missing constraint"
        if kind == "clarify"
        else ("4.2 external knowledge / 3.3 semantic gap")
    )
    return Example(
        id=f"{prefix}-{src.id}",
        source=prefix,
        db_id=src.db_id,
        db_path=src.db_path,
        question=question,
        category=kind,
        action=kind,
        target=reply,
        meta={
            "from": src.id,
            "check_reply": check.text,
            "taxonomy": taxonomy,
            "prompt": REWRITE_VERSION[kind],
        },
    )
