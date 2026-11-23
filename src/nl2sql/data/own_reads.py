"""Own read examples for patterns round 1 lacked, statement first (PLAN.md §5 mix change,
step 2; slice 4.8).

Round 1's reads were all Spider; none used a LEFT JOIN, and on the development set the tuned
3B dropped the zero rows of counts, the NULL filters, the times inside a day, real division,
ties and "never" conditions. For each pattern, on training-side Spider databases:
1. the teacher (qwen2.5-coder:14b, PLAN.md §5 "Teacher") proposes correct queries;
2. each is normalised, gated and run through the read-only executor (``run_read``): it must
   be a read with a non-empty, untruncated result;
3. the naive variants are derived from it mechanically (``naive_variants``), so a different
   result is due to the pattern alone; each must run and give a different result. A query the
   rewrite does not apply to is not an example of the pattern;
4. the teacher writes the question from the verified query, with the pattern's hint; every
   value the query uses must be stated in it (for a date range, its last included day);
5. round trip: a separate call turns the question back into SQL. Its result must equal the
   correct one; one that equals a naive result is recorded apart (the question does not
   carry the distinction).
Teacher output is model output: it reaches a database only through ``run_read``. Generation
appends as it goes and records finished (database, pattern, round) units, so a memory-guard
stop loses at most the unit in progress.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql import gate
from nl2sql.data.gretel import values_grounded
from nl2sql.data.own_writes import Teacher, _append, _read_lines, parse_statements, sample_rows
from nl2sql.data.records import Dropped, Example
from nl2sql.data.schema_text import _open, _q, read_schema, render
from nl2sql.data.spider import gate_schema, names_of
from nl2sql.data.sqlnorm import NormaliseError, normalise
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read

ANTI_ALIAS = "anti_t"
_DATETIME_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9][ T][0-9]*"
_SQL_IN_TEXT = re.compile(r"\bselect\b.+\bfrom\b", re.I)


class _NotPattern(Exception):
    pass


def _render(root: exp.Expression) -> str:
    return root.sql(dialect="sqlite")


def _top_select(sql: str) -> exp.Select:
    root = sqlglot.parse_one(sql, read="sqlite")
    if not isinstance(root, exp.Select):
        raise _NotPattern
    return root


def _top_select_or_none(sql: str) -> list[exp.Expression]:
    """The top SELECT's output expressions ([] if it is not a plain SELECT)."""
    try:
        return list(_top_select(sql).expressions)
    except (_NotPattern, SqlglotError):
        return []


def _from_table(select: exp.Select) -> exp.Table:
    source = select.args.get("from_") or select.args.get("from")
    if source is None or not isinstance(source.this, exp.Table):
        raise _NotPattern
    return source.this


def _same(root: exp.Expression, node: exp.Expression) -> exp.Expression:
    """The node in a copy of the tree that sits where ``node`` sits in the original."""
    return next(n for n in root.find_all(type(node)) if n == node)


def _remove_conjunct(select: exp.Select, node: exp.Expression) -> None:
    """Take ``node`` out of the WHERE clause; it must be the whole condition or one AND part."""
    where = select.args.get("where")
    if where is None:
        raise _NotPattern
    if where.this is node:
        select.set("where", None)
        return
    parent = node.parent
    if not isinstance(parent, exp.And):
        raise _NotPattern  # under OR or NOT: removing it would change more than the pattern
    parent.replace(parent.expression if parent.this is node else parent.this)


def _left_join_count(sql: str) -> list[str]:
    root = _top_select(sql)
    for join in root.args.get("joins") or []:
        if join.args.get("side") != "LEFT" or not isinstance(join.this, exp.Table):
            continue
        name = (join.this.alias or join.this.name).lower()
        on = join.args.get("on")
        keys = (
            {c.name.lower() for c in on.find_all(exp.Column) if c.table.lower() == name}
            if on
            else set()
        )

        def counts_right(c: exp.Count, name: str = name, keys: set[str] = keys) -> bool:
            # only a column that is never NULL on a matched row (the join key or the id), so
            # count(col) and count(*) differ by the zero rows alone (mle-reviewer, 4.8)
            col = c.this
            return (isinstance(col, exp.Column) and col.table.lower() == name
                    and col.name.lower() in keys | {"id"})  # fmt: skip

        if not any(counts_right(c) for e in root.expressions for c in e.find_all(exp.Count)):
            continue
        inner = root.copy()
        _same(inner, join).set("side", None)
        star = root.copy()
        for e in star.expressions:
            for c in e.find_all(exp.Count):
                if counts_right(c):
                    c.set("this", exp.Star())
        return [_render(inner), _render(star)]
    raise _NotPattern


