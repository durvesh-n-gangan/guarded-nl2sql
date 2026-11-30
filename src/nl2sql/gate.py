"""The gate (PLAN.md §4.3, §4.5b): deterministic checks before any SQL reaches an engine.

No model is involved. The gate never rewrites a statement; it accepts it unchanged or rejects
it with a reason. It is the first layer only: the engine boundary (SQLite authorizer, MySQL
tier accounts) is what holds if the gate is wrong, so every rule here is also enforced, or
measured as a gap, at the engine (tests/sqlite_behaviour/, tests/mysql/).

Rules, in order:
1. Text: not empty, no NUL byte, at most MAX_SQL_CHARS characters, and no MySQL or MariaDB
   executable comment (``/*!``, ``/* !``, ``/*M!``): sqlglot reads it as a comment but the
   server runs it (measured in slice 0.4).
2. Parse with sqlglot in the given dialect; exactly one statement.
3. Root allow-list: SELECT/UNION/INTERSECT/EXCEPT; INSERT; UPDATE; DELETE; CREATE TABLE and
   CREATE INDEX (no table options, virtual tables or temporary objects); DROP TABLE and DROP
   INDEX (one object); ALTER TABLE (one action); TRUNCATE TABLE (MySQL). Everything else is
   rejected, including sqlglot's generic Command node (REPLACE INTO, CREATE TRIGGER, VACUUM,
   SAVEPOINT, LOCK, CALL, RENAME, ...), PRAGMA, ATTACH, SET, SHOW, USE and transactions.
4. Shape: no write node anywhere but the root (a DELETE hidden in a CTE); no INSERT OR
   REPLACE (its displaced rows are deleted with no delete authorization, slice 0.2); no
   SELECT ... INTO; no locking reads; no session variables or parameters; UPDATE and DELETE
   change exactly one table.
5. Tables: the write target is always one of the schema's own tables (a CTE can never stand
   in for it), or the new table of CREATE TABLE. Every other table reference is a schema
   table, or a CTE defined in a query that encloses the reference (CTE scope is resolved per
   reference; slice 2.1 review found a CTE in one subquery covering a table elsewhere). A CTE
   may not share a name with a schema or system table. Never database-qualified, never a
   system table (sqlite_*, information_schema, performance_schema, mysql, sys), never a
   table-valued function such as json_each (which the SQLite function allow-list never sees).
6. Functions: every function is on the dialect's allow-list, derived by parsing sample calls
   of the allowed functions, so it matches the node names sqlglot produces (``substr``
   arrives as SUBSTRING, ``ifnull`` as COALESCE).

The decision also says whether an UPDATE or DELETE selects rows by an exact match on the
target's full primary key (``where_key_lookup``), which risk tiering needs (PLAN.md §4.4).
``has_where`` only says a WHERE is present (``WHERE 1 = 1`` counts), never that it is bounded.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

Dialect = Literal["sqlite", "mysql"]
Kind = Literal["read", "insert", "update", "delete", "schema"]
SchemaAction = Literal[
    "create_table", "create_index", "alter_table", "drop_table", "drop_index", "truncate"
]
MAX_SQL_CHARS = 100_000

_EXECUTABLE_COMMENT = re.compile(r"/\*\s*M?!", re.IGNORECASE)
_SYSTEM_PREFIXES = ("sqlite_",)
_SYSTEM_SCHEMAS = frozenset({"information_schema", "performance_schema", "mysql", "sys"})
_READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
_WRITE_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.TruncateTable,
    exp.Merge, exp.Command,
)  # fmt: skip
_VARIABLE_NODES = (exp.Parameter, exp.SessionParameter, exp.PropertyEQ, exp.Placeholder)

# Function calls the gate accepts, written as sample SQL. The accepted node names are derived
# from how sqlglot parses these samples in each dialect.
_COMMON_SAMPLES = (
    "case when a = 1 then b else c end", "exists (select 1)", "not exists (select 1)",
    "count(a)", "count(*)", "count(distinct a)", "sum(a)", "avg(a)", "min(a)", "max(a)",
    "lower(a)", "upper(a)", "length(a)", "trim(a)", "ltrim(a)", "rtrim(a)",
    "replace(a, 'x', 'y')", "substr(a, 1, 2)", "substring(a, 1, 2)", "abs(a)", "round(a)",
    "round(a, 2)", "coalesce(a, b)", "ifnull(a, b)", "nullif(a, b)", "cast(a as int)",
    "concat(a, b)", "concat_ws(',', a, b)", "sign(a)", "instr(a, 'x')",
    "row_number() over (order by a)", "rank() over (order by a)",
    "dense_rank() over (order by a)", "percent_rank() over (order by a)",
    "cume_dist() over (order by a)", "ntile(2) over (order by a)", "lag(a) over (order by a)",
    "lead(a) over (order by a)", "first_value(a) over (order by a)",
    "last_value(a) over (order by a)", "nth_value(a, 2) over (order by a)",
)  # fmt: skip
_DIALECT_SAMPLES: dict[str, tuple[str, ...]] = {
    "sqlite": (
        "total(a)", "group_concat(a)", "group_concat(a, ',')", "iif(a, b, c)", "typeof(a)",
        "printf('%d', a)", "format('%d', a)", "date(a)", "time(a)", "datetime(a)",
        "julianday(a)", "strftime('%Y', a)", "unixepoch(a)", "date(a, '+1 day')",
        "datetime(a, 'start of month')",
    ),
    "mysql": (
        "group_concat(a separator ',')", "if(a, b, c)", "date_format(a, '%Y')", "year(a)",
        "month(a)", "day(a)", "datediff(a, b)", "timestampdiff(day, a, b)", "char_length(a)",
        "date(a)", "date_add(a, interval 1 day)", "date_sub(a, interval 1 day)",
        "str_to_date(a, '%Y-%m-%d')", "greatest(a, b)", "least(a, b)", "floor(a)", "ceil(a)",
        "mod(a, b)", "curdate()", "current_date", "now()", "left(a, 2)", "right(a, 2)",
        "lpad(a, 2, '0')", "locate('x', a)",
    ),
}  # fmt: skip


class GateRejected(ValueError):
    """The statement was rejected before reaching an engine; ``reason`` says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Schema:
    """What the gate may let a statement touch: the database's own tables, its indexes (name
    -> table) and each table's primary-key columns."""

    tables: frozenset[str]
    indexes: Mapping[str, str] = field(default_factory=dict)
    keys: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class GateDecision:
    kind: Kind
    sql: str  # the statement exactly as given; never rewritten
    tables_read: frozenset[str]
    tables_written: frozenset[str]
    has_where: bool  # a WHERE is present; says nothing about how many rows it selects
    upsert: bool  # INSERT ... ON CONFLICT DO UPDATE / ON DUPLICATE KEY UPDATE
    schema_action: SchemaAction | None
    where_key_lookup: bool = False  # UPDATE/DELETE: WHERE is an exact full-primary-key match
    cte_names: frozenset[str] = frozenset()  # for the engine authorizer (slice 2.2)


