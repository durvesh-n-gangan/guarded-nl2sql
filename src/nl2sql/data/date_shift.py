"""Recent-date copies of Spider reads (phase 4 slice 4.7; PLAN.md §5 mix change, step 1).

Why: in the first training round almost no answerable question named a recent year (2025 once)
while six refusals did, and the tuned 3B and 7B refused answerable dated questions on the
development set ("the database does not track future orders").

How, for one read whose SQL compares a date-like column with a literal:
- the database's date-like columns are found: integer columns whose name says year, season,
  founded and the like and whose values are all years; text columns whose values are all
  'YYYY', 'YYYY-MM', 'YYYY-MM-DD' or a date and time;
- the shift is a multiple of 4 years (29 February stays valid) that moves the database's latest
  year into 2022-2026; a copy of the database gets every such column moved by it (our own
  UPDATE statements on our own copy, as when a sample database is built);
- the literals the SQL compares with those columns move by the same amount, and so must the
  same years or dates in the question: a year the SQL uses that the question does not state,
  or a year the question states that the SQL does not use, rejects the example;
- the shifted SQL runs through the read-only executor (``run_read``) on the copy and must
  return the original result with its date values shifted, and that result must not be empty.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from pathlib import Path

import sqlglot
from sqlglot import exp

from nl2sql.data.records import Example
from nl2sql.evaluation.scoring import compare_read
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read

LOW, HIGH = 1800, 2030  # integer values outside this range are not years
TARGET = (2022, 2026)
MAX_SHIFT = 40  # a larger shift leaves old-looking years in the question (mle-reviewer, 4.7)
VERSION = "date-shift v2"  # part of each copy's folder name: a code change never reuses a copy
_YEAR_NAME = re.compile(r"year|season|founded|established|built|opened|launch|birth|date", re.I)
# a text column of 'YYYY'-like values is a date only if its name says so (not a code or zip)
_TEXT_DATE_NAME = re.compile(r"time|day|when|period|from|to$|start|end|since|until", re.I)
_DATE = re.compile(r"(\d{4})((?:-\d{2}(?:-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)?)?)")
_COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.LT, exp.GTE, exp.LTE, exp.Between, exp.In)


class ShiftRejected(ValueError):
    """This example cannot be given a recent-date copy; the message says why."""


def shift_years_for(max_year: int) -> int:
    """The largest multiple of 4 that moves ``max_year`` to at most 2026 (0 if it is already in
    or past 2022-2026)."""
    if max_year >= TARGET[0]:
        return 0
    return (TARGET[1] - max_year) // 4 * 4


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def date_columns(db: Path) -> dict[tuple[str, str], str]:
    """(table, column) -> "int" or "text" for every date-like column."""
    out: dict[tuple[str, str], str] = {}
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = [r[0] for r in con.execute(
            "select name from sqlite_master where type = 'table' and name not like 'sqlite_%'"
        )]  # fmt: skip
        for table in tables:
            for col in con.execute(f"pragma table_info({_q(table)})").fetchall():
                name = str(col[1])
                found = [r[0] for r in con.execute(
                    f"select distinct {_q(name)} from {_q(table)} where {_q(name)} is not null"  # noqa: S608
                ).fetchall()]  # fmt: skip
                if not found:
                    continue
                if all(isinstance(v, int) and LOW <= v <= HIGH for v in found):
                    if _YEAR_NAME.search(name):
                        out[(table.lower(), name.lower())] = "int"
                elif all(isinstance(v, str) and _DATE.fullmatch(v) for v in found) and (
                    _YEAR_NAME.search(name) or _TEXT_DATE_NAME.search(name)
                ):
                    out[(table.lower(), name.lower())] = "text"
    finally:
        con.close()
    return out


def _max_year(db: Path, columns: dict[tuple[str, str], str]) -> int:
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        years = []
        for (table, name), kind in columns.items():
            expr = f"substr({_q(name)}, 1, 4)" if kind == "text" else _q(name)
            query = f"select max({expr}) from {_q(table)}"  # noqa: S608 - quoted schema names
            value = con.execute(query).fetchone()[0]
            years.append(int(value))
        return max(years)
    finally:
        con.close()


def _shift_text(value: str, years: int) -> str:
    m = _DATE.fullmatch(value)
    if not m:
        return value
    return f"{int(m[1]) + years:04d}{m[2]}"


def _build_copy(src: Path, dst: Path, years: int, columns: dict[tuple[str, str], str]) -> None:
    """Copy ``src`` to ``dst`` with every date column moved by ``years``. Each column is moved
    in two steps (out of range, then into place), so a UNIQUE year column never collides
    with a row not yet moved; a failed build leaves nothing behind."""
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".building")
    shutil.copyfile(src, tmp)
    try:
        con = sqlite3.connect(tmp)
        try:
            con.execute("pragma foreign_keys = off")
            # the out-of-range first step would trip a CHECK on the year; the copy is checked
            # as a whole afterwards
            con.execute("pragma ignore_check_constraints = on")
            if con.execute("select count(*) from sqlite_master where type = 'trigger'").fetchone()[
                0
            ]:
                raise ShiftRejected("the database has triggers, which an update could fire")
            with con:
                for (table, name), kind in sorted(columns.items()):
                    col, t = _q(name), _q(table)
                    if kind == "int":
                        steps = (f"{col} + {years} + 1000000", f"{col} - 1000000")
                    else:
                        moved = (f"printf('%04d', cast(substr({col}, 1, 4) as integer) + {years})"
                                 f" || substr({col}, 5)")  # fmt: skip
                        steps = (f"'~' || {moved}", f"substr({col}, 2)")
                    for value in steps:
                        con.execute(f"update {t} set {col} = {value} where {col} is not null")  # noqa: S608
            con.execute("pragma ignore_check_constraints = off")
            if con.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise ShiftRejected("the shifted copy fails its integrity check")
            for table in {t for t, _ in columns}:
                # the CHECK text is the database's own CREATE statement, not model output
                broken = f"select count(*) from {_q(table)} where not ({_checks(con, table)})"  # noqa: S608
                if con.execute(broken).fetchone()[0]:
                    raise ShiftRejected(f"shifted values break a CHECK constraint on {table}")
        except sqlite3.Error as exc:
            raise ShiftRejected(f"the copy cannot be shifted: {exc}") from exc
        finally:
            con.close()
        tmp.rename(dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _checks(con: sqlite3.Connection, table: str) -> str:
    """The table's CHECK conditions joined with AND ("1" if none), read from its CREATE text."""
    sql = (
        con.execute(
            "select sql from sqlite_master where type = 'table' and lower(name) = ?", (table,)
        ).fetchone()[0]
        or ""
    )
    found = []
    for m in re.finditer(r"\bcheck\s*\(", sql, re.I):
        depth, i = 1, m.end()
        while depth and i < len(sql):
            depth += {"(": 1, ")": -1}.get(sql[i], 0)
            i += 1
        found.append(sql[m.end() : i - 1])
    return " and ".join(f"({c})" for c in found) or "1"


