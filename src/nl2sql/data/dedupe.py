"""Deduplicate training examples by meaning (PLAN.md §6 "Count distinct questions, not
rows"; phase 3 slice 3.3).

Three rules, applied in input order (the first example of a group is kept, so callers put
the more trusted source first):
1. same database and the same SQL (whitespace and case folded): one meaning, whatever the
   wording (Spider gives most queries two phrasings);
2. for questions that state values: the same question pattern with the same SQL skeleton,
   values masked in both: templated rows that differ only in their values (Gretel repeats
   "Delete ... where x is 'A'" across many contexts);
3. on the same database, near-identical wording (rapidfuzz ratio >= 95 with values kept, so
   "from France" and "from Spain" stay apart): the same intent, often with an inconsistent
   gold query; the first is kept.
Clarify and refuse examples are compared on their question and target text instead of SQL.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from rapidfuzz import fuzz

from nl2sql.data.records import Dropped, Example
from nl2sql.data.sqlnorm import skeleton

NEAR = 95.0
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_PUNCT = re.compile(r"[^\w\s?]")


def question_key(question: str) -> str:
    """Lower case, quoted strings and numbers masked as ``?``, punctuation dropped."""
    text = _QUOTED.sub(" ? ", question.lower())
    text = _NUMBER.sub(" ? ", text)
    text = _PUNCT.sub(" ", text)
    return " ".join(text.split())


def _wording(question: str) -> str:
    return " ".join(_PUNCT.sub(" ", question.lower()).split())


def _sql_key(example: Example) -> str:
    return " ".join(example.target.lower().split())


def _shape(example: Example) -> str:
    if example.action != "sql":
        return f"{example.action}:{question_key(example.target)}"
    return skeleton(example.target)


def dedupe(
    examples: Sequence[Example],
) -> tuple[list[Example], list[Dropped], dict[str, Any]]:
    kept: list[Example] = []
    dropped: list[Dropped] = []
    by_sql: dict[tuple[str, str, str], str] = {}
    by_pattern: dict[tuple[str, str, str], str] = {}
    wordings: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for example in examples:
        sql_key = (example.db_id, example.action, _sql_key(example))
        pattern = (example.action, question_key(example.question), _shape(example))
        wording = _wording(example.question)
        # Rule 2 only for questions that carry values: the same plain question on another
        # database (another schema) is a different example.
        templated = bool(_QUOTED.search(example.question) or _NUMBER.search(example.question))
        reason = None
        if example.action == "sql" and sql_key in by_sql:
            reason = f"duplicate of {by_sql[sql_key]} (same SQL on the same database)"
        elif templated and pattern in by_pattern:
            reason = f"duplicate of {by_pattern[pattern]} (same question pattern and SQL shape)"
        else:
            for other_id, other in wordings[example.db_id]:
                if fuzz.ratio(wording, other) >= NEAR:
                    reason = f"duplicate of {other_id} (near-identical question)"
                    break
        if reason is not None:
            dropped.append(
                Dropped(example.id, example.db_id, example.question, example.target, reason)
            )
            continue
        kept.append(example)
        by_sql.setdefault(sql_key, example.id)
        if templated:
            by_pattern.setdefault(pattern, example.id)
        wordings[example.db_id].append((example.id, wording))
    stats = {
        "distinct_questions": len({question_key(e.question) for e in kept}),
        "rules": {"near_ratio": NEAR},
    }
    return kept, dropped, stats
