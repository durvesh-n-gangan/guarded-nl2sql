"""Final assembly of the training data (PLAN.md §5, §8 phase 3; slice 3.6).

- ``base_db``: the database an example really comes from. Variant copies (a table removed, a
  twin row added) count as their source, so a question and its variant never straddle the
  split; Gretel's one-table contexts are grouped by their domain, so near-identical
  templated rows of one domain stay on one side.
- ``split_by_database``: training and validation share no source database (PLAN.md §8:
  "train/test split with no database shared"). The validation part is for scoring
  checkpoints during training (§6), not for final numbers.
- ``leak_check``: drops anything touching the final test material: Spider dev databases and
  questions (Spider dev is the secondary test set, §7), the own test databases, databases
  shaped like them (three or more of their table names), and questions near an own test
  question.
- ``mix``: caps Gretel (templated phrasing that names tables) and keeps half of the kept
  Gretel rows from questions that do not name the table.
- ``review_sheet``: the random sample the user reads by hand before training (§5).
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, process

from nl2sql.data.records import Dropped, Example

NEAR_OWN_QUESTION = 90.0
SHARED_TABLES = 3


def base_db(example: Example) -> str:
    if example.source == "gretel":
        return f"gretel-domain:{example.meta.get('domain') or example.db_id}"
    db = example.db_id
    if "-without-" in db:
        return db.split("-without-")[0]
    return db.removesuffix("-twin")


def _rank(name: str, seed: int) -> str:
    return hashlib.sha256(f"{seed}:{name}".encode()).hexdigest()


def split_by_database(
    examples: Sequence[Example], *, val_share: float, seed: int
) -> tuple[list[Example], list[Example]]:
    groups: dict[str, list[Example]] = defaultdict(list)
    for e in examples:
        groups[base_db(e)].append(e)
    wanted = val_share * len(examples)
    val_dbs: set[str] = set()
    size = 0
    for name in sorted(groups, key=lambda n: _rank(n, seed)):
        if size >= wanted:
            break
        val_dbs.add(name)
        size += len(groups[name])
    train = [e for e in examples if base_db(e) not in val_dbs]
    val = [e for e in examples if base_db(e) in val_dbs]
    return train, val


def _wording(text: str) -> str:
    return " ".join("".join(ch for ch in text.lower() if ch.isalnum() or ch.isspace()).split())


def leak_check(
    examples: Iterable[Example],
    *,
    dev_dbs: set[str],
    dev_questions: set[str],
    own_questions: Sequence[str],
    own_dbs: set[str],
    own_tables: set[str],
    table_sets: dict[str, set[str]],
) -> tuple[list[Example], list[Dropped], dict[str, Any]]:
    """``table_sets`` maps each example's db_id to its lower-case table names."""
    own = [_wording(q) for q in own_questions]
    dev = {_wording(q) for q in dev_questions}
    kept: list[Example] = []
    dropped: list[Dropped] = []
    checked = 0
    for e in examples:
        checked += 1
        base = base_db(e)
        wording = _wording(e.question)
        reason = None
        if base in dev_dbs:
            reason = "leak: Spider dev database"
        elif base in own_dbs:
            reason = "leak: own test database"
        elif len(table_sets.get(e.db_id, set()) & own_tables) >= SHARED_TABLES:
            reason = "leak: tables match an own test database"
        elif wording in dev:
            reason = "leak: same question as Spider dev"
        elif own:
            best = process.extractOne(wording, own, scorer=fuzz.ratio)
            if best is not None and best[1] >= NEAR_OWN_QUESTION:
                reason = f"leak: near an own test question ({best[1]:.0f}): {best[0][:60]}"
        if reason:
            dropped.append(Dropped(e.id, e.db_id, e.question, e.target, reason))
        else:
            kept.append(e)
    report = {
        "checked": checked,
        "dropped": dict(Counter(d.reason.split(" (")[0] for d in dropped)),
        "rules": {"near_own_question": NEAR_OWN_QUESTION, "shared_tables": SHARED_TABLES},
    }  # fmt: skip
    return kept, dropped, report