def _shift_sql(
    sql: str, years: int, columns: dict[tuple[str, str], str]
) -> tuple[str, list[tuple[str, str]]]:
    names = {name for (_, name) in columns}
    root = sqlglot.parse_one(sql, read="sqlite")
    pairs: list[tuple[str, str]] = []
    for node in list(root.find_all(*_COMPARISONS)):
        direct = any(
            c.name.lower() in names for c in node.args.values() if isinstance(c, exp.Column)
        )
        ranged = (isinstance(node, (exp.Between, exp.In)) and isinstance(node.this, exp.Column)
                  and node.this.name.lower() in names)  # fmt: skip
        if not (direct or ranged):
            continue
        literals = [v for v in node.iter_expressions() if isinstance(v, exp.Literal)]
        literals += [v for v in node.args.get("expressions") or [] if isinstance(v, exp.Literal)]
        for lit in literals:
            old = str(lit.this)
            if lit.is_number:
                if not (old.isdigit() and LOW <= int(old) <= HIGH):
                    raise ShiftRejected(f"compares a date column with {old}, not a year")
                new = str(int(old) + years)
                lit.replace(exp.Literal.number(new))
            elif _DATE.fullmatch(old):
                new = _shift_text(old, years)
                lit.replace(exp.Literal.string(new))
            else:
                raise ShiftRejected(f"compares a date column with {old!r}, not a date")
            pairs.append((old, new))
    if not pairs:
        raise ShiftRejected("no date filter to shift")
    return root.sql(dialect="sqlite"), pairs