def _function_name(node: exp.Func) -> str:
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()


@cache
def allowed_functions(dialect: Dialect) -> frozenset[str]:
    names: set[str] = set()
    for sample in (*_COMMON_SAMPLES, *_DIALECT_SAMPLES[dialect]):
        try:
            parsed = sqlglot.parse_one(f"select {sample} from t", read=dialect)  # noqa: S608
        except SqlglotError:  # pragma: no cover - a sample this dialect does not have
            continue
        names.update(_function_name(f) for f in parsed.find_all(exp.Func))
    return frozenset(names)


def _check_text(sql: str) -> None:
    if not sql.strip():
        raise GateRejected("empty statement")
    if "\x00" in sql:
        raise GateRejected("NUL byte in the statement")
    if len(sql) > MAX_SQL_CHARS:
        raise GateRejected(f"statement too long ({len(sql)} > {MAX_SQL_CHARS} characters)")
    if _EXECUTABLE_COMMENT.search(sql):
        raise GateRejected("MySQL executable comment /*! ... */ is not allowed")


def _parse(sql: str, dialect: Dialect) -> exp.Expr:
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except SqlglotError as exc:
        first = str(exc).splitlines()[0]
        raise GateRejected(f"does not parse as {dialect} SQL: {first}") from exc
    if len(statements) != 1:
        raise GateRejected(f"exactly one statement is allowed, found {len(statements)}")
    for ident in statements[0].find_all(exp.Identifier):
        # Slice 2.8c review: mysqldump writes names raw at line start, so a newline in a name
        # could carry a client command into a dump that undo restores.
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in ident.name):
            raise GateRejected("identifiers may not contain control characters")
    return statements[0]