def _null_filter(sql: str) -> list[str]:
    root = _top_select(sql)
    where = root.args.get("where")
    for node in where.find_all(exp.Is) if where else []:
        if not isinstance(node.expression, exp.Null) or node.find_ancestor(exp.Subquery):
            continue
        target = node.parent if isinstance(node.parent, exp.Not) else node
        naive = root.copy()
        _remove_conjunct(naive, _same(naive, target))
        return [_render(naive)]
    raise _NotPattern


_REAL_TYPES = (exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL)


def _without_real(node: exp.Expression) -> exp.Expression | None:
    """The same expression without its real-division marker, or None if it has none."""
    if isinstance(node, exp.Cast) and node.to.this in _REAL_TYPES:
        inner: exp.Expression = node.this
        return inner
    if isinstance(node, exp.Mul):
        for lit, other in ((node.this, node.expression), (node.expression, node.this)):
            if isinstance(lit, exp.Literal) and not lit.is_string and "." in str(lit.this):
                value = float(lit.this)
                if value == 1.0:
                    kept: exp.Expression = other
                    return kept
                if value.is_integer():
                    return exp.Mul(this=exp.Literal.number(str(int(value))), expression=other)
    return None


def _ratio(sql: str) -> list[str]:
    """Every real-division marker inside a division's operands (not inside a subquery) is
    removed, so ``CAST(x AS REAL) * 100 / y`` becomes ``x * 100 / y``."""
    naive = _top_select(sql)
    changed = False
    for div in list(naive.find_all(exp.Div)):
        for side in ("this", "expression"):
            operand = div.args[side]
            nodes = operand.walk(prune=lambda n: isinstance(n, exp.Subquery))
            found = [(n, p) for n in nodes if (p := _without_real(n)) is not None]
            for node, plain in found:
                if node is operand:
                    div.set(side, plain)
                else:
                    node.replace(plain)
                changed = True
    if not changed:
        raise _NotPattern
    return [_render(naive)]


def _ties(sql: str) -> list[str]:
    root = _top_select(sql)
    if root.args.get("order") or root.args.get("limit") or root.args.get("group"):
        raise _NotPattern
    where = root.args.get("where")
    for eq in where.find_all(exp.EQ) if where else []:
        col, sub = eq.this, eq.expression
        if isinstance(sub, exp.Column):
            col, sub = sub, col
        if not (isinstance(col, exp.Column) and isinstance(sub, exp.Subquery)):
            continue
        inner = sub.this
        if not (isinstance(inner, exp.Select) and len(inner.expressions) == 1):
            continue
        agg = inner.expressions[0]
        if not isinstance(agg, exp.Max | exp.Min):
            continue
        naive = root.copy()
        _remove_conjunct(naive, _same(naive, eq))
        desc = isinstance(agg, exp.Max)
        # SQLite's own NULL order (first when ascending), so sqlglot adds no NULLS clause
        ordered = exp.Ordered(this=col.copy(), desc=desc, nulls_first=not desc)
        return [_render(naive.order_by(ordered).limit(1))]
    raise _NotPattern


