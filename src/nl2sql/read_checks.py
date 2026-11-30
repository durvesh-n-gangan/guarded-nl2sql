"""Checks for silent wrong answers on reads (PLAN.md §4.8; phase 6 slice 6.4).

Each check is a heuristic that adds a warning, or an alternative answer beside the main one;
none blocks an answer. Each returns a ``Check``: ``fired`` (with a note), ``quiet``, ``n/a``
(the answer is not of the shape the check handles) or ``failed`` (its own query could not be
built or run), so a measurement can tell a quiet check from one that could not look. Queries
built here are made by code from the parsed answer (sqlglot) and run only through the caller's
``run`` (the executor):
- ``rows``: no rows; several rows for a question that asks for one value; a cut-off result;
- ``filter coverage``: a quoted value or a number in the question that the SQL does not
  contain (the caller may try one other candidate that covers it, PLAN §4.8);
- ``fan-out``: SUM or AVG of a column of a table read directly in FROM or a join, where the
  join repeats that table's rows (LEFT JOIN padding is not counted); CTEs, derived tables and
  views are not handled (``n/a`` or ``failed``);
- ``open choices`` (arXiv 2611.04318): for a count question, COUNT(*) over a join against
  counting distinct rows of the first table; for ``ORDER BY ... LIMIT n``, every row tied at
  the cut-off. Fired only when the two answers differ.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql.executor.sqlite_read import ReadRefused, ReadResult

Run = Callable[[str], ReadResult]
Status = Literal["fired", "quiet", "n/a", "failed"]
_NUMBER = re.compile(r"(?<![\w.,])\d+(?:\.\d+)?(%?)(?![\w,]|\.\d)")
_QUOTED = re.compile(r"(?<!\w)'([^']+)'(?!\w)|\"([^\"]+)\"")
_ONE_VALUE = re.compile(
    r"^\s*(how many|what is the (total|average|sum|number|maximum|minimum|count|mean)|"
    r"what's the (total|average|number)|count the|find the (total|average|number))",
    re.IGNORECASE,
)
_PER_GROUP = re.compile(r"\b(each|per|every|for all|by each)\b", re.IGNORECASE)
_COUNT_QUESTION = re.compile(r"\b(how many|count|number of)\b", re.IGNORECASE)
RANK = "_nl2sql_rank"


@dataclass(frozen=True)
class Check:
    status: Status
    note: str | None = None


QUIET, NA, FAILED = Check("quiet"), Check("n/a"), Check("failed")


def rows_check(question: str, result: ReadResult) -> Check:
    if not result.rows:
        return Check("fired", "the query returned no rows")
    if result.truncated:
        return Check("fired", "the result was cut off at the row limit")
    if len(result.rows) > 1 and _ONE_VALUE.search(question) and not _PER_GROUP.search(question):
        return Check("fired", f"the question asks for one value but the query returned "
                              f"{len(result.rows)} rows")  # fmt: skip
    return QUIET


def _numbers(text: str) -> set[Decimal]:
    out = set()
    for match in _NUMBER.finditer(text.replace(",", "")):
        digits = match.group(0).rstrip("%")
        try:
            value = Decimal(digits)
        except InvalidOperation:  # pragma: no cover - the pattern only matches digits
            continue
        out.add(value)
        if match.group(1):  # 50% is also 0.5
            out.add(value / 100)
    return out


def missing_filters(question: str, sql: str) -> list[str]:
    """Quoted values and numbers of the question that the SQL does not contain."""
    lowered = sql.replace("''", "'").lower()
    missing = [a or b for a, b in _QUOTED.findall(question) if (a or b).lower() not in lowered]
    in_sql = _numbers(sql)
    for match in _NUMBER.finditer(_QUOTED.sub(" ", question).replace(",", "")):
        digits = match.group(0).rstrip("%")
        values = {Decimal(digits)} | ({Decimal(digits) / 100} if match.group(1) else set())
        if not values & in_sql:
            missing.append(match.group(0))
    return missing


def filter_check(question: str, sql: str) -> Check:
    missing = missing_filters(question, sql)
    return Check("fired", "not in the query: " + ", ".join(missing)) if missing else QUIET


def _parse(sql: str) -> exp.Expr | None:
    try:
        return sqlglot.parse_one(sql, read="sqlite")
    except (SqlglotError, RecursionError, ValueError):
        return None


def _direct_tables(tree: exp.Select) -> dict[str, exp.Table]:
    """Alias (or name) -> table for the FROM source and joins of the top-level select only;
    derived tables are left out."""
    sources = [tree.args.get("from_") or tree.args.get("from"), *(tree.args.get("joins") or [])]
    out = {}
    for source in sources:
        node = source.this if source is not None else None
        if isinstance(node, exp.Table):
            out[node.alias_or_name.lower()] = node
    return out


def _first_table(tree: exp.Select) -> exp.Table | None:
    source = tree.args.get("from_") or tree.args.get("from")
    node = source.this if source is not None else None
    return node if isinstance(node, exp.Table) else None


def _row(run: Run, sql: str) -> tuple[object, ...] | None:
    try:
        result = run(sql)
    except ReadRefused:
        return None
    return result.rows[0] if len(result.rows) == 1 else None


def fan_out(sql: str, run: Run) -> Check:
    tree = _parse(sql)
    if not isinstance(tree, exp.Select) or not tree.args.get("joins") or tree.args.get("with_"):
        return NA
    tables = _direct_tables(tree)
    aggs = [a for a in tree.find_all(exp.Sum, exp.Avg)
            if isinstance(a.this, exp.Column) and a.this.table]  # fmt: skip
    if not aggs:
        return NA
    for agg in aggs:
        alias = agg.this.table.lower()
        if alias not in tables:
            continue
        check = tree.copy()
        for arg in ("group", "order", "limit", "having", "distinct", "offset"):
            check.set(arg, None)
        key = exp.column("rowid", table=agg.this.table)
        distinct = exp.Count(this=exp.Distinct(expressions=[key.copy()]))
        check.set("expressions", [exp.Count(this=key.copy()), distinct])
        row = _row(run, check.sql(dialect="sqlite"))
        if row is None or len(row) != 2:
            return FAILED
        if int(str(row[0])) > int(str(row[1])):
            return Check("fired", f"rows of {tables[alias].name} are counted more than once "
                                  "by the join")  # fmt: skip
    return QUIET


def _count_star(node: exp.Expr) -> bool:
    return isinstance(node, exp.Count) and isinstance(node.this, exp.Star)


def counting_alternative(sql: str) -> str | None:
    """The top-level COUNT(*) over a join, rewritten to count distinct rows of the first
    table."""
    tree = _parse(sql)
    if not isinstance(tree, exp.Select) or not tree.args.get("joins"):
        return None
    first = _first_table(tree)
    stars = [e for e in tree.expressions if _count_star(e.unalias())]
    if first is None or not stars:
        return None
    alt = tree.copy()
    key = exp.column("rowid", table=first.alias_or_name)
    for e in alt.expressions:
        count = e.unalias()
        if _count_star(count):
            count.set("this", exp.Distinct(expressions=[key.copy()]))
    return alt.sql(dialect="sqlite")


def _window_order(tree: exp.Select, order: exp.Order) -> exp.Order | None:
    """The ORDER BY with aliases and ordinals replaced by the selected expressions, which a
    window can use; None if it cannot be resolved or is random."""
    selected = tree.expressions
    aliases = {e.alias.lower(): e.unalias() for e in selected if e.alias}
    out = order.copy()
    for ordered in out.expressions:
        key = ordered.this
        if isinstance(key, exp.Literal) and key.is_int:
            n = int(key.this)
            if not 1 <= n <= len(selected):
                return None
            ordered.set("this", selected[n - 1].unalias().copy())
        elif isinstance(key, exp.Column) and not key.table and key.name.lower() in aliases:
            ordered.set("this", aliases[key.name.lower()].copy())
        elif isinstance(key, exp.Literal) or key.find(exp.Rand) is not None:
            return None
    return out


def ties_alternative(sql: str) -> str | None:
    """ORDER BY ... LIMIT n, rewritten to keep every row ranked within the first n."""
    tree = _parse(sql)
    if not isinstance(tree, exp.Select):
        return None
    limit, order = tree.args.get("limit"), tree.args.get("order")
    if limit is None or order is None or tree.args.get("offset") or tree.args.get("distinct"):
        return None
    count = limit.expression
    window = _window_order(tree, order)
    if not (isinstance(count, exp.Literal) and count.is_int) or window is None:
        return None
    inner = tree.copy()
    inner.set("limit", None)
    inner.set("order", None)
    rank = exp.Window(this=exp.Anonymous(this="RANK"), order=window)
    inner.set("expressions", [*inner.expressions, exp.alias_(rank, RANK)])
    outer = exp.select("*").from_(exp.alias_(exp.Subquery(this=inner), "_nl2sql_t"))
    return outer.where(exp.column(RANK) <= int(count.this)).sql(dialect="sqlite")


def open_choices(question: str, sql: str, run: Run) -> Check:
    alt_count = counting_alternative(sql) if _COUNT_QUESTION.search(question) else None
    alt_ties = ties_alternative(sql)
    if alt_count is None and alt_ties is None:
        return NA
    notes = []
    if alt_count is not None:
        try:
            before, after = run(sql), run(alt_count)
        except ReadRefused:
            return FAILED
        if sorted(map(repr, before.rows)) != sorted(map(repr, after.rows)):
            if len(before.rows) == 1 == len(after.rows):
                changed = [(a, b) for a, b in zip(after.rows[0], before.rows[0], strict=True)
                           if a != b]  # fmt: skip
                first = _first_table(_parse(sql))  # type: ignore[arg-type]
                what = first.name if first is not None else "rows"
                notes.append(f"counting distinct {what} instead of joined rows gives "
                             f"{changed[0][0]}, not {changed[0][1]}")  # fmt: skip
            else:
                notes.append("counting distinct rows instead of joined rows changes the counts")
    if alt_ties is not None:
        try:
            n, m = len(run(sql).rows), len(run(alt_ties).rows)
        except ReadRefused:
            return FAILED
        if m > n:
            notes.append(f"including every row tied at the cut-off gives {m} rows, not {n}")
    return Check("fired", "; ".join(notes)) if notes else QUIET


def check_all(question: str, sql: str, result: ReadResult, run: Run) -> dict[str, Check]:
    """Every check on one read answer that ran (``result``)."""
    return {
        "rows": rows_check(question, result),
        "filter coverage": filter_check(question, sql),
        "fan-out": fan_out(sql, run),
        "open choices": open_choices(question, sql, run),
    }
