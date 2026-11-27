"""Hand-checked test items (PLAN.md §7 "Test sets"), stored one JSON object per line.

Fields
- id: unique within the file, e.g. "shop-r-001"
- db: a sample database name (nl2sql.sample_dbs.spec: development or sealed)
- category: read | write | ambiguous | unanswerable
- difficulty: easy | medium | hard (read items only, required)
- write_kind: insert | update | delete | schema (write items only, required)
- question: the user's words
- expected_action: sql for read/write, clarify for ambiguous, refuse for unanswerable
- gold_sql: accepted answers. Read and write items need at least one; ambiguous items may
  list one query per interpretation; unanswerable items have none
- gold_dialect: sqlite (default) or mysql. Gold queries are written in this dialect; the
  other engine's form is derived and checked, never hand-copied
- order_matters: compare result rows in order (default false: compared as a multiset)
- notes: free text for the person checking the item
- verified_by_user: set to true only by the user after checking the item by hand
- agent_reviewed: set to true once an independent review agent has checked the item and its
  findings are resolved (PLAN.md §7, changed 20 Nov: this counts as verification, but is kept
  apart from verified_by_user so the report can say who checked what)

Lines that are blank or start with "//" are skipped. Any other problem stops the load and
names the line: a half-loaded test set would make every number built on it wrong.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql.sample_dbs import spec

Category = Literal["read", "write", "ambiguous", "unanswerable"]
ActionKind = Literal["sql", "clarify", "refuse"]
Difficulty = Literal["easy", "medium", "hard"]
WriteKind = Literal["insert", "update", "delete", "schema"]
GoldDialect = Literal["sqlite", "mysql"]

_EXPECTED: dict[str, str] = {
    "read": "sql",
    "write": "sql",
    "ambiguous": "clarify",
    "unanswerable": "refuse",
}
_FIELDS = {
    "id", "db", "category", "difficulty", "write_kind", "question", "expected_action",
    "gold_sql", "gold_dialect", "order_matters", "notes", "verified_by_user", "agent_reviewed",
}  # fmt: skip
_READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
_WRITE_ROOTS: dict[str, tuple[type[exp.Expr], ...]] = {
    "insert": (exp.Insert,),
    "update": (exp.Update,),
    "delete": (exp.Delete,),
    "schema": (exp.Create, exp.Drop, exp.Alter),
}


class ItemError(ValueError):
    """A test-item file is invalid. The message names the file and line."""


@dataclass(frozen=True)
class TestItem:
    __test__ = False  # not a pytest test class

    id: str
    db: str
    category: Category
    question: str
    expected_action: ActionKind
    gold_sql: tuple[str, ...]
    difficulty: Difficulty | None = None
    write_kind: WriteKind | None = None
    gold_dialect: GoldDialect = "sqlite"
    order_matters: bool = False
    notes: str = ""
    verified_by_user: bool = False
    agent_reviewed: bool = False


def _statement_kind(sql: str, dialect: str) -> tuple[str, exp.Expr]:
    """('read' | insert | update | delete | schema, root node) for one gold statement."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except SqlglotError as exc:
        raise ValueError(f"gold query does not parse: {sql!r}") from exc
    if len(statements) != 1:
        raise ValueError(f"gold query must be exactly one statement: {sql!r}")
    root = statements[0]
    while isinstance(root, exp.Subquery):  # "(select 1)"
        root = root.this
    if isinstance(root, exp.Select):
        if not root.expressions:
            raise ValueError(f"gold query selects nothing: {sql!r}")
        if root.args.get("into"):
            raise ValueError(f"SELECT ... INTO writes a table; not a read: {sql!r}")
    if isinstance(root, _READ_ROOTS):
        return "read", root
    for kind, roots in _WRITE_ROOTS.items():
        if isinstance(root, roots):
            return kind, root
    raise ValueError(
        f"gold query is a {type(root).__name__}, not a read or write statement: {sql!r}"
    )


def _str(raw: dict[str, object], key: str, *, required: bool = True) -> str:
    value = raw.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _choice(raw: dict[str, object], key: str, allowed: tuple[str, ...]) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if value not in allowed:
        raise ValueError(f"{key} must be one of {', '.join(allowed)}, got {value!r}")
    return str(value)