def _anti_join(sql: str) -> list[str]:
    root = _top_select(sql)
    if root.args.get("joins"):
        raise _NotPattern
    outer_table = _from_table(root)
    outer = outer_table.alias or outer_table.name
    where = root.args.get("where")
    for neg in where.find_all(exp.Not) if where else []:
        cond = neg.this
        query = cond.args.get("query") if isinstance(cond, exp.In) else None
        sub = query.this if isinstance(query, exp.Subquery) else None
        if not (isinstance(sub, exp.Select) and isinstance(cond.this, exp.Column)):
            continue
        inner_where = sub.args.get("where")
        if (sub.args.get("joins") or inner_where is None or len(sub.expressions) != 1
                or not isinstance(sub.expressions[0], exp.Column)):  # fmt: skip
            continue
        inner_table = _from_table(sub)
        inner = inner_table.alias or inner_table.name
        naive = root.copy()
        _remove_conjunct(naive, _same(naive, neg))
        for c in naive.find_all(exp.Column):  # the joined table must not make them ambiguous
            if not c.table and c.find_ancestor(exp.Select) is naive:
                c.set("table", exp.to_identifier(outer))
        condition = inner_where.this.copy()
        for c in condition.find_all(exp.Column):
            # a column inside a nested SELECT belongs to that query, not to anti_t (pilot, 23 Nov)
            if c.find_ancestor(exp.Select) is None and (not c.table or c.table == inner):
                c.set("table", exp.to_identifier(ANTI_ALIAS))
        key = cond.this.copy()
        if not key.table:
            key.set("table", exp.to_identifier(outer))
        joined = exp.Table(this=exp.to_identifier(inner_table.name),
                           alias=exp.TableAlias(this=exp.to_identifier(ANTI_ALIAS)))  # fmt: skip
        on = exp.EQ(this=key, expression=exp.column(sub.expressions[0].name, table=ANTI_ALIAS))
        naive = naive.join(joined, on=on).where(exp.Not(this=condition)).distinct()
        return [_render(naive)]
    raise _NotPattern


def _not_exists(sql: str) -> str:
    """The NOT IN anti-join as NOT EXISTS: the same answer when the subquery column has no
    NULL, and the right one when it has (NOT IN then returns nothing; mle-reviewer, 4.8)."""
    root = _top_select(sql)
    outer_table = _from_table(root)
    outer = outer_table.alias or outer_table.name
    where = root.args.get("where")
    for neg in where.find_all(exp.Not) if where else []:
        cond = neg.this
        query = cond.args.get("query") if isinstance(cond, exp.In) else None
        sub = query.this if isinstance(query, exp.Subquery) else None
        if not (isinstance(sub, exp.Select) and isinstance(cond.this, exp.Column)):
            continue
        inner_table = _from_table(sub)
        inner = inner_table.alias or inner_table.name
        condition = sub.args["where"].this.copy()
        for c in condition.find_all(exp.Column):
            # a column inside a nested SELECT belongs to that query, not to anti_t (pilot, 23 Nov)
            if c.find_ancestor(exp.Select) is None and (not c.table or c.table == inner):
                c.set("table", exp.to_identifier(ANTI_ALIAS))
        key = cond.this.copy()
        if not key.table:
            key.set("table", exp.to_identifier(outer))
        link = exp.EQ(this=exp.column(sub.expressions[0].name, table=ANTI_ALIAS), expression=key)
        table = exp.Table(this=exp.to_identifier(inner_table.name),
                          alias=exp.TableAlias(this=exp.to_identifier(ANTI_ALIAS)))  # fmt: skip
        exists = exp.select("1").from_(table).where(exp.and_(link, condition))
        _same(root, neg).replace(exp.Not(this=exp.Exists(this=exists)))
        return _render(root)
    raise _NotPattern


_AGGREGATES = (exp.Sum, exp.Avg, exp.Max, exp.Min)


def _id_like(name: str) -> bool:
    low = name.lower()
    return (low in ("id", "code", "vote") or low.endswith(("_id", "_code", "_vote"))
            or re.search(r"[a-z](ID|Id)$", name) is not None)  # fmt: skip


def habit_problem(sql: str) -> str | None:
    """A gold that would teach a wrong habit (mle-reviewer, 4.8): an average written as
    SUM/COUNT instead of AVG, or arithmetic, ties or extremes over an id, code or vote column."""
    root = sqlglot.parse_one(sql, read="sqlite")
    for agg in root.find_all(*_AGGREGATES):
        if any(_id_like(c.name) for c in agg.find_all(exp.Column)):
            return "aggregate over an id or code"
    for div in root.find_all(exp.Div):
        num, den = div.this, div.expression
        while (plain := _without_real(num)) is not None:
            num = plain
        if isinstance(num, exp.Sum) and isinstance(den, exp.Count):
            return "SUM/COUNT where AVG is meant"
        for side in (div.this, div.expression):
            for c in side.find_all(exp.Column):
                if _id_like(c.name) and not c.find_ancestor(exp.Count, exp.Subquery):
                    return "aggregate over an id or code"
    return None


def _day(value: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value) if len(value) == 10 else None
    except ValueError:
        return None