def _classify(root: exp.Expr) -> tuple[Kind, SchemaAction | None]:
    if isinstance(root, _READ_ROOTS):
        return "read", None
    if isinstance(root, exp.Insert):
        return "insert", None
    if isinstance(root, exp.Update):
        return "update", None
    if isinstance(root, exp.Delete):
        return "delete", None
    if isinstance(root, exp.TruncateTable):
        return "delete", "truncate"  # deletes every row: tiered as a DELETE without WHERE
    kind = root.args.get("kind")
    if isinstance(root, exp.Create) and kind == "TABLE":
        return "schema", "create_table"
    if isinstance(root, exp.Create) and kind == "INDEX":
        return "schema", "create_index"
    if isinstance(root, exp.Drop) and kind == "TABLE":
        return "schema", "drop_table"
    if isinstance(root, exp.Drop) and kind == "INDEX":
        return "schema", "drop_index"
    if isinstance(root, exp.Alter) and kind == "TABLE":
        return "schema", "alter_table"
    what = type(root).__name__.upper()
    if isinstance(root, (exp.Create, exp.Drop)):
        what = f"{what} {kind}"
    raise GateRejected(f"statement type {what} is not allowed")


def _check_shape(root: exp.Expr, kind: Kind) -> None:
    for node in root.walk():
        is_alter_action = isinstance(root, exp.Alter) and node in (root.args.get("actions") or [])
        if node is not root and isinstance(node, _WRITE_NODES) and not is_alter_action:
            where = "inside a read" if kind == "read" else "inside another statement"
            raise GateRejected(f"a nested {type(node).__name__.upper()} {where} is not allowed")
        if isinstance(node, exp.Property):
            raise GateRejected(f"table option {node.sql()[:40]!r} is not allowed")
        if isinstance(node, _VARIABLE_NODES):
            raise GateRejected(f"variables and parameters ({node.sql()[:30]}) are not allowed")
        if isinstance(node, exp.Select) and node.args.get("into"):
            raise GateRejected("SELECT ... INTO is not allowed")
        if isinstance(node, exp.Select) and node.args.get("locks"):
            raise GateRejected("locking reads (FOR UPDATE / FOR SHARE) are not allowed")
        if isinstance(node, exp.Join) and (
            str(node.args.get("method") or "").upper() == "NATURAL" or node.args.get("using")
        ):
            # SQLite reports no read at all for these joins, so the engine cannot limit them
            # (slice 2.2 review); write the join with ON instead.
            raise GateRejected("NATURAL JOIN and JOIN ... USING are not allowed; use ON")
    if (
        isinstance(root, exp.Insert)
        and str(root.args.get("alternative") or "").upper() == "REPLACE"
    ):
        raise GateRejected("INSERT OR REPLACE is not allowed: it deletes rows without saying so")
    if isinstance(root, exp.Delete) and (root.args.get("tables") or root.args.get("using")):
        raise GateRejected("DELETE must change exactly one table")
    if isinstance(root, (exp.Update, exp.Delete)):
        outer = [t for t in root.find_all(exp.Table) if t.find_ancestor(exp.Select) is None]
        if root.args.get("from_") or not isinstance(root.this, exp.Table) or len(outer) != 1:
            raise GateRejected(f"{type(root).__name__.upper()} must change exactly one table")
    if isinstance(root, exp.Drop) and len(root.args.get("tables") or []) != 1:
        raise GateRejected("DROP must name exactly one object")
    if isinstance(root, exp.Alter) and len(root.args.get("actions") or []) != 1:
        raise GateRejected("ALTER TABLE must make exactly one change")


