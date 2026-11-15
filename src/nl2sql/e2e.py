"""One question, end to end: schema -> model -> contract -> read-only executor.

The phase 0 exit check (PLAN.md §8). The schema is given as the database's own CREATE TABLE
statements; the compact format comes in phase 5. Generated SQL runs only through
``nl2sql.executor.sqlite_read``, so a write the model emits is refused by the engine.

Run: ``uv run python -m nl2sql.e2e "How many customers are there?"``
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from nl2sql import sample_dbs
from nl2sql.contract import Action, OutputContractError, parse_action
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult, run_read
from nl2sql.llm import OllamaClient

SYSTEM_PROMPT = """You translate questions about a SQLite database into SQL.
Reply with exactly one line, in one of these forms and nothing else:
SQL: <one SQLite SELECT statement on a single line>
CLARIFY: <one question to the user, if the request is ambiguous>
REFUSE: <short reason, if the database cannot answer the request>"""


class ChatModel(Protocol):
    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str: ...


@dataclass(frozen=True)
class Answer:
    raw: str
    action: Action | None
    result: ReadResult | None
    refused: str | None = None
    contract_error: str | None = None


def schema_text(db_path: Path) -> str:
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute(
            "select sql from sqlite_master where type = 'table' "
            "and name not like 'sqlite_%' order by rowid"
        ).fetchall()
    finally:
        con.close()
    return ";\n\n".join(str(r[0]) for r in rows) + ";"


def build_messages(schema: str, question: str) -> tuple[str, str]:
    user = f"Database schema:\n{schema}\n\nQuestion: {question}"
    return SYSTEM_PROMPT, user


def ask(
    db_path: Path,
    question: str,
    model: ChatModel,
    *,
    temperature: float = 0.0,
    seed: int = 0,
) -> Answer:
    """Ask one question. LLMError from the model propagates: callers decide how a dead server
    counts (an evaluation run marks itself invalid, PLAN.md §7)."""
    system, user = build_messages(schema_text(db_path), question)
    raw = model.chat(system, user, temperature=temperature, seed=seed)
    try:
        action = parse_action(raw)
    except OutputContractError as exc:
        return Answer(raw=raw, action=None, result=None, contract_error=str(exc))
    if action.kind != "sql":
        return Answer(raw=raw, action=action, result=None)
    try:
        result = run_read(db_path, action.text)
    except ReadRefused as exc:
        return Answer(raw=raw, action=action, result=None, refused=str(exc))
    return Answer(raw=raw, action=action, result=result)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI over ask()
    parser = argparse.ArgumentParser(description="Ask one question end to end.")
    parser.add_argument("question")
    parser.add_argument("--db", default="shop", choices=sorted(sample_dbs.DATABASES))
    parser.add_argument("--model", default="qwen2.5-coder:7b")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        db = sample_dbs.build_sqlite(args.db, Path(tmp) / f"{args.db}.db")
        with OllamaClient(model=args.model) as client:
            answer = ask(db, args.question, client)
    print(f"model output: {answer.raw!r}")
    if answer.contract_error:
        print(f"output contract broken: {answer.contract_error}")
        return 2
    if answer.action is not None:
        print(f"action: {answer.action.kind}: {answer.action.text}")
    if answer.refused:
        print(f"executor refused: {answer.refused}")
        return 3
    if answer.result is not None:
        print(f"columns: {answer.result.columns}")
        for row in answer.result.rows:
            print(f"  {row}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