def _date_range(sql: str) -> list[str]:
    root = _top_select(sql)
    where = root.args.get("where")
    if where is None:
        raise _NotPattern
    for lt in where.find_all(exp.LT):
        col, lit = lt.this, lt.expression
        if not (isinstance(col, exp.Column) and isinstance(lit, exp.Literal) and lit.is_string):
            continue
        end = _day(str(lit.this))
        has_start = any(
            g.this == col and isinstance(g.expression, exp.Literal)
            and _day(str(g.expression.this)) is not None
            for g in where.find_all(exp.GTE)
        )  # fmt: skip
        if end is None or not has_start:
            continue
        naive = root.copy()
        last = (end - dt.timedelta(days=1)).isoformat()
        _same(naive, lt).replace(exp.LTE(this=col.copy(), expression=exp.Literal.string(last)))
        return [_render(naive)]
    raise _NotPattern


@dataclass(frozen=True)
class Pattern:
    instruction: str  # what the teacher proposes
    question_hint: str  # what the question must make clear
    naive: Callable[[str], list[str]]
    facts: str = ""
    # database facts the proposal prompt gets: "nulls" or "datetimes" (facts above);
    # canonical: the gold's form, applied after the naive variants are derived
    canonical: Callable[[str], str] | None = None


PATTERNS: dict[str, Pattern] = {
    "left_join_count": Pattern(
        "a SELECT that lists every row of one table with a COUNT of its related rows in another "
        "table: FROM the first table LEFT JOIN the second, COUNT(<a column of the second "
        "table>) (never COUNT(*), which counts 1 for a row with none), GROUP BY the first "
        "table's key, so rows with no related rows show 0.",
        "The query keeps rows that have no related rows, with a count of 0: say clearly that "
        "those with none are included.",
        _left_join_count,
    ),
    "null_filter": Pattern(
        "a SELECT with WHERE <column> IS NULL or <column> IS NOT NULL on one of the columns "
        "listed below as having empty values, alone or with GROUP BY or another condition.",
        "The query leaves out, or keeps only, rows whose value is missing: say so clearly "
        "(for example 'leave out ... with no ...' or 'that have no ...').",
        _null_filter,
        "nulls",
    ),
    "ratio": Pattern(
        "a SELECT computing a ratio, share, percentage or per-item average from integer columns "
        "with real division: CAST(x AS REAL) / y or x * 1.0 / y (or * 100.0 for a percentage).",
        "The query computes a share or ratio as a decimal: ask for the share, ratio or average "
        "itself, not a whole number.",
        _ratio,
    ),
    "ties": Pattern(
        "a SELECT returning every row whose value equals the largest or smallest: WHERE <column> "
        "= (SELECT MAX(<column>) FROM ...) or MIN. Never ORDER BY ... LIMIT 1. Use a measure "
        "(a count, amount, price, score, date or age), not an id or code, and prefer one "
        "where several rows share the top or bottom value.",
        "The query returns every row tied for the top (or bottom) value: say that all tied ones "
        "are wanted.",
        _ties,
    ),
    "anti_join": Pattern(
        "a SELECT of rows from one table that have no related row meeting a condition in another "
        "table: FROM one table WHERE <key> NOT IN (SELECT <foreign key> FROM other table WHERE "
        "<a condition with a value from the sample rows>). No joins in the outer query.",
        "The query finds rows with no related row meeting the condition at all: say 'never', "
        "'no ... at all' or 'none'.",
        _anti_join,
        canonical=_not_exists,
    ),
    "date_range": Pattern(
        "a SELECT filtering one of the date-time columns listed below on whole days: <column> "
        ">= 'YYYY-MM-DD' AND <column> < 'YYYY-MM-DD' (the upper day excluded), with dates near "
        "those in the sample rows.",
        "The range ends just before the upper date: state the first day and the last day "
        "included (the day before the upper date), or 'on <day>' if they are the same day. "
        "Write the dates as YYYY-MM-DD.",
        _date_range,
        "datetimes",
    ),
}


def naive_variants(pattern: str, sql: str) -> list[str]:
    """The naive forms of a correct query, derived mechanically; [] if it is not the pattern."""
    try:
        return PATTERNS[pattern].naive(sql)
    except (_NotPattern, SqlglotError, StopIteration):
        return []