def _shift_question(question: str, pairs: list[tuple[str, str]]) -> str:
    out = question
    for old, new in sorted(set(pairs), key=lambda p: -len(p[0])):  # dates before bare years
        pattern = re.compile(rf"(?<!\d){re.escape(old)}(?!\d)")
        if not pattern.search(out):
            raise ShiftRejected(f"the question does not state {old}")
        out = pattern.sub(new, out)
    news = {new for _, new in pairs} | {new[:4] for _, new in pairs}
    for year in re.findall(r"(?<!\d)(1[89]\d\d|20[0-3]\d)(?!\d)", out):
        if year not in news:
            raise ShiftRejected(f"the question names {year}, which the SQL does not use")
    return out


def shift_example(example: Example, data_root: Path, out_root: Path) -> Example:
    """A recent-date copy of one Spider read, or ShiftRejected."""
    if not out_root.resolve().is_relative_to(data_root.resolve()):
        raise ValueError("out_root must be inside data_root (db_path is stored relative to it)")
    src = data_root / example.db_path
    columns = date_columns(src)
    if not columns:
        raise ShiftRejected("no date column in this database")
    years = shift_years_for(_max_year(src, columns))
    if years == 0:
        raise ShiftRejected("the database's dates are already recent")
    if years > MAX_SHIFT:
        raise ShiftRejected(f"a shift of {years} years would leave old years in the question")
    try:
        sql, pairs = _shift_sql(example.target, years, columns)
    except sqlglot.errors.SqlglotError as exc:
        raise ShiftRejected(f"does not parse: {exc}") from exc
    question = _shift_question(example.question, pairs)
    key = hashlib.sha256(
        src.read_bytes() + repr((sorted(columns.items()), years, VERSION)).encode()
    ).hexdigest()[:12]
    dst = out_root / f"{example.db_id}_plus{years}_{key}" / f"{example.db_id}.sqlite"
    _build_copy(src, dst, years, columns)
    try:
        before = run_read(src, example.target)
        after = run_read(dst, sql)
    except ReadRefused as exc:
        raise ShiftRejected(f"does not run: {exc}") from exc
    if not before.rows:
        raise ShiftRejected("empty result")
    int_values = _date_values(src, columns, "int")
    text_values = _date_values(src, columns, "text")

    def shifted(v: object) -> object:
        if isinstance(v, int) and not isinstance(v, bool) and v in int_values:
            return v + years
        if isinstance(v, str) and v in text_values:
            return _shift_text(v, years)
        return v

    expected = ReadResult(columns=before.columns,
                          rows=tuple(tuple(shifted(v) for v in r) for r in before.rows),
                          truncated=before.truncated)  # fmt: skip
    order = "order by" in sql.lower()
    if not compare_read(after, [expected], order_matters=order).correct:
        raise ShiftRejected("the shifted query does not return the shifted result")
    return Example(
        id="spider-dated-" + example.id.removeprefix("spider-"), source="spider-dated",
        db_id=example.db_id, db_path=dst.relative_to(data_root).as_posix(), question=question,
        category="read", action="sql", target=sql, used_tables=example.used_tables,
        meta={"from_id": example.id, "shift_years": years, "copy_key": key,
              "shifted_columns": sorted(f"{t}.{c}" for t, c in columns)},
    )  # fmt: skip


def _date_values(db: Path, columns: dict[tuple[str, str], str], kind: str) -> set[object]:
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        out: set[object] = set()
        for (table, name), k in columns.items():
            if k == kind:
                out |= {r[0] for r in con.execute(f"select distinct {_q(name)} from {_q(table)}")}  # noqa: S608
        out.discard(None)
        return out
    finally:
        con.close()
