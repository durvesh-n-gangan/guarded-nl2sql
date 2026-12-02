"""Near-miss reads for preference training (phase 9 slice 9.3; PLAN §6 stretch goal 1, changed
3 Dec to a DPO step with the user's agreement).

A gold read is changed in one small way that a model plausibly gets wrong: a filter condition
dropped, a LEFT JOIN made inner, DISTINCT added or removed, MIN/MAX or SUM/AVG swapped, a
comparison loosened or tightened, or a sort direction under LIMIT flipped. ``near_misses``
keeps a change only if it runs through the read executor (read-only connection, authorizer,
time limit) and returns a different result from the gold query, compared as write and read
consensus compare results (``consensus.result_key``: rows as a multiset, column order
ignored). The changed queries are training data only; they are never offered as answers.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from nl2sql.consensus import result_key
from nl2sql.executor.sqlite_read import ReadRefused, run_read

Mutation = tuple[str, str]  # (kind, SQLite statement)
_SWAP_AGG: dict[type[exp.Expr], Callable[[exp.Expr], exp.Expr]] = {
    exp.Max: lambda n: exp.Min(this=n.this.copy()),
    exp.Min: lambda n: exp.Max(this=n.this.copy()),
    exp.Sum: lambda n: exp.Avg(this=n.this.copy()),
    exp.Avg: lambda n: exp.Sum(this=n.this.copy()),
}
_SWAP_CMP: dict[type[exp.Expr], type[exp.Expr]] = {
    exp.GT: exp.GTE, exp.GTE: exp.GT, exp.LT: exp.LTE, exp.LTE: exp.LT,
}  # fmt: skip


def _render(tree: exp.Expr) -> str:
    return tree.sql(dialect="sqlite")


def _parse(sql: str) -> exp.Select | None:
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except SqlglotError:
        return None
    return tree if isinstance(tree, exp.Select) else None


def _conjuncts(node: exp.Expr) -> list[exp.Expr]:
    if isinstance(node, exp.And):
        return _conjuncts(node.this) + _conjuncts(node.expression)
    return [node]


def _drop_condition(root: exp.Select) -> list[str]:
    where = root.args.get("where")
    if where is None:
        return []
    parts = _conjuncts(where.this)
    if len(parts) == 1:
        tree = root.copy()
        tree.set("where", None)
        return [_render(tree)]
    out = []
    for skip in range(len(parts)):
        tree = root.copy()
        rest = [p.copy() for i, p in enumerate(parts) if i != skip]
        tree.set("where", exp.Where(this=exp.and_(*rest)))
        out.append(_render(tree))
    return out


def _first(root: exp.Select, test: Callable[[exp.Expr], bool]) -> exp.Expr | None:
    return next((n for n in root.walk() if test(n)), None)


def _one_change(root: exp.Select, test: Callable[[exp.Expr], bool],
                change: Callable[[exp.Expr], exp.Expr | None]) -> list[str]:  # fmt: skip
    """Copy the tree and apply ``change`` to its first node passing ``test``: a new node
    replaces it, None means the node was changed in place."""
    tree = root.copy()
    node = _first(tree, test)
    if node is None:
        return []
    new = change(node)
    if new is not None:
        node.replace(new)
    return [_render(tree)]


def _set(node: exp.Expr, key: str, value: object) -> None:
    node.set(key, value)


def _flip_order(node: exp.Expr) -> None:
    """Flip the direction and keep SQLite's default NULL placement for the new direction, so
    the rendered text gains no NULLS clause or ASC keyword (formatting cues gold queries lack)."""
    desc = not node.args.get("desc")
    node.set("desc", True if desc else None)  # ascending is written without ASC, as gold is
    node.set("nulls_first", not desc)


def canonical(db: Path, gold: str, *, timeout_s: float = 5.0) -> str | None:
    """The gold read rendered as its near misses are, so a pair differs in meaning and not in
    formatting; None unless the rendering runs and returns the gold query's result."""
    root = _parse(gold)
    if root is None:
        return None
    text = _render(root)
    try:
        same = result_key(run_read(db, text, timeout_s=timeout_s)) == result_key(
            run_read(db, gold, timeout_s=timeout_s))  # fmt: skip
    except ReadRefused:
        return None
    return text if same else None