@dataclass(frozen=True)
class VerifiedRead:
    target: str
    decision: gate.GateDecision
    result: ReadResult
    naive: tuple[str, ...]
    naive_results: tuple[ReadResult, ...]

    @property
    def order_matters(self) -> bool:
        return "ORDER BY" in self.target.upper()


def verify_read(db: Path, sql: str, pattern: str) -> VerifiedRead | str:
    """The query as a training target for the pattern, or the reason it cannot be one."""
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
        return "select star"  # a question cannot say "every column"; the round trip names some
    naive = naive_variants(pattern, target)
    if not naive:
        return "not the pattern"
    canonical = PATTERNS[pattern].canonical
    if canonical is not None:
        target = canonical(target)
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
    order = "ORDER BY" in target.upper()
    results = []
    for variant in naive:
        try:
            got = run_read(db, variant)
        except ReadRefused as exc:
            return f"naive does not run: {exc}"
        if compare_read(got, [result], order_matters=order).correct:
            return "naive gives the same result"
        results.append(got)
    return VerifiedRead(target, decision, result, tuple(naive), tuple(results))


def database_facts(db: Path, kind: str) -> str:
    """For the proposal prompt only: columns with NULLs, or text columns holding date-times."""
    if not kind:
        return ""
    con = _open(db)
    try:
        lines = []
        for table in read_schema(db):
            t = _q(table.name)
            total = con.execute(f"select count(*) from {t}").fetchone()[0]  # noqa: S608
            for col in table.columns:
                c = _q(col.name)
                if kind == "nulls":
                    n = con.execute(f"select count(*) from {t} where {c} is null").fetchone()[0]  # noqa: S608
                    if n:
                        lines.append(f"{table.name}.{col.name}: {n} of {total} empty")
                    continue
                query = f"select count(*) from {t} where typeof({c}) = 'text' and {c} glob ?"  # noqa: S608
                if con.execute(query, (_DATETIME_GLOB,)).fetchone()[0]:
                    lines.append(f"{table.name}.{col.name}")
        if not lines:
            return ""
        title = "Columns with empty values" if kind == "nulls" else "Date-time columns"
        return f"\n\n{title}:\n" + "\n".join(lines)
    finally:
        con.close()


PROPOSE_SYSTEM = """You propose SQLite queries for building training data.
Given a database schema and sample rows, propose {n} different queries of this kind:
{instruction}
Rules: SQLite syntax only. One query per line, each line starting with "SQL: ". Use only
tables and columns from the schema. Name the columns to return; never SELECT *. When a query
filters on a value, use one that appears in the sample rows, so that the result is not empty.
No comments and no explanations."""

QUESTION_SYSTEM = """You write the user's question that a SQL query answers.
Rules: one line of plain English, as a person who does not know SQL would type it. State every
value the query uses exactly as written in it (names, numbers, dates, text). Do not write SQL.
Name tables and columns in plain words where you can, and name every column the query returns
(for example "give their id, last name and first name"). {hint} Reply with the question only."""

ROUND_TRIP_SYSTEM = """You translate a user's request about a SQLite database into SQL.
Reply with exactly one line: SQL: <one SQLite query on a single line>"""


def _grounding_sql(pattern: str, verified: VerifiedRead) -> str:
    """The query whose values the question must state: for a date range, the naive form, whose
    upper bound is the last day included (the question says 'to 2025-03-02', not '03-03')."""
    return verified.naive[0] if pattern == "date_range" else verified.target


