"""Table retrieval (PLAN.md §4.1 size rule; phase 5 slice 5.5).

The whole schema goes in the prompt up to ``RETRIEVE_ABOVE`` tables. Above that, tables are
ranked by the question's words, compared after folding and making plurals singular:
- words in the table's name, scored by the share of the name they cover, times three;
- words in its column names, one each;
- value matches in its columns (``value_match``), three each.
The top ``k`` tables that score at all are kept, plus every table whose foreign keys join two
kept ones (a bridge such as ``singer_in_concert``), in schema order. When nothing scores, the
first ``k`` tables are kept.

Only the needed-table recall is measured here (scripts/tables_report.py). The prompt is not
changed by default: the model never saw partial schemas in training (PLAN §6, and a fine-tune
in the sources lost 9 points on table subsets it had not seen), and ``k`` is to be tuned on
the test set (PLAN §4.1).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from nl2sql.data.fk_infer import _singular
from nl2sql.data.schema_text import Table
from nl2sql.data.value_match import _COMMON, MAX_QUESTION_WORDS, Match, _fold

RETRIEVE_ABOVE = 20
DEFAULT_K = 10
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _tokens(name: str) -> set[str]:
    words = _fold(_CAMEL.sub(" ", name)).split()
    return {_singular(w) for w in words}


def _question_words(question: str) -> set[str]:
    words = _fold(question).split()[:MAX_QUESTION_WORDS]
    return {_singular(w) for w in words if w not in _COMMON}


def _scores(
    tables: Sequence[Table], question: str, matches: Sequence[Match]
) -> list[tuple[float, int, str]]:
    asked = _question_words(question)
    hits: dict[str, int] = {}
    for m in matches:
        hits[m.table] = hits.get(m.table, 0) + 1
    scored = []
    for i, t in enumerate(tables):
        name = _tokens(t.name)
        columns = set().union(*(_tokens(c.name) for c in t.columns)) if t.columns else set()
        score = (
            (3 * len(asked & name) / len(name) if name else 0.0)
            + len(asked & columns)
            + 3 * hits.get(t.name, 0)
        )
        scored.append((score, i, t.name))
    return scored


def rank_tables(tables: Sequence[Table], question: str, matches: Sequence[Match] = ()) -> list[str]:
    """Table names, best first; ties in schema order."""
    return [
        n for _, _, n in sorted(_scores(tables, question, matches), key=lambda s: (-s[0], s[1]))
    ]


def retrieve(
    tables: Sequence[Table], question: str, matches: Sequence[Match] = (), *, k: int = DEFAULT_K
) -> list[str]:
    """Names of the kept tables in schema order: the top ``k`` that score, plus bridges.
    Foreign-key targets are compared case-insensitively, as SQLite resolves them."""
    if k < 1:
        raise ValueError("k must be at least 1")
    ranked = sorted(_scores(tables, question, matches), key=lambda s: (-s[0], s[1]))
    chosen = {n for score, _, n in ranked[:k] if score > 0}
    if not chosen:
        chosen = {t.name for t in tables[:k]}
    lowered = {n.lower() for n in chosen}
    for t in tables:
        targets = {ref.lower() for _, ref, _ in t.foreign_keys}
        if t.name not in chosen and len(targets & lowered) >= 2:
            chosen.add(t.name)
    return [t.name for t in tables if t.name in chosen]


def prompt_tables(
    tables: Sequence[Table], question: str, matches: Sequence[Match] = (), *, k: int = DEFAULT_K
) -> tuple[Table, ...]:
    """The tables for the prompt: all of them up to ``RETRIEVE_ABOVE``, else the retrieved."""
    if len(tables) <= RETRIEVE_ABOVE:
        return tuple(tables)
    kept = set(retrieve(tables, question, matches, k=k))
    return tuple(t for t in tables if t.name in kept)


def needed_tables(sql: str, tables: Sequence[Table]) -> set[str] | None:
    """The schema's tables a (gold) query reads, by name, case-insensitively. Names are
    resolved per scope (sqlglot), so a CTE is not a table, yet a CTE named like a table still
    counts the table its own body reads. None if the query does not parse."""
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
        read = {
            src.name.lower()
            for scope in traverse_scope(tree)
            for src in scope.sources.values()
            if isinstance(src, exp.Table)
        }
    except (SqlglotError, RecursionError):
        return None
    by_name = {t.name.lower(): t.name for t in tables}
    return {by_name[n] for n in read if n in by_name}