def apply_corrections(
    examples: Sequence[Example], corrections: Sequence[dict[str, str]]
) -> tuple[list[Example], list[Dropped], dict[str, Any]]:
    """Fixes found by the agent review (17 Nov), by example id: ``drop`` or ``replace`` the
    target. Applied before dedupe, so every later check (leaks, exit check) still runs."""
    by_id = {c["id"]: c for c in corrections}
    seen: set[str] = set()
    kept: list[Example] = []
    dropped: list[Dropped] = []
    replaced = 0
    for e in examples:
        fix = by_id.get(e.id)
        if fix is None:
            kept.append(e)
            continue
        seen.add(e.id)
        if fix["action"] == "drop":
            dropped.append(Dropped(e.id, e.db_id, e.question, e.target,
                                   f"agent review: {fix['reason']}"))  # fmt: skip
            continue
        if fix["action"] != "replace":
            raise ValueError(f"unknown correction action {fix['action']!r}")
        replaced += 1
        kept.append(replace(e, target=fix["target"], meta={**e.meta, "corrected": fix["reason"]}))
    report = {"dropped": len(dropped), "replaced": replaced,
              "not_found": sorted(set(by_id) - seen)}  # fmt: skip
    return kept, dropped, report


def mix(
    examples: Sequence[Example], *, max_gretel: int, seed: int
) -> tuple[list[Example], dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not security
    gretel = [e for e in examples if e.source == "gretel"]
    schema = [e for e in gretel if e.write_kind == "schema"]
    plain = [e for e in gretel if e.write_kind != "schema" and not e.meta.get("names_table")]
    named = [e for e in gretel if e.write_kind != "schema" and e.meta.get("names_table")]
    rng.shuffle(plain)
    rng.shuffle(named)
    room = max(0, max_gretel - len(schema))
    take_plain = min(len(plain), room // 2 + room % 2)
    take_named = min(len(named), room - take_plain)
    take_plain = min(len(plain), room - take_named)
    keep_ids = {e.id for e in schema + plain[:take_plain] + named[:take_named]}
    out = [e for e in examples if e.source != "gretel" or e.id in keep_ids]
    return out, {"gretel_kept": len(keep_ids), "gretel_capped": len(gretel) - len(keep_ids)}


def review_sheet(examples: Sequence[Example], path: Path, *, size: int, seed: int) -> list[Example]:
    """About 60% writes, 20% reads, 20% clarify/refuse, drawn at random."""
    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not security
    pools = {
        "write": [e for e in examples if e.category == "write"],
        "read": [e for e in examples if e.category == "read"],
        "other": [e for e in examples if e.category in ("clarify", "refuse")],
    }
    quota = {"write": round(size * 0.6), "read": round(size * 0.2)}
    quota["other"] = size - quota["write"] - quota["read"]
    chosen: list[Example] = []
    for name, pool in pools.items():
        chosen += rng.sample(pool, min(len(pool), quota[name]))
    rest = [e for e in examples if e not in chosen]
    chosen += rng.sample(rest, min(len(rest), size - len(chosen)))
    lines = [
        "# Training data: hand check of random examples",
        "",
        "Read each example (PLAN.md §5: a random sample of kept examples is read by hand before",
        "training). Tick OK when the target is the right reply to the question on that database;",
        "otherwise leave it unticked and write what is wrong after `Note:`.",
        "",
    ]
    for n, e in enumerate(chosen, 1):
        lines += [
            f"### {n}. `{e.id}` ({e.source}, {e.category}"
            f"{'/' + e.write_kind if e.write_kind else ''})",
            f"- Database: `{e.db_id}` (`{e.db_path}`)",
            f"- Question: {e.question}",
            f"- Target: `{e.target_line()}`",
            "- [ ] OK   Note:",
            "",
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return chosen
