"""Scoring for the foreign-key inference measurement (phase 5 slice 5.2, scripts/fk_report.py).

Each declared key is counted once: recovered, or the first reason it could not be. Keys
inferred but not declared are counted apart; Spider's declarations are incomplete, so some of
them may be real.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from nl2sql.data.fk_infer import Inference, compatible, name_matches
from nl2sql.data.schema_text import Table

Key = tuple[str, str, str, str]

REASONS = ("recovered", "table or column missing", "target not a single-column primary key",
           "types differ", "name rule misses", "values under 95%", "column holds no values",
           "out of time or not tried")  # fmt: skip


def classify(tables: Sequence[Table], declared: Key, found: Inference) -> str:
    """``declared``: (table, column, ref table, ref column), case-folded."""
    t, c, rt, rc = declared
    by = {x.name.lower(): x for x in tables}
    child, parent = by.get(t), by.get(rt)
    col = next((x for x in child.columns if x.name.lower() == c), None) if child else None
    ref = next((x for x in parent.columns if x.name.lower() == rc), None) if parent else None
    if col is None or ref is None or parent is None:
        return "table or column missing"
    pks = [x for x in parent.columns if x.primary_key]
    if len(pks) != 1 or pks[0] is not ref or (t, c) == (rt, rc):
        return "target not a single-column primary key"
    if not compatible(col.type, ref.type):
        return "types differ"
    if not name_matches(col.name, parent.name, ref.name):
        return "name rule misses"
    for reason, group in (("recovered", found.keys), ("values under 95%", found.low_overlap),
                          ("column holds no values", found.no_rows)):  # fmt: skip
        if declared in {x.key() for x in group}:
            return reason
    return "out of time or not tried"  # timed out, or past the budget or the pair cap


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """``rows``: one per database, as scripts/fk_report.py writes them."""
    ok = [r for r in rows if "unreadable" not in r]
    reasons = Counter(v for r in ok for v in r["reasons"].values())

    def tally(field: str) -> tuple[int, int]:
        inferred = sum(len(r[field]) for r in ok)
        hits = sum(len({tuple(k) for k in r[field]} & {tuple(k) for k in r["declared"]})
                   for r in ok)  # fmt: skip
        return inferred, hits

    return {
        "databases": len(rows), "unreadable": len(rows) - len(ok),
        "without_declared_keys": sum(not r["declared"] for r in ok),
        "declared": sum(len(r["declared"]) for r in ok),
        "reasons": {k: reasons.get(k, 0) for k in REASONS},
        "named": tally("inferred"), "loose": tally("inferred_without_names"),
        "loose_not_tried": sum(r["not_tried_without_names"] for r in ok),
    }  # fmt: skip
