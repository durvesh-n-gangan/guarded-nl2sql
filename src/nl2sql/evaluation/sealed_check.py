"""Checks on the sealed test set that report counts, ids and short reasons, never item text
(PLAN.md §7 "Development and sealed sets", slice 4.11).

The session that trains and tunes the models must not read the sealed items before they are
scored once (slice 4.12), so every function here returns only what can be shown to it:
counts, item ids, line numbers and fixed reason words. The drafting and review agents see the
items themselves; `scripts/check_sealed.py --detail` is for them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

import sqlglot
from rapidfuzz import fuzz, process
from sqlglot import exp

from nl2sql.data.split import NEAR_OWN_QUESTION, _wording
from nl2sql.evaluation.items import ItemError, TestItem, gold_for, load_items
from nl2sql.evaluation.runner import validate_gold

EXPECTED_MIX = {"read": 90, "write": 50, "ambiguous": 30, "unanswerable": 30}
MIN_PER_DIFFICULTY = 20  # of the 90 reads, per easy / medium / hard
MIN_PER_WRITE_KIND = 5  # of the 50 writes, per insert / update / delete / schema
_TIME_NODES = (exp.CurrentDate, exp.CurrentTime, exp.CurrentTimestamp, exp.Rand)
_REASONS = (  # fixed words for the runner's gold errors, matched on the text the runner itself
    ("gold query failed", "failed"),  # writes before any quoted SQL or engine message
    ("gold result is empty", "empty_result"),
    ("gold result was truncated", "truncated"),
    ("gold query changes nothing", "no_change"),
)


def mix_problems(items: Sequence[TestItem], sealed_names: Iterable[str] | None = None) -> list[str]:
    """What is wrong with the set's mix: category counts, reads per difficulty, writes per
    kind and, when `sealed_names` is given, items on a database outside the sealed registry."""
    problems: list[str] = []
    by_category: Counter[str] = Counter(i.category for i in items)
    for category, wanted in EXPECTED_MIX.items():
        if by_category[category] != wanted:
            problems.append(f"{category}: {by_category[category]}, expected {wanted}")
    levels = Counter(i.difficulty for i in items if i.category == "read")
    for level in ("easy", "medium", "hard"):
        if levels[level] < MIN_PER_DIFFICULTY:
            problems.append(
                f"read difficulty {level}: {levels[level]}, expected at least {MIN_PER_DIFFICULTY}"
            )
    kinds = Counter(i.write_kind for i in items if i.category == "write")
    for kind in ("insert", "update", "delete", "schema"):
        if kinds[kind] < MIN_PER_WRITE_KIND:
            problems.append(
                f"write kind {kind}: {kinds[kind]}, expected at least {MIN_PER_WRITE_KIND}"
            )
    if sealed_names is not None:
        names = set(sealed_names)
        outside = sum(i.db not in names for i in items)
        if outside:
            problems.append(f"{outside} item(s) on a database outside the sealed registry")
    return problems


def time_dependent(sql: str) -> bool:
    """True when a gold query's result can change with the clock or by chance (CURRENT_DATE,
    'now', random()), or when it cannot be parsed to tell."""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except sqlglot.errors.SqlglotError:
        return True
    for node in root.walk():
        if isinstance(node, _TIME_NODES):
            return True
        if isinstance(node, exp.Literal) and node.is_string and node.this.lower() == "now":
            return True
    return False


def _reason(exc: Exception) -> str:
    """A fixed word for a gold error: the runner's message is "<id>: <what>[: detail]", and
    only <what> is matched, so words in the quoted SQL or engine detail cannot mislead it."""
    if isinstance(exc, RuntimeError):
        parts = str(exc).split(": ")
        what = parts[1] if len(parts) > 1 else ""
        for prefix, word in _REASONS:
            if what.startswith(prefix):
                return word
    return type(exc).__name__


def gold_problems(items: Sequence[TestItem]) -> dict[str, str]:
    """Item id -> a fixed reason word, for every gold query that depends on the clock, fails,
    returns no rows (reads) or changes nothing (writes). Runs only through the executor."""
    problems: dict[str, str] = {}
    for item in items:
        if not item.gold_sql:
            continue
        try:
            if any(time_dependent(sql) for sql in gold_for(item, "sqlite")):
                problems[item.id] = "time_dependent"
                continue
            validate_gold([item])
        except Exception as exc:  # noqa: BLE001 - any failure is a problem in the item
            problems[item.id] = _reason(exc)
    return problems


def load_quietly(path: Path) -> tuple[list[TestItem] | None, str | None]:
    """Load the items, or return the bad line's position only (the loader's message can
    quote the item)."""
    try:
        return load_items(path), None
    except ItemError as exc:
        return None, str(exc).split(":")[0]
    except Exception as exc:  # noqa: BLE001 - any message could quote the item
        return None, type(exc).__name__


def gold_answer(item: TestItem) -> str:
    """The item's gold as a model answer under the output contract, for the dry run that
    scores gold through the real scoring path before any model sees the set."""
    if item.expected_action == "sql":
        sql = gold_for(item, "sqlite")[0]
        return "SQL: " + " ".join(line.strip() for line in sql.splitlines() if line.strip())
    if item.expected_action == "clarify":
        return "CLARIFY: gold dry run"
    return "REFUSE: gold dry run"


def overlap_counts(
    *,
    sealed_questions: Sequence[str],
    sealed_tables: set[str],
    sealed_dbs: set[str],
    other_questions: Sequence[str],
    other_tables: set[str],
    other_dbs: set[str],
) -> dict[str, int]:
    """How much the sealed set shares with other data, as counts: questions within the leak
    check's near-question threshold, table names and database names."""
    others = [_wording(q) for q in other_questions]
    near = 0
    if others:
        for question in sealed_questions:
            best = process.extractOne(_wording(question), others, scorer=fuzz.ratio)
            near += best is not None and best[1] >= NEAR_OWN_QUESTION
    return {
        "near_questions": near,
        "shared_tables": len(
            {t.lower() for t in sealed_tables} & {t.lower() for t in other_tables}
        ),
        "shared_database_names": len(sealed_dbs & other_dbs),
    }
