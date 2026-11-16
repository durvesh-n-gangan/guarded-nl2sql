"""Normalise SQL for training targets: one statement, one line, one style (SQLite dialect).

Spider writes many string values in double quotes (``country = "France"``). SQLite reads a
double-quoted word as a string only when no column of that name exists; MySQL reads it as
an identifier when ANSI_QUOTES is on, and other engines always do. Teaching the model that
habit would make its SQL depend on an engine quirk, so a double-quoted word that is not a
known table, column or alias becomes a single-quoted literal. Callers verify that the
normalised statement returns the same result as the original before keeping it
(nl2sql.data.spider), so the rewrite can never silently change a query's meaning.
"""

from __future__ import annotations

from collections.abc import Iterable

import sqlglot
from sqlglot import TokenType, exp
from sqlglot.errors import SqlglotError

_NO_SPACE_BEFORE = frozenset({TokenType.COMMA, TokenType.R_PAREN, TokenType.DOT})
_NO_SPACE_AFTER = frozenset({TokenType.L_PAREN, TokenType.DOT})
_NAMES_A_TABLE = frozenset({TokenType.INTO, TokenType.TABLE, TokenType.JOIN, TokenType.FROM})


class NormaliseError(ValueError):
    """The SQL cannot be used as a training target."""


def _parse(sql: str) -> exp.Expr:
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except SqlglotError as exc:
        raise NormaliseError(f"does not parse: {exc}") from exc
    if len(statements) != 1:
        raise NormaliseError(f"expected one statement, found {len(statements)}")
    return statements[0]


def _aliases(root: exp.Expr) -> set[str]:
    names = {a.alias.lower() for a in root.find_all(exp.Alias) if a.alias}
    names |= {t.alias.lower() for t in root.find_all(exp.Table) if t.alias}
    names |= {c.alias.lower() for c in root.find_all(exp.CTE) if c.alias}
    return names


def _fix_double_quoted_strings(root: exp.Expr, known: set[str]) -> exp.Expr:
    def swap(node: exp.Expr) -> exp.Expr:
        if (
            isinstance(node, exp.Column)
            and not node.table
            and isinstance(node.this, exp.Identifier)
            and node.this.quoted
            and node.name.lower() not in known
        ):
            return exp.Literal.string(node.name)
        return node

    return root.transform(swap)


def normalise(sql: str, names: Iterable[str]) -> str:
    """One-line SQLite text for ``sql``. ``names`` are the database's table and column names.

    Only two things change: double-quoted words that are not names become single-quoted
    strings, and runs of whitespace (and comments, and a final ``;``) become one space or
    nothing. Everything else stays as the author wrote it."""
    if not sql.strip():
        raise NormaliseError("empty")
    root = _parse(sql)
    known = {n.lower() for n in names} | _aliases(root)
    to_string = {
        c.name
        for c in root.find_all(exp.Column)
        if not c.table
        and isinstance(c.this, exp.Identifier)
        and c.this.quoted
        and c.name.lower() not in known
    }
    try:
        tokens = [t for t in sqlglot.tokenize(sql, read="sqlite")]
    except SqlglotError as exc:  # pragma: no cover - parse() above tokenized the same text
        raise NormaliseError(f"does not tokenize: {exc}") from exc
    while tokens and tokens[-1].token_type == TokenType.SEMICOLON:
        tokens.pop()
    pieces: list[str] = []
    previous_end = -1
    for i, token in enumerate(tokens):
        text = sql[token.start : token.end + 1]
        if token.token_type == TokenType.STRING and ("\n" in text or "\r" in text):
            raise NormaliseError("a string value contains a line break")
        before = tokens[i - 1].token_type if i else None
        after = tokens[i + 1].token_type if i + 1 < len(tokens) else None
        if (
            token.token_type == TokenType.IDENTIFIER
            and text.startswith('"')
            and token.text in to_string
            and TokenType.DOT not in (before, after)
            and before != TokenType.ALIAS
        ):
            text = "'" + token.text.replace("'", "''") + "'"
        call = (
            token.token_type == TokenType.L_PAREN
            and before == TokenType.VAR
            and (i < 2 or tokens[i - 2].token_type not in _NAMES_A_TABLE)
        )  # count (x) -> count(x); INSERT INTO t (a) keeps its space
        tight = token.token_type in _NO_SPACE_BEFORE or before in _NO_SPACE_AFTER or call
        if pieces and not tight and sql[previous_end + 1 : token.start] != "":
            pieces.append(" ")
        pieces.append(text)
        previous_end = token.end
    out = "".join(pieces)
    if "\n" in out or "\r" in out:
        raise NormaliseError("could not be written on one line")
    return out


def outer_ordered(sql: str) -> bool:
    """True when the outermost query orders its rows (an ORDER BY in a subquery or a CTE
    does not count, nor does one inside a string)."""
    try:
        root = _parse(sql)
    except NormaliseError:
        return False
    return root.args.get("order") is not None


def skeleton(sql: str, names: Iterable[str] = ()) -> str:
    """The statement with literals replaced by ``?`` and unquoted identifiers folded to lower
    case: two statements with the same skeleton differ only in their values. Unparseable
    input is returned stripped and with whitespace collapsed."""
    try:
        root = _parse(sql)
    except NormaliseError:
        return " ".join(sql.split())
    known = {n.lower() for n in names} | _aliases(root)
    root = _fix_double_quoted_strings(root, known)

    def mask(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Literal):
            return exp.Placeholder()
        if isinstance(node, exp.Identifier) and not node.quoted:
            return exp.to_identifier(node.name.lower())
        return node

    return root.transform(mask).sql(dialect="sqlite")
