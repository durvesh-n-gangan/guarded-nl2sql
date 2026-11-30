"""Spider dev as a public comparison point (phase 4, after slice 4.3).

Each dev question is put in the deployed prompt (prompt-v2, every optional part present) and
scored like a held-out read: the answer and the gold query both run through ``run_read``
(gate, read-only connection, authorizer, deadline) and must return the same rows. This is
execution accuracy measured with this project's executor, not the official Spider evaluator
(not downloaded), so it is close to, not identical with, the papers' "EX" numbers. A gold query
the executor will not run (for example a function outside the gate's allow-list) is set aside
and counted, never scored as the model's fault. None of the 20 dev databases is in the
training data (checked 19 Nov against data/final).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from nl2sql.data.context import build_context, config_named
from nl2sql.data.example_memory import Pair, render_examples, select
from nl2sql.data.schema_text import Table, read_schema
from nl2sql.data.value_match import ValueIndex, with_matches
from nl2sql.executor.sqlite_read import ReadRefused, run_read
from nl2sql.train.heldout import HeldoutItem
from nl2sql.train.prompt import prompt_from_schema


def load_spider_dev(
    dev_json: Path,
    root: Path,
    database_rel: str,
    *,
    context: str = "full",
    value_stats: dict[str, int] | None = None,
    chosen_examples: dict[str, list[Pair]] | None = None,
) -> list[HeldoutItem]:
    """``database_rel`` is the Spider ``database`` folder relative to ``root``. ``context``
    names a configuration in ``nl2sql.data.context.CONFIGS`` (phase 5 ablations); ``full`` is
    the deployed prompt-v2; ``full-matches`` adds value retrieval per question (slice 5.3).
    With value retrieval, a column whose values could not be read in time makes the prompts
    depend on the machine's speed, so it is an error; ``value_stats``, if given, receives
    the counts of capped columns (read only up to the cap) and of columns not read (a
    value too large, or past the per-database caps), both the same on every run.

    With example memory (``full-examples``), the other dev questions of the same database
    stand in for the user's confirmed pairs: only those whose gold query runs through the
    executor, never the scored question itself (a pair identical to it is left out too).
    ``chosen_examples``, if given, receives the pairs shown for each item id."""
    config = config_named(context)
    tables: dict[str, tuple[Table, ...]] = {}
    indexes: dict[str, ValueIndex] = {}
    schemas: dict[str, str] = {}
    items = []
    rows = json.loads(dev_json.read_text(encoding="utf-8"))
    pools: dict[str, list[Pair]] = {}
    if config.examples:
        for n, row in enumerate(rows):
            rel = _database(row, root, database_rel, n)
            # running the gold query only decides whether it could have been confirmed
            try:
                run_read(root / rel, row["query"])
            except ReadRefused as exc:
                if "time limit" in str(exc):  # would make the examples depend on machine speed
                    raise ValueError(f"entry {n}: gold query ran out of time") from exc
                continue
            pools.setdefault(rel, []).append(Pair(row["question"], row["query"]))
    for n, row in enumerate(rows):
        db_id = row["db_id"]
        rel = _database(row, root, database_rel, n)
        if rel not in tables:
            tables[rel] = read_schema(root / rel)
            schemas[rel] = build_context(tables[rel], config)
            if config.matches:
                index = ValueIndex.from_sqlite(root / rel, tables[rel])
                if index.skipped_columns:
                    raise ValueError(
                        f"{db_id}: {index.skipped_columns} columns' values not read in time"
                    )
                indexes[rel] = index
                if value_stats is not None:
                    for name in ("capped_columns", "not_read_columns"):
                        value_stats[name] = value_stats.get(name, 0) + getattr(index, name)
        schema = schemas[rel]
        if config.matches:  # per question; with no match this is the same text as `full`
            found = indexes[rel].match(row["question"])
            schema = build_context(with_matches(tables[rel], found), config)
        examples = None
        if config.examples:
            here = Pair(row["question"], row["query"])
            picked = select(pools.get(rel, []), row["question"], leave_out=here)
            examples = render_examples(picked) if picked else None
            if chosen_examples is not None:
                chosen_examples[f"spider-dev-{n}"] = picked
        system, user = prompt_from_schema(schema, row["question"], examples=examples)
        items.append(HeldoutItem(
            id=f"spider-dev-{n}", db_path=rel, category="read", write_kind=None, action="sql",
            messages=({"role": "system", "content": system}, {"role": "user", "content": user}),
            target=row["query"],
        ))  # fmt: skip
    return items


def _database(row: dict[str, str], root: Path, database_rel: str, n: int) -> str:
    db_id = row["db_id"]
    if not db_id or "/" in db_id or "\\" in db_id or db_id.startswith("."):
        raise ValueError(f"entry {n}: db_id {db_id!r} leaves the database folder")
    rel = f"{database_rel}/{db_id}/{db_id}.sqlite"
    if not (root / rel).resolve().is_relative_to((root / database_rel).resolve()):
        raise ValueError(f"entry {n}: db_id {db_id!r} leads out of the database folder")
    return rel


def split_runnable(
    items: Sequence[HeldoutItem], root: Path
) -> tuple[list[HeldoutItem], dict[str, str]]:
    """The items whose gold query runs through the executor, and why each other one does not."""
    runnable, broken = [], {}
    for item in items:
        try:
            run_read(root / item.db_path, item.target)
        except ReadRefused as exc:
            broken[item.id] = str(exc) or type(exc).__name__
        else:
            runnable.append(item)
    return runnable, broken


# where a bare query ends: a blank line, or a line opening a sentence (not "From", "Where": a
# query written in title case must not be cut)
PROSE = re.compile(r"\n\s*\n|\n(?=(?:This|It|Here|Note|The|Explanation|In|We|I)\b)")


def lenient_sql(raw: str) -> str | None:
    """A second, lenient reading of an answer outside the output contract, for untuned models
    that answer with a bare or fenced query, often with a sentence around it, instead of one
    ``SQL:`` line. Takes the first fenced block if there is one, else the text from the first
    line that starts with SELECT or WITH; keeps the first statement (up to ";"). Only a read is
    accepted; the result is put back in contract form and must still pass the gate and the
    executor. Reported beside the strict score, never instead of it. Known noise: a ";" inside
    a string literal cuts the query short (it then fails, never passes wrongly by itself)."""
    fenced = re.search(r"```[a-zA-Z]*\n?(.*?)```", raw, flags=re.DOTALL)
    text = fenced.group(1) if fenced else raw
    text = re.sub(r"^\s*SQL:\s*", "", text)
    start = re.search(r"^\s*(select|with)\b", text, flags=re.IGNORECASE | re.MULTILINE)
    if start is None:
        return None
    text = text[start.start() :].split(";")[0]
    if not fenced:  # a bare query ends at the first blank line or at prose after it
        text = re.split(PROSE, text)[0]
    text = " ".join(text.split())
    return f"SQL: {text}" if text else None
