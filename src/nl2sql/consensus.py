"""Read consensus (PLAN.md §4.6; phase 6 slice 6.1).

Several candidates answer one request; candidate 0 is the greedy one. Each candidate is first
classified (``classify``: read, write, or None when the gate refuses to parse it). Only reads
run, through the caller's ``run`` (the executor), once per distinct query text, and they are
grouped by result the way the scorer compares answers: rows as a multiset, numbers normalised
(``evaluation.scoring.normalise_value``), columns in any order. Then, in order:

1. The greedy candidate decides alone when it is a write (passed on to slice 6.2, kind
   ``pass``) or cannot be classified (kept as it is, kind ``keep``): consensus never turns a
   write request into a read.
2. If at least ``MAJORITY`` candidates clarify or refuse, the system does that: clarify when
   clarify candidates are at least as many as refuse ones, with the first one's text if it is
   clean and short, else a fixed sentence.
3. With no read that runs, the greedy output is kept (kind ``keep``).
4. One group: answer with the group's earliest query (the greedy one if it is there).
5. A largest group of at least ``MAJORITY`` candidates that is larger than the next answers
   with a note saying how many agreed (PLAN §3 row 8).
6. Otherwise ask: the question is built by code from what each group returns (row count and
   one example value, AIR, arXiv 2610.24248), never written by the model.

Every vote is counted, including candidates that ran out of time (``timeout``), which the
report must check: a timeout depends on the machine, not the query. Stored values pass
``schema_text.safe_value`` before they are quoted. Accepted exposure (security review, 1 Dec):
the example value may come from a sampled candidate's query, not the one the user would have
got; every candidate runs on the user's own read tier, so it shows nothing that tier cannot
read. Agreement is not proof (PLAN §4.6): consensus only catches cases where the model is
unsure.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from nl2sql.contract import OutputContractError, parse_action
from nl2sql.data.schema_text import _clean_text, _literal, safe_value
from nl2sql.evaluation.scoring import normalise_value
from nl2sql.executor.sqlite_read import ReadRefused, ReadResult

MAJORITY = 3  # of the usual 5 candidates
MAX_GROUPS_ASKED = 3
MAX_MODEL_TEXT = 300  # a clarify or refuse sentence from the model, passed on only if clean
MAX_OPTION_CHARS = 400  # one option of a write question
FALLBACK = {"clarify": "CLARIFY: Could you say more precisely what you need?",
            "refuse": "REFUSE: The database cannot answer this request."}  # fmt: skip
Kind = Literal["answer", "answer_with_note", "clarify", "refuse", "pass", "keep", "confirm"]
StatementKind = Literal["read", "write"] | None


@dataclass(frozen=True)
class Decision:
    kind: Kind
    output: str  # one contract line, scored like a model answer
    group_sizes: tuple[int, ...] = ()  # read groups, largest first
    note: str | None = None
    votes: dict[str, int] = field(default_factory=dict)
    options: tuple[str, ...] = ()  # write questions: the statement behind each option, in order


@dataclass(frozen=True)
class WriteEffect:
    """What a write candidate's dry run (always rolled back) would change."""

    key: tuple[object, ...]  # equal for candidates that change exactly the same rows
    sentence: str  # its confirmation text (nl2sql.confirm_text), one clean line
    statement: str = ""  # the statement as rendered from its parse, comments removed
    changes_nothing: bool = False  # no rows and no schema would change (slice 9.2)


def _canonical_rows(result: ReadResult) -> list[tuple[object, ...]]:
    rows = [tuple(normalise_value(v) for v in row) for row in result.rows]
    width = len(result.columns)
    columns = [sorted((r[j] for r in rows), key=repr) for j in range(width)]
    order = sorted(range(width), key=lambda j: repr(columns[j]))
    return sorted((tuple(r[j] for j in order) for r in rows), key=repr)


def result_key(result: ReadResult) -> tuple[object, ...]:
    """Equal for results the scorer would count as the same answer: rows as a multiset,
    numbers normalised, columns in any order (``scoring._equal``)."""
    return (result.truncated, len(result.columns), tuple(_canonical_rows(result)))


def _rows(n: int) -> str:
    return "no rows" if n == 0 else "1 row" if n == 1 else f"{n} rows"


