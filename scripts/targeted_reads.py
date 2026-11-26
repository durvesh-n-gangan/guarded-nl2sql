"""Targeted paired check for slice 4.8 (user, 27 Nov: "Train on the 89"): on the development
set's reads whose gold needs a LEFT JOIN count, an anti-join or a ratio (the patterns the own
reads add), how many does each of two runs get right, and which items change.

Reads the scored records (runs/own/<run>/step-<chosen>.jsonl, scored through the executor by
scripts/score_own.py); runs no SQL itself. The gold is classified with sqlglot. Development-set
numbers are optimistic (PLAN.md §5); the sealed set (4.11) decides.

Usage: uv run python scripts/targeted_reads.py mlx-3b-r2 mlx-3b-r3
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from math import comb
from pathlib import Path

import sqlglot
from sqlglot import exp

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from nl2sql.evaluation.items import load_items  # noqa: E402

ITEMS = REPO / "eval" / "items" / "own_v1.jsonl"  # the development set (PLAN.md §7)
OUT = REPO / "results" / "targeted_reads_4.8.md"
PATTERNS = ("left_join_count", "anti_join", "ratio")


def patterns(sql: str) -> set[str]:
    """Which of the three patterns a gold query needs."""
    try:
        root = sqlglot.parse_one(sql, read="sqlite")
    except sqlglot.errors.SqlglotError:
        return set()
    found: set[str] = set()
    left = any(str(j.args.get("side") or "").upper() == "LEFT" for j in root.find_all(exp.Join))
    if left and root.find(exp.Count):
        found.add("left_join_count")
    for node in root.find_all(exp.Not):
        if isinstance(node.this, exp.Exists) or (
            isinstance(node.this, exp.In) and node.this.args.get("query") is not None
        ):
            found.add("anti_join")
    if left and any(isinstance(n.this, exp.Null) for n in root.find_all(exp.Is)):
        found.add("anti_join")  # LEFT JOIN ... WHERE x IS NULL
    if root.find(exp.Div):
        found.add("ratio")
    return found


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def records(run: str) -> tuple[Path, dict[str, dict[str, object]]]:
    choice = json.loads((REPO / "runs" / "heldout" / run / "choice.json").read_text())
    path = REPO / "runs" / "own" / run / f"step-{int(choice['chosen_step'])}.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return path, {str(r["id"]): r for r in rows}


def sign_test(gained: int, lost: int) -> float:
    """Two-sided exact sign test on the changed items."""
    n = gained + lost
    if n == 0:
        return 1.0
    k = min(gained, lost)
    return float(min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    items = [i for i in load_items(ITEMS) if i.category == "read"]
    tagged = {i.id: set().union(*(patterns(g) for g in i.gold_sql)) for i in items}
    before_path, before = records(args.before)
    after_path, after = records(args.after)
    lines = [
        f"# Targeted reads: {args.before} vs {args.after} (slice 4.8)",
        "",
        "Development-set reads whose gold needs a LEFT JOIN count, an anti-join or a ratio.",
        "Inputs (sha256): "
        f"{ITEMS.relative_to(REPO)} {sha(ITEMS)[:16]}; "
        f"{before_path.relative_to(REPO)} {sha(before_path)[:16]}; "
        f"{after_path.relative_to(REPO)} {sha(after_path)[:16]}.",
        "Development-set numbers are optimistic (PLAN.md §5); the sealed set decides.",
        "",
        f"| pattern | engine | items | {args.before} | {args.after} | gained | lost "
        "| sign test p |",
        "|---|---|---|---|---|---|---|---|",
    ]
    changes: list[str] = []
    for pattern in (*PATTERNS, "any of the three"):
        ids = sorted(i for i, p in tagged.items() if (p if pattern.startswith("any") else
                                                       p & {pattern}))  # fmt: skip
        for engine in ("mysql", "sqlite"):
            ok_b = {i for i in ids if before[i][engine]["outcome"] == "correct"}  # type: ignore[index]
            ok_a = {i for i in ids if after[i][engine]["outcome"] == "correct"}  # type: ignore[index]
            gained, lost = sorted(ok_a - ok_b), sorted(ok_b - ok_a)
            p = sign_test(len(gained), len(lost))
            lines.append(f"| {pattern} | {engine} | {len(ids)} | {len(ok_b)} | {len(ok_a)} | "
                         f"{len(gained)} | {len(lost)} | {p:.3f} |")  # fmt: skip
            if pattern.startswith("any") and engine == "mysql":
                changes += [f"- gained: {i} ({', '.join(sorted(tagged[i]))})" for i in gained]
                changes += [f"- lost: {i} ({', '.join(sorted(tagged[i]))})" for i in lost]
    lines += ["", "Changed items (MySQL, any of the three):", *(changes or ["- none"]), ""]
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