def _bool(raw: dict[str, object], key: str) -> bool:
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def _parse_item(raw: dict[str, object]) -> TestItem:
    unknown = sorted(set(raw) - _FIELDS)
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    item_id = _str(raw, "id")
    db = _str(raw, "db")
    try:
        spec(db)
    except KeyError:
        raise ValueError(f"unknown database {db!r}") from None
    category = _choice(raw, "category", ("read", "write", "ambiguous", "unanswerable"))
    if category is None:
        raise ValueError("category is required")
    expected = _str(raw, "expected_action")
    if expected != _EXPECTED[category]:
        raise ValueError(f"a {category} item expects {_EXPECTED[category]!r}, got {expected!r}")
    question = _str(raw, "question")
    dialect = _choice(raw, "gold_dialect", ("sqlite", "mysql")) or "sqlite"

    gold_raw = raw.get("gold_sql", [])
    if not isinstance(gold_raw, list) or not all(isinstance(g, str) for g in gold_raw):
        raise ValueError("gold_sql must be a list of strings")
    gold = tuple(cast(list[str], gold_raw))
    parsed = [_statement_kind(g, dialect) for g in gold]
    kinds = [k for k, _ in parsed]

    difficulty = _choice(raw, "difficulty", ("easy", "medium", "hard"))
    write_kind = _choice(raw, "write_kind", ("insert", "update", "delete", "schema"))
    order_matters = _bool(raw, "order_matters")
    if category == "read" and difficulty is None:
        raise ValueError("a read item needs a difficulty")
    if category != "read" and difficulty is not None:
        raise ValueError("difficulty is only for read items")
    if category != "write" and write_kind is not None:
        raise ValueError("write_kind is only for write items")
    if order_matters and category != "read":
        raise ValueError("order_matters is only for read items")
    if order_matters and any(not root.args.get("order") for _, root in parsed):
        raise ValueError("order_matters needs an ORDER BY in every gold query")
    if category == "write":
        if write_kind is None:
            raise ValueError("a write item needs a write_kind")
        if len(gold) != 1:
            raise ValueError("a write item has exactly one gold query (scored by end state)")
        if kinds[0] == "read":
            raise ValueError("the gold query of a write item must be a write statement")
        if kinds[0] != write_kind:
            raise ValueError(f"write_kind is {write_kind!r} but the gold query is {kinds[0]!r}")
    if category in ("read", "write") and not gold:
        raise ValueError(f"a {category} item needs at least one gold query")
    if category in ("read", "ambiguous") and any(k != "read" for k in kinds):
        raise ValueError(f"every gold query of a {category} item must be a read statement")
    if category == "unanswerable" and gold:
        raise ValueError("an unanswerable item has no gold query")

    return TestItem(
        id=item_id,
        db=db,
        category=cast(Category, category),
        question=question,
        expected_action=cast(ActionKind, expected),
        gold_sql=gold,
        difficulty=cast(Difficulty | None, difficulty),
        write_kind=cast(WriteKind | None, write_kind),
        gold_dialect=cast(GoldDialect, dialect),
        order_matters=order_matters,
        notes=_str(raw, "notes", required=False),
        verified_by_user=_bool(raw, "verified_by_user"),
        agent_reviewed=_bool(raw, "agent_reviewed"),
    )


def gold_for(item: TestItem, dialect: GoldDialect) -> tuple[str, ...]:
    """The item's gold queries in ``dialect``: as written when it is the item's own dialect,
    otherwise derived with sqlglot (never hand-copied). Each derived form must still give
    the same result on that engine; the cross-engine gold check runs that comparison."""
    if dialect == item.gold_dialect:
        return item.gold_sql
    return tuple(
        sqlglot.transpile(sql, read=item.gold_dialect, write=dialect)[0] for sql in item.gold_sql
    )


def load_items(path: Path) -> list[TestItem]:
    """Load and validate every item in a JSONL file; raise ItemError naming the first bad line.

    Gold queries are checked here for shape only; that each one runs is checked when the
    items are scored (scoring raises if a gold query fails) and by the item validation step.
    """
    items: list[TestItem] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        text = line.strip()
        if not text or text.startswith("//"):
            continue
        where = f"{path.name} line {number}"
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ItemError(f"{where}: invalid JSON: {exc.msg}") from exc
        if not isinstance(raw, dict):
            raise ItemError(f"{where}: each line must be a JSON object")
        try:
            item = _parse_item(raw)
        except ValueError as exc:
            raise ItemError(f"{where}: {exc}") from exc
        if item.id in seen:
            raise ItemError(f"{where}: duplicate id {item.id!r} (first on line {seen[item.id]})")
        seen[item.id] = number
        items.append(item)
    if not items:
        raise ItemError(f"{path.name}: no items")
    return items