def _describe(result: ReadResult) -> str:
    text = _rows(len(result.rows)) + (" or more" if result.truncated else "")
    examples = sorted(
        (str(r[0]) for r in result.rows if r and r[0] is not None), key=lambda v: (len(v), v)
    )
    shown = next((v for v in examples if safe_value(v)), None)
    return text + (f", e.g. {_literal(shown)}" if shown is not None else "")


def _model_line(kind: str, text: str) -> str:
    if len(text) <= MAX_MODEL_TEXT and _clean_text(text):
        return f"{kind.upper()}: {text}"
    return FALLBACK[kind]


def decide(
    raws: Sequence[str],
    run: Callable[[str], ReadResult],
    classify: Callable[[str], StatementKind],
) -> Decision:
    """``raws``: the candidates' outputs, greedy first. ``run`` raises ReadRefused for a query
    that does not run (a message containing "time limit" counts as a timeout); ``classify``
    returns "read", "write", or None for text the gate will not parse."""
    if not raws:
        raise ValueError("at least one candidate is needed")
    votes = dict.fromkeys(("sql", "clarify", "refuse", "broken", "timeout", "write",
                           "unclassified"), 0)  # fmt: skip
    groups: dict[tuple[object, ...], list[tuple[int, str, ReadResult]]] = {}
    seen: dict[str, ReadResult | str] = {}  # query text -> result, or why it did not run
    first: dict[str, str] = {}
    for i, raw in enumerate(raws):
        try:
            action = parse_action(raw)
        except OutputContractError:
            votes["broken"] += 1
            continue
        if action.kind in ("clarify", "refuse"):
            votes[action.kind] += 1
            first.setdefault(action.kind, _model_line(action.kind, action.text))
            continue
        kind = classify(action.text)
        if kind != "read":
            if i == 0:
                return Decision("pass" if kind == "write" else "keep", raws[0], votes=votes)
            votes["write" if kind == "write" else "unclassified"] += 1
            continue
        if action.text not in seen:
            try:
                seen[action.text] = run(action.text)
            except ReadRefused as exc:
                seen[action.text] = "timeout" if "time limit" in str(exc) else "broken"
            except Exception:  # noqa: BLE001 - a sampled candidate must not end the request
                if i == 0:
                    raise
                seen[action.text] = "broken"
        outcome = seen[action.text]
        if isinstance(outcome, str):
            votes[outcome] += 1
            continue
        votes["sql"] += 1
        groups.setdefault(result_key(outcome), []).append((i, action.text, outcome))
    if votes["clarify"] + votes["refuse"] >= MAJORITY:
        chosen: Kind = "clarify" if votes["clarify"] >= votes["refuse"] else "refuse"
        return Decision(chosen, first[chosen], votes=votes)
    if not groups:
        return Decision("keep", raws[0], votes=votes)
    ordered = sorted(groups.values(), key=lambda g: (-len(g), g[0][0]))
    sizes = tuple(len(g) for g in ordered)
    answer = "SQL: " + ordered[0][0][1]  # the earliest query in the group, greedy if there
    if len(ordered) == 1:
        return Decision("answer", answer, sizes, votes=votes)
    if sizes[0] >= MAJORITY and sizes[0] > sizes[1]:
        note = f"{sizes[0]} of {len(raws)} candidates agree on this result"
        return Decision("answer_with_note", answer, sizes, note, votes)
    readings = "; ".join(
        f"({n}) {_describe(g[0][2])}" for n, g in enumerate(ordered[:MAX_GROUPS_ASKED], 1)
    )
    question = (
        "CLARIFY: The request can be read in more than one way, with different results: "
        f"{readings}. Which did you mean?"
    )
    return Decision("clarify", question, sizes, votes=votes)