def mutations(sql: str) -> list[Mutation]:
    """Every one-step change of a plain SELECT, in a fixed order; [] for anything else."""
    root = _parse(sql)
    if root is None:
        return []
    out: list[Mutation] = [("drop_condition", s) for s in _drop_condition(root)]

    def left_join(n: exp.Expr) -> bool:
        return isinstance(n, exp.Join) and str(n.args.get("side", "")).upper() == "LEFT"

    out += [("inner_join", s) for s in _one_change(root, left_join,
                                                   lambda n: _set(n, "side", None))]  # fmt: skip
    if root.args.get("distinct"):
        out += [("distinct", s) for s in _one_change(
            root, lambda n: n is not None and isinstance(n, exp.Select),
            lambda n: _set(n, "distinct", None))]  # fmt: skip
    elif _first(root, lambda n: isinstance(n, exp.Count) and isinstance(n.this, exp.Distinct)):
        out += [("distinct", s) for s in _one_change(
            root, lambda n: isinstance(n, exp.Count) and isinstance(n.this, exp.Distinct),
            lambda n: exp.Count(this=n.this.expressions[0].copy()))]  # fmt: skip
    else:  # the other direction: DISTINCT added where the gold has none (slice 9.3 review)
        out += [("distinct", s) for s in _one_change(
            root, lambda n: isinstance(n, exp.Select),
            lambda n: _set(n, "distinct", exp.Distinct()))]  # fmt: skip
    out += [("aggregate", s) for s in _one_change(
        root, lambda n: type(n) in _SWAP_AGG, lambda n: _SWAP_AGG[type(n)](n))]  # fmt: skip

    def in_where(n: exp.Expr) -> bool:
        return n.find_ancestor(exp.Where) is not None

    def swap_logic(n: exp.Expr) -> exp.Expr:
        new = exp.Or if isinstance(n, exp.And) else exp.And
        return new(this=n.this.copy(), expression=n.expression.copy())

    out += [("and_or", s) for s in _one_change(
        root, lambda n: isinstance(n, (exp.And, exp.Or)) and in_where(n), swap_logic)]  # fmt: skip
    out += [("not_equal", s) for s in _one_change(
        root, lambda n: isinstance(n, exp.EQ) and in_where(n)
        and isinstance(n.expression, exp.Literal),
        lambda n: exp.NEQ(this=n.this.copy(), expression=n.expression.copy()))]  # fmt: skip

    def flip(n: exp.Expr) -> exp.Expr:
        return _SWAP_CMP[type(n)](this=n.this.copy(), expression=n.expression.copy())

    out += [("comparison", s) for s in _one_change(root, lambda n: type(n) in _SWAP_CMP, flip)]
    if root.args.get("limit") is not None:
        out += [("order", s) for s in _one_change(
            root, lambda n: isinstance(n, exp.Ordered),
            _flip_order)]  # fmt: skip
    return [(k, s) for k, s in out if s != _render(root)]


def near_misses(db: Path, gold: str, *, timeout_s: float = 5.0) -> list[Mutation]:
    """The mutations of ``gold`` that run on ``db`` through the read executor and return a
    different result; [] if the gold query itself does not run."""
    try:
        want = result_key(run_read(db, gold, timeout_s=timeout_s))
    except ReadRefused:
        return []
    kept = []
    for kind, sql in mutations(gold):
        try:
            got = result_key(run_read(db, sql, timeout_s=timeout_s))
        except ReadRefused:
            continue
        if got != want:
            kept.append((kind, sql))
    return kept


def pick(
    kept: list[Mutation], used: dict[str, int], capped: dict[str, int], seed: str
) -> Mutation | None:
    """One near miss for an example: among kinds not at their cap (``capped``: kind -> most
    allowed), the least used so far, ties broken by a per-example seed; None if every kind
    available is at its cap. Keeps one plentiful kind from crowding out the others."""
    import random

    open_ = [(k, s) for k, s in kept if used.get(k, 0) < capped.get(k, len(kept) + 10**9)]
    if not open_:
        return None
    least = min(used.get(k, 0) for k, _ in open_)
    rng = random.Random(seed)  # noqa: S311 - reproducible, not a secret
    return rng.choice([(k, s) for k, s in open_ if used.get(k, 0) == least])