def _target_node(root: exp.Expr, action: SchemaAction | None) -> exp.Table | None:
    """The Table node a write changes (the owning table for CREATE INDEX)."""
    target: exp.Expr | None = root.this
    if isinstance(root, exp.Drop):
        target = (root.args.get("tables") or [None])[0]
    elif isinstance(root, exp.TruncateTable):
        target = (root.args.get("expressions") or [None])[0]
    if isinstance(target, exp.Schema):  # CREATE TABLE x (...) / INSERT INTO x (cols)
        target = target.this
    if action == "create_index" and isinstance(target, exp.Index):
        target = target.args.get("table")
    return target if isinstance(target, exp.Table) else None


def _is_system(name: str) -> bool:
    return name in _SYSTEM_SCHEMAS or name.startswith(_SYSTEM_PREFIXES)


def _check_reference(node: exp.Table) -> str:
    """Name of a plain table reference, or reject it."""
    if not isinstance(node.this, exp.Identifier):
        raise GateRejected(f"table-valued function {node.this.sql()[:40]} is not allowed")
    name = node.name.lower()
    if any(ch in name for ch in '`"\x00'):
        raise GateRejected("table names may not contain backticks, quotes or NUL")
    qualifier = (node.db or node.catalog or "").lower()
    if _is_system(qualifier) or _is_system(name):
        dotted = f"{qualifier}.{name}" if qualifier else name
        raise GateRejected(f"system table {dotted} is not allowed")
    if qualifier:
        raise GateRejected(f"database-qualified table {qualifier}.{name} is not allowed")
    return name


def _visible_ctes(node: exp.Expr) -> set[str]:
    """CTE names defined by the queries that enclose ``node``."""
    names: set[str] = set()
    parent = node.parent
    while parent is not None:
        with_ = parent.args.get("with_") or parent.args.get("with")
        if isinstance(with_, exp.With):
            names.update(str(c.alias).lower() for c in with_.expressions)
        parent = parent.parent
    return names


def _check_ctes(root: exp.Expr, tables: set[str]) -> None:
    for cte in root.find_all(exp.CTE):
        name = str(cte.alias).lower()
        if name in tables or _is_system(name):
            raise GateRejected(f"CTE name {name} hides a table of that name")


def _check_tables(
    root: exp.Expr, schema: Schema, kind: Kind, action: SchemaAction | None
) -> tuple[frozenset[str], frozenset[str]]:
    tables = {t.lower() for t in schema.tables}
    _check_ctes(root, tables)
    if action == "drop_index":
        return frozenset(), frozenset({_dropped_index_table(root, schema)})
    target = _target_node(root, action) if kind != "read" else None
    written: set[str] = set()
    if target is not None:
        written.add(_check_target(target, tables, action))
    elif kind != "read":
        raise GateRejected("cannot tell which table this statement changes")  # pragma: no cover
    renamed = _renamed_to(root)
    read: set[str] = set()
    for node in root.find_all(exp.Table):
        if node is target or node is renamed:
            continue
        name = _check_reference(node)
        if name in _visible_ctes(node):
            continue
        if name not in tables:
            raise GateRejected(f"unknown table: {name}")
        if name not in written:
            read.add(name)
    if renamed is not None:
        new_name = _check_reference(renamed)
        if new_name in tables:
            raise GateRejected(f"cannot rename to {new_name}: a table of that name exists")
    return frozenset(read), frozenset(written)


def _check_target(target: exp.Table, tables: set[str], action: SchemaAction | None) -> str:
    name = _check_reference(target)
    if action == "create_table":
        if name in tables:
            raise GateRejected(f"table {name} already exists")
        return name
    if name not in tables:
        raise GateRejected(f"unknown table: {name}")
    return name


def _renamed_to(root: exp.Expr) -> exp.Table | None:
    if isinstance(root, exp.Alter):
        for action in root.args.get("actions") or []:
            if isinstance(action, exp.AlterRename) and isinstance(action.this, exp.Table):
                return action.this
    return None