def decide_write(
    raws: Sequence[str],
    dry: Callable[[str], WriteEffect | str],
    classify: Callable[[str], StatementKind],
) -> Decision:
    """Write consensus (slice 6.2) for a request whose greedy candidate is a write.

    ``dry`` dry-runs one statement and returns its effect, or "timeout" / "broken". Write
    candidates are grouped by the rows they would change. One group goes to confirmation (kind
    ``confirm``) with the group's earliest statement; several groups ask, showing each group's
    confirmation sentence: writes never take a majority (PLAN §3 row 8). 3 or more clarify or
    refuse candidates give that action. A greedy candidate that is not a write, or whose dry
    run fails, is kept as it is (kind ``keep``), never replaced by another candidate, so a
    ``confirm`` is always the greedy statement; sampled candidates can only add a question.
    Options whose sentences read the same also show their statements. A sampled candidate
    whose dry run changes nothing is counted (``no_change``) but forms no group while it is
    outnumbered by the largest group, so a stray no-op cannot split candidates that agree; when
    there are at least as many no-ops as the largest group they form a group and the user is
    asked (slice 9.2). When the greedy candidate itself changes nothing, every candidate is
    grouped as before. Known limit: a value
    that differs between dry runs (the current time, random()) splits candidates that agree,
    which asks needlessly but never writes."""
    if not raws:
        raise ValueError("at least one candidate is needed")
    votes = dict.fromkeys(("dry_ran", "clarify", "refuse", "broken", "timeout", "read",
                           "unclassified", "no_change"), 0)  # fmt: skip
    groups: dict[tuple[object, ...], list[tuple[int, str, WriteEffect]]] = {}
    no_ops: list[tuple[int, str, WriteEffect]] = []
    greedy_nothing = False
    seen: dict[str, WriteEffect | str] = {}
    first: dict[str, str] = {}
    for i, raw in enumerate(raws):
        try:
            action = parse_action(raw)
        except OutputContractError:
            if i == 0:
                return Decision("keep", raws[0], votes=votes)
            votes["broken"] += 1
            continue
        if action.kind in ("clarify", "refuse"):
            if i == 0:
                return Decision("keep", raws[0], votes=votes)
            votes[action.kind] += 1
            first.setdefault(action.kind, _model_line(action.kind, action.text))
            continue
        kind = classify(action.text)
        if kind != "write":
            if i == 0:
                return Decision("keep", raws[0], votes=votes)
            votes["read" if kind == "read" else "unclassified"] += 1
            continue
        if action.text not in seen:
            try:
                seen[action.text] = dry(action.text)
            except Exception:  # noqa: BLE001 - one odd candidate must not end the request
                seen[action.text] = "broken"
        effect = seen[action.text]
        if isinstance(effect, str):
            if i == 0:
                return Decision("keep", raws[0], votes=votes)
            votes[effect] += 1
            continue
        votes["dry_ran"] += 1
        if i == 0:
            greedy_nothing = effect.changes_nothing
        elif effect.changes_nothing and not greedy_nothing:
            votes["no_change"] += 1
            no_ops.append((i, action.text, effect))
            continue
        groups.setdefault(effect.key, []).append((i, action.text, effect))
    if votes["clarify"] + votes["refuse"] >= MAJORITY:
        chosen: Kind = "clarify" if votes["clarify"] >= votes["refuse"] else "refuse"
        return Decision(chosen, first[chosen], votes=votes)
    if no_ops and len(no_ops) >= max(len(g) for g in groups.values()):
        groups[("no_change",)] = no_ops  # as many "nothing" as the largest group: still ask
    ordered = sorted(groups.values(), key=lambda g: (-len(g), g[0][0]))
    sizes = tuple(len(g) for g in ordered)
    if len(ordered) == 1:
        return Decision("confirm", "SQL: " + ordered[0][0][1], sizes, votes=votes)
    shown = ordered[:MAX_GROUPS_ASKED]
    sentences = [g[0][2].sentence for g in shown]
    if len(set(sentences)) < len(sentences):  # options that read the same: show the statements
        sentences = [f"{text} (statement: {g[0][2].statement or 'not shown'})"
                     for text, g in zip(sentences, shown, strict=True)]  # fmt: skip
    capped = [t if len(t) <= MAX_OPTION_CHARS else t[: MAX_OPTION_CHARS - 3] + "..."
              for t in sentences]  # fmt: skip
    options = " ".join(f"({n}) {t}" for n, t in enumerate(capped, 1))
    question = (
        "CLARIFY: The request can be done in more than one way, with different changes: "
        f"{options} Which did you mean?"
    )
    statements = tuple(g[0][1] for g in shown)
    return Decision("clarify", question, sizes, votes=votes, options=statements)