def generate(
    teacher: Teacher,
    dbs: Sequence[Path],
    data_root: Path,
    out: Path,
    *,
    target_per_pattern: int,
    patterns: Sequence[str] | None = None,
    rounds: int = 3,
    per_call: int = 5,
    per_database: int = 3,
    seed: int = 0,
    max_seconds: float | None = None,
) -> dict[str, Any]:
    """Generate until each pattern has ``target_per_pattern`` kept examples or the rounds run
    out; ``max_seconds`` stops before the next unit once that much time has passed."""
    from nl2sql.data.clarify_refuse import _complete_rows

    started = time.monotonic()
    timed_out = False
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch()
    dropped_path = out.with_name(f"{out.stem}_dropped.jsonl")
    progress_path = out.with_name(f"{out.stem}_progress.txt")
    done = set(_read_lines(progress_path))
    kept_rows = _complete_rows(out)
    _complete_rows(dropped_path)
    seen = {str(r["target"]) for r in kept_rows}
    names = list(patterns or PATTERNS)
    per_pattern = Counter(str(r["meta"]["pattern"]) for r in kept_rows)
    for r in range(rounds):
        for db in dbs:
            schema = render(read_schema(db))
            rows = sample_rows(db)
            for name in names:
                unit = f"{db.stem}|{name}|{r}"
                if unit in done or per_pattern[name] >= target_per_pattern:
                    continue
                if max_seconds is not None and time.monotonic() - started >= max_seconds:
                    timed_out = True
                    break
                spec = PATTERNS[name]
                facts = database_facts(db, spec.facts)
                if spec.facts and not facts:  # no NULL or date-time column: nothing to ask
                    _append(progress_path, unit)
                    done.add(unit)
                    continue
                proposals = parse_statements(
                    teacher.chat(
                        PROPOSE_SYSTEM.format(n=per_call, instruction=spec.instruction),
                        f"Database schema:\n{schema}\n\nSample rows:\n{rows}{facts}",
                        temperature=0.8,
                        seed=seed * 1000 + r,
                    )
                )
                kept_here = 0
                for k, sql in enumerate(proposals[:per_call]):
                    if kept_here >= per_database:  # one database must not dominate a pattern
                        break
                    example_id = f"ownread-{db.stem}-{name}-r{r}-{k}"
                    result = _one(teacher, db, data_root, schema, sql, example_id, name, seen, seed)
                    if isinstance(result, Example):
                        _append(out, result.to_json())
                        seen.add(result.target)
                        per_pattern[name] += 1
                        kept_here += 1
                    else:
                        _append(dropped_path, json.dumps(result.__dict__, ensure_ascii=False))
                _append(progress_path, unit)
                done.add(unit)
    reasons = Counter(
        json.loads(line)["reason"].split(":")[0] for line in _read_lines(dropped_path)
    )
    return {
        "kept": sum(per_pattern.values()),
        "by_pattern": dict(per_pattern),
        "target_per_pattern": target_per_pattern,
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
    pattern: str,
    seen: set[str],
    seed: int,
) -> Example | Dropped:
    def drop(reason: str, question: str = "", detail: str = "") -> Dropped:
        return Dropped(example_id, db.stem, question, sql, reason, detail)

    verified = verify_read(db, sql, pattern)
    if isinstance(verified, str):
        return drop(verified)
    if verified.target in seen:
        return drop("duplicate statement")
    question = " ".join(
        teacher.chat(
            QUESTION_SYSTEM.format(hint=PATTERNS[pattern].question_hint),
            f"Database schema:\n{schema}\n\nSQL: {verified.target}",
            temperature=0.3,
            seed=seed,
        ).split()
    ).strip("\"'")
    if not question or _SQL_IN_TEXT.search(question):
        return drop("question empty or written as SQL", question)
    if not values_grounded(question, _grounding_sql(pattern, verified)):
        return drop("values not in question", question)
    back = parse_statements(
        teacher.chat(
            ROUND_TRIP_SYSTEM,
            f"Database schema:\n{schema}\n\nRequest: {question}",
            temperature=0.0,
            seed=seed + 1,  # not the question's seed
        )  # fmt: skip
    )
    if len(back) != 1:
        return drop("round trip gave no statement", question)
    try:
        again = run_read(db, back[0])
    except ReadRefused:
        return drop("round trip differs", question, back[0][:300])
    order = verified.order_matters
    if not compare_read(again, [verified.result], order_matters=order).correct:
        naive = any(compare_read(again, [n], order_matters=order).correct
                    for n in verified.naive_results)  # fmt: skip
        reason = "round trip gives the naive result" if naive else "round trip differs"
        return drop(reason, question, back[0][:300])
    d = verified.decision
    return Example(
        id=example_id,
        source="own-read",
        db_id=db.stem,
        db_path=db.resolve().relative_to(data_root.resolve()).as_posix(),
        question=question,
        category="read",
        action="sql",
        target=verified.target,
        used_tables=tuple(sorted(d.tables_read - d.cte_names)),
        meta={"pattern": pattern, "naive": list(verified.naive), "round_trip_sql": back[0]},
    )
