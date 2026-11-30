"""The run-time prompt, shared by training and inference (PLAN.md §4.1, §4.2, §6; slice 4.1).

prompt-v2 replaces the phase 0 read-only prompt (``e2e.build_messages``, kept unchanged so phase
1 baselines stay reproducible): the system prompt allows one write as well as one read, and
the schema is the compact format of PLAN §4.1 (``schema_text.render``: tables, columns,
types, primary keys, a few example values, foreign keys). The evaluation runner moves to
this prompt in slice 4.6, so base and fine-tuned models are compared on the same prompt.

"Train as deployed" (PLAN §6): every optional part of the prompt is present in training and
left out at random in a share of examples, so leaving one out at run time is not a prompt
the model has never seen. Optional parts today: the example values and the foreign-key
lines; hints when an example has them.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from nl2sql.data.records import Example
from nl2sql.data.schema_text import Table, read_schema, render

PROMPT_VERSION = "prompt-v2"

SYSTEM_PROMPT = """You translate requests about a SQLite database into SQL.
Reply with exactly one line, in one of these forms and nothing else:
SQL: <one SQLite statement on a single line: SELECT to read; INSERT, UPDATE, DELETE, CREATE or ALTER to change data or schema>
CLARIFY: <one short question to the user, if the request is ambiguous>
REFUSE: <short reason, if the database cannot answer the request>"""  # noqa: E501

OPTIONAL_PARTS = ("values", "foreign_keys", "hints")
IGNORE = -100  # label of a token that carries no loss


def build_prompt(
    db_path: Path,
    question: str,
    *,
    values: bool = True,
    foreign_keys: bool = True,
    hints: str | None = None,
) -> tuple[str, str]:
    return _prompt(read_schema(db_path), question, values, foreign_keys, hints)


def _prompt(
    tables: Sequence[Table], question: str, values: bool, foreign_keys: bool, hints: str | None
) -> tuple[str, str]:
    return prompt_from_schema(
        render(tables, values=values, foreign_keys=foreign_keys), question, hints
    )


def prompt_from_schema(
    schema: str, question: str, hints: str | None = None, examples: str | None = None
) -> tuple[str, str]:
    """System and user text around an already rendered schema (phase 5 context builder).
    ``examples``: an ``example_memory.render_examples`` block (slice 5.4); without it the text
    is exactly prompt-v2."""
    user = f"Database schema:\n{schema}\n\n"
    if hints:
        user += f"Hints: {hints}\n\n"
    if examples:
        user += f"Examples:\n{examples}\n\n"
    return SYSTEM_PROMPT, user + f"Question: {question}"


def _present(tables: Sequence[Table], hints: str | None) -> dict[str, bool]:
    names = {t.name for t in tables}
    return {
        "values": any(c.values for t in tables for c in t.columns),
        "foreign_keys": any(ref in names for t in tables for _, ref, _ in t.foreign_keys),
        "hints": bool(hints),
    }


@dataclass(frozen=True)
class Formatted:
    messages: list[dict[str, str]]
    dropped: tuple[str, ...] = field(default=())


def to_messages(
    example: Example, data_root: Path, rng: random.Random, *, drop_share: float
) -> Formatted:
    """System, user and assistant turns; each optional part is left out with ``drop_share``.

    One draw per optional part, whether or not the example has it, so the draws stay aligned
    across examples and reruns. A drop is recorded only when the part was present, so the
    index does not overstate how often the model saw a prompt without it."""
    tables = read_schema(data_root / example.db_path)
    present = _present(tables, example.hints)
    draws = {part: rng.random() < drop_share and present[part] for part in OPTIONAL_PARTS}
    system, user = _prompt(
        tables,
        example.question,
        not draws["values"],
        not draws["foreign_keys"],
        None if draws["hints"] else example.hints,
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
        {"role": "assistant", "content": example.target_line()},
    ]
    return Formatted(messages, tuple(p for p in OPTIONAL_PARTS if draws[p]))


def answer_only_labels(prompt_ids: Sequence[int], full_ids: Sequence[int]) -> list[int]:
    """Labels for one training sequence: the prompt carries no loss, only the answer does.

    ``prompt_ids`` is the tokenised conversation up to the assistant turn (with the
    generation prompt); ``full_ids`` is the whole conversation. The training notebooks check
    this on the real tokenizer before training starts."""
    n = len(prompt_ids)
    if list(full_ids[:n]) != list(prompt_ids):
        raise ValueError("the prompt tokens are not a prefix of the full sequence")
    if len(full_ids) <= n:
        raise ValueError("no answer tokens after the prompt")
    return [IGNORE] * n + list(full_ids[n:])
