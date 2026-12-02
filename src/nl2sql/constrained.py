"""Schema-constrained decoding (phase 9 slice 9.4; PLAN §6 stretch goal 3).

While the model writes its answer, each next token is allowed only if the text so far can still
become a valid answer line:
- before the action is known, the text must be a prefix of ``SQL:``, ``CLARIFY:`` or
  ``REFUSE:``, so asking back and refusing stay available (PLAN §6: one team found that forcing
  valid SQL raised wrong answers because the model could no longer decline);
- after ``CLARIFY:`` or ``REFUSE:`` anything goes, and so does a CREATE or ALTER statement,
  which introduces new names (slice 9.4 v1 constrained these too and lost 5 development
  writes: new index and column names were forced into quotes or mangled);
- after ``SQL:`` every word outside quotes must be a SQL keyword or function, a table or column
  name of the prompt's schema, or an alias the query itself introduces (after AS, or right after
  a table name that follows FROM, JOIN or a comma); a word followed by a dot is a qualifier (an
  alias may be used in SELECT before FROM defines it); numbers and quoted text are free; the word
  being written must be a prefix of something allowed or a short alias-like word (t1, c).

This is a lexical constraint, not a full SQL grammar: it keeps the model to real names, and the
gate and executor still judge the statement. ``make_processor`` turns it into an mlx-lm logits
processor that looks at the most likely tokens at each step and keeps only those that leave an
allowed prefix; if none of them does, the step is left unconstrained (fail-open), so the
constraint can never trap the model in a dead end.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

ACTIONS = ("SQL:", "CLARIFY:", "REFUSE:")
_KEYWORD_TEXT = """
select from where and or not in is null like glob between exists as on join left right full
inner outer cross natural using group by having order asc desc limit offset distinct all union
intersect except case when then else end cast with recursive insert into values update set
delete create table index unique view alter add column rename to drop if primary key foreign
references default check constraint autoincrement integer int text real numeric blob varchar
char boolean date datetime float double decimal true false collate nocase escape replace ignore
conflict abort fail rollback over partition rows range preceding following unbounded current
row filter nulls first last current_date current_time current_timestamp rowid temp temporary
cascade restrict action no deferrable returning
count sum avg min max total abs round length lower upper substr substring trim ltrim rtrim instr
coalesce ifnull nullif iif time julianday strftime unixepoch typeof group_concat printf format
random hex quote unicode row_number rank dense_rank ntile lag lead first_value last_value
nth_value percent_rank cume_dist sign concat concat_ws
"""
KEYWORDS = frozenset(_KEYWORD_TEXT.split())
_ALIAS_AFTER = frozenset({"from", "join", ","})
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"[0-9][A-Za-z0-9_.]*")
_SHORT_ALIAS = re.compile(r"[a-z]{1,2}[0-9]*")  # t1, T2, c, ab: written before FROM defines it


class SqlConstraint:
    """Which partial answers are allowed for one schema (names compared case-insensitively)."""

    def __init__(self, names: Iterable[str]) -> None:
        self.names = frozenset(n.lower() for n in names)
        self.allowed = KEYWORDS | self.names

    def ok(self, text: str) -> bool:
        t = text.lstrip()
        if t.startswith(("CLARIFY:", "REFUSE:")):
            return True
        if not t.startswith("SQL:"):
            return any(a.startswith(t) for a in ACTIONS)
        body = t[4:]
        if re.match(r"\s*(create|alter)\s", body, re.IGNORECASE):
            return True  # schema statements name new things; the gate and dry run judge them
        return self._sql_ok(body)

    def _sql_ok(self, body: str) -> bool:
        aliases: set[str] = set()
        history: list[str] = []  # words (lower case) and commas, for the alias rule
        i, n = 0, len(body)
        while i < n:
            c = body[i]
            if c in "'\"`":
                i = self._skip_quoted(body, i)
                continue
            if c == ",":
                history.append(",")
                i += 1
                continue
            number = _NUMBER.match(body, i)
            if number:
                i = number.end()
                continue
            word = _WORD.match(body, i)
            if not word:
                i += 1
                continue
            w = word.group().lower()
            complete = word.end() < n
            alias_spot = bool(history) and (
                history[-1] == "as"
                or (
                    history[-1] in self.names and len(history) > 1 and history[-2] in _ALIAS_AFTER
                )  # fmt: skip
            )
            known = w in self.allowed or w in aliases
            qualifier = word.end() < n and body[word.end()] == "."  # an alias used before FROM
            if complete and qualifier:
                pass
            elif complete:
                if not known and not alias_spot:
                    return False
                if not known:
                    aliases.add(w)
            elif not (alias_spot or _SHORT_ALIAS.fullmatch(w)
                      or any(a.startswith(w) for a in self.allowed | aliases)):  # fmt: skip
                return False
            history.append(w)
            i = word.end()
        return True

    @staticmethod
    def _skip_quoted(body: str, i: int) -> int:
        """Index after the quoted text starting at ``i`` (a doubled quote is part of it); the
        end of the text if the quote is still open."""
        q, j = body[i], i + 1
        while j < len(body):
            if body[j] == q:
                if j + 1 < len(body) and body[j + 1] == q:
                    j += 2
                    continue
                return j + 1
            j += 1
        return j


def for_database(db: Path) -> SqlConstraint:
    """The constraint for a SQLite database: its table and column names."""
    from nl2sql.data.schema_text import read_schema

    tables = read_schema(db)
    return SqlConstraint([t.name for t in tables] + [c.name for t in tables for c in t.columns])


def make_processor(
    tokenizer: Any, prompt_len: int, constraint: SqlConstraint, top_k: int = 24
) -> Callable[[Any, Any], Any]:  # pragma: no cover - needs mlx; exercised by the 9.4 runs
    """An mlx-lm logits processor: of the ``top_k`` most likely next tokens keep those whose
    text leaves an allowed prefix (end of turn is always kept); all others are masked. If none
    of the top tokens is allowed, the logits are returned unchanged (fail-open)."""
    import mlx.core as mx

    eos = set(getattr(tokenizer, "eos_token_ids", None) or [tokenizer.eos_token_id])

    def process(tokens: Any, logits: Any) -> Any:
        generated: Sequence[int] = tokens[prompt_len:].tolist() if len(tokens) > prompt_len else []
        top: list[int] = mx.argsort(-logits[0])[:top_k].tolist()  # type: ignore[assignment]
        keep = [t for t in top
                if t in eos or constraint.ok(tokenizer.decode([*generated, t]))]  # fmt: skip
        if not keep:
            return logits
        mask = mx.full(logits.shape, -mx.inf, dtype=logits.dtype)
        idx = mx.array(keep)
        mask[0, idx] = logits[0, idx]
        return mask

    return process
