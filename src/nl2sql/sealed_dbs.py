"""Sample databases for the sealed test set (PLAN.md §7 "Development and sealed sets", slice 4.11).

Kept apart from `nl2sql.sample_dbs.DATABASES` (the development set's three databases), so
the training leak checks and the development-set scoring code keep their meaning.
`nl2sql.sample_dbs.spec` finds a database in either registry.

The databases are data, not code: eval/items/sealed_dbs.json, drafted (with the items in
eval/items/sealed_v1.jsonl) by a fresh agent given only PLAN.md §7's specification. A drafted
Python module would run on import with the user's rights; a JSON file cannot (security review,
4.11). Every field is validated here before it reaches a `Database`, because names and a few
fields end up in DDL that the MySQL admin account runs:

    {"databases": [{"name": "marina", "tables": [{
        "name": "dock", "primary_key": ["id"],
        "columns": [{"name": "id", "type": "INT", "not_null": true}, ...],
        "rows": [[1], [2], [3]]}]}]}

Column keys: name, type (INT, TEXT, MONEY, REAL, DATE, DATETIME), not_null, unique,
references {table, column, on_delete: CASCADE | SET NULL | RESTRICT | null}, max_len (1-255),
case_sensitive, autoincrement, volatile. No triggers. Row values: integers, numbers, strings
or null. Foreign keys, primary keys and value formats are then checked by `Database` and `Table`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

from nl2sql.sample_dbs import (
    DATABASES,
    ColType,
    Column,
    Database,
    ForeignKey,
    OnDelete,
    Table,
    Value,
)

SEALED_FILE = Path(__file__).resolve().parents[2] / "eval" / "items" / "sealed_dbs.json"
_DB_NAME = re.compile(r"[a-z][a-z0-9_]{0,24}")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_ON_DELETE = {None, "CASCADE", "SET NULL", "RESTRICT"}
_COLUMN_FLAGS = ("not_null", "unique", "case_sensitive", "autoincrement", "volatile")
_COLUMN_KEYS = {"name", "type", "references", "max_len", *_COLUMN_FLAGS}


class SealedDefinitionError(ValueError):
    """eval/items/sealed_dbs.json does not describe valid sample databases."""


def _keys(where: str, raw: object, allowed: set[str], required: set[str]) -> dict[str, object]:
    if not isinstance(raw, dict):
        raise SealedDefinitionError(f"{where}: must be an object")
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise SealedDefinitionError(f"{where}: unknown key(s) {unknown}")
    missing = sorted(required - set(raw))
    if missing:
        raise SealedDefinitionError(f"{where}: missing key(s) {missing}")
    return cast(dict[str, object], raw)


def _identifier(where: str, value: object, pattern: re.Pattern[str] = _IDENTIFIER) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise SealedDefinitionError(f"{where}: {value!r} is not a plain identifier")
    return value


def _list(where: str, value: object) -> list[object]:
    if not isinstance(value, list):
        raise SealedDefinitionError(f"{where}: must be a list")
    return value


def _column(where: str, raw: object) -> Column:
    col = _keys(where, raw, _COLUMN_KEYS, {"name", "type"})
    name = _identifier(f"{where}.name", col["name"])
    type_name = col["type"]
    if type_name not in ColType.__members__:
        raise SealedDefinitionError(
            f"{where}.type: {type_name!r} is not one of {list(ColType.__members__)}"
        )
    flags: dict[str, bool] = {}
    for flag in _COLUMN_FLAGS:
        value = col.get(flag, False)
        if not isinstance(value, bool):
            raise SealedDefinitionError(f"{where}.{flag}: must be true or false")
        flags[flag] = value
    max_len = col.get("max_len", 100)
    if isinstance(max_len, bool) or not isinstance(max_len, int) or not 1 <= max_len <= 255:
        raise SealedDefinitionError(f"{where}.max_len: must be an integer from 1 to 255")
    references = None
    if col.get("references") is not None:
        ref = _keys(f"{where}.references", col["references"], {"table", "column", "on_delete"},
                    {"table"})  # fmt: skip
        on_delete = ref.get("on_delete")
        if on_delete not in _ON_DELETE:
            raise SealedDefinitionError(f"{where}.references.on_delete: {on_delete!r} not allowed")
        references = ForeignKey(
            _identifier(f"{where}.references.table", ref["table"]),
            _identifier(f"{where}.references.column", ref.get("column", "id")),
            cast(OnDelete | None, on_delete),
        )
    return Column(name, ColType[str(type_name)], references=references, max_len=max_len, **flags)


def _table(where: str, raw: object) -> Table:
    table = _keys(where, raw, {"name", "primary_key", "columns", "rows"},
                  {"name", "primary_key", "columns", "rows"})  # fmt: skip
    name = _identifier(f"{where}.name", table["name"])
    columns = tuple(
        _column(f"{where}.columns[{k}]", c)
        for k, c in enumerate(_list(f"{where}.columns", table["columns"]))
    )
    key = tuple(
        _identifier(f"{where}.primary_key", k)
        for k in _list(f"{where}.primary_key", table["primary_key"])
    )
    rows: list[tuple[Value, ...]] = []
    for r, row in enumerate(_list(f"{where}.rows", table["rows"])):
        for value in _list(f"{where}.rows[{r}]", row):
            if isinstance(value, bool) or not isinstance(value, int | float | str | type(None)):
                raise SealedDefinitionError(f"{where}.rows[{r}]: {value!r} is not a plain value")
        rows.append(tuple(cast(list[Value], row)))
    try:
        return Table(name, columns, key, tuple(rows))
    except ValueError as exc:
        raise SealedDefinitionError(f"{where}: {exc}") from exc


def load_sealed(path: Path) -> dict[str, Database]:
    """Read and validate the sealed databases; an absent file gives an empty registry."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SealedDefinitionError(f"{path.name}: not valid JSON ({exc})") from exc
    top = _keys(path.name, raw, {"databases"}, {"databases"})
    out: dict[str, Database] = {}
    for d, entry in enumerate(_list("databases", top["databases"])):
        where = f"databases[{d}]"
        db = _keys(where, entry, {"name", "tables"}, {"name", "tables"})
        name = _identifier(f"{where}.name", db["name"], _DB_NAME)
        if name in DATABASES or name in out:
            raise SealedDefinitionError(f"{where}.name: {name!r} is already used")
        tables = tuple(
            _table(f"{name}.tables[{t}]", tbl)
            for t, tbl in enumerate(_list(f"{where}.tables", db["tables"]))
        )
        try:
            out[name] = Database(name, tables)
        except ValueError as exc:
            raise SealedDefinitionError(f"{name}: {exc}") from exc
    return out


SEALED_DATABASES: dict[str, Database] = load_sealed(SEALED_FILE)