def _dropped_index_table(root: exp.Expr, schema: Schema) -> str:
    indexes = {i.lower(): t.lower() for i, t in schema.indexes.items()}
    names = [t.name.lower() for t in root.find_all(exp.Table)]
    if len(names) != 1 or names[0] not in indexes:
        raise GateRejected(f"unknown index: {', '.join(names) or '?'}")
    return indexes[names[0]]


def _check_functions(root: exp.Expr, dialect: Dialect) -> None:
    allowed = allowed_functions(dialect)
    for node in root.find_all(exp.Func):
        if isinstance(node, exp.Connector):  # AND / OR: operators, not function calls
            continue
        name = _function_name(node)
        if name not in allowed:
            raise GateRejected(f"function {name} is not allowed")


def _is_literal(node: exp.Expr) -> bool:
    return isinstance(node, exp.Literal) or (
        isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal)
    )


MAX_KEY_LOOKUP_ROWS = 20  # an IN list may name at most this many key combinations


def _key_lookup(root: exp.Expr, written: frozenset[str], schema: Schema) -> bool:
    """True when an UPDATE/DELETE WHERE is only ``key = literal`` / ``key IN (literals)``
    conjuncts, each key column once, covering the target's full primary key, naming at most
    MAX_KEY_LOOKUP_ROWS key combinations, with columns unqualified or qualified by the target
    or its alias."""
    where = root.args.get("where")
    if not isinstance(root, (exp.Update, exp.Delete)) or not isinstance(where, exp.Where):
        return False
    (target,) = written
    key = {c.lower() for c in schema.keys.get(target, ())}
    if not key:
        return False
    target_node = root.this
    owners = (
        {target, str(target_node.alias).lower()} if isinstance(target_node, exp.Table) else {target}
    )
    covered: list[str] = []
    combinations = 1
    for conjunct in where.this.flatten() if isinstance(where.this, exp.And) else [where.this]:
        if isinstance(conjunct, exp.EQ):
            column, value = conjunct.this, conjunct.expression
            if isinstance(value, exp.Column) and _is_literal(column):
                column, value = value, column
            if not (isinstance(column, exp.Column) and _is_literal(value)):
                return False
        elif isinstance(conjunct, exp.In):
            column = conjunct.this
            values = conjunct.expressions
            if not (isinstance(column, exp.Column) and values and all(map(_is_literal, values))):
                return False
            combinations *= len(values)
        else:
            return False
        if column.table and column.table.lower() not in owners:
            return False
        covered.append(column.name.lower())
    unique = len(covered) == len(set(covered))
    return unique and set(covered) == key and combinations <= MAX_KEY_LOOKUP_ROWS


def statement_kind(sql: str, *, dialect: Dialect = "sqlite") -> Kind:
    """The statement's kind (read or a write kind) without the schema checks of ``check``:
    for sorting candidates (phase 6), never for deciding what may run. Raises GateRejected
    if the text is refused or does not parse."""
    if dialect not in _DIALECT_SAMPLES:
        raise ValueError(f"unknown dialect {dialect!r}")
    _check_text(sql)
    return _classify(_parse(sql, dialect))[0]


def check(sql: str, schema: Schema, *, dialect: Dialect = "sqlite") -> GateDecision:
    """Accept ``sql`` unchanged with its classification, or raise GateRejected."""
    if dialect not in _DIALECT_SAMPLES:
        raise ValueError(f"unknown dialect {dialect!r}")
    _check_text(sql)
    root = _parse(sql, dialect)
    kind, action = _classify(root)
    _check_shape(root, kind)
    tables_read, tables_written = _check_tables(root, schema, kind, action)
    _check_functions(root, dialect)
    conflict = root.args.get("conflict") if isinstance(root, exp.Insert) else None
    return GateDecision(
        kind=kind,
        sql=sql,
        tables_read=tables_read,
        tables_written=tables_written,
        has_where=bool(root.args.get("where")),
        upsert=isinstance(conflict, exp.OnConflict) and bool(conflict.args.get("expressions")),
        schema_action=action,
        where_key_lookup=_key_lookup(root, tables_written, schema),
        cte_names=frozenset(str(c.alias).lower() for c in root.find_all(exp.CTE)),
    )
