"""Command line for agent reviewers of training examples (see nl2sql.data.review).

    uv run python scripts/review_example.py show <id> [--blind]
    uv run python scripts/review_example.py probe <id> "SELECT ..."
    uv run python scripts/review_example.py compare <id> "SQL: ..." | "CLARIFY: ..." | "REFUSE: ..."

Every statement runs through the executor; nothing here opens a database for writing.
"""

from __future__ import annotations

import sys
from pathlib import Path

from nl2sql.data.records import Example, load_jsonl
from nl2sql.data.review import compare, probe, show

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
FINAL = (DATA / "final" / "train.jsonl", DATA / "final" / "val.jsonl")


def find(example_id: str) -> Example:
    for path in FINAL:
        for e in load_jsonl(path):
            if e.id == example_id:
                return e
    raise SystemExit(f"no example with id {example_id!r} in data/final")


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("show", "probe", "compare"):
        print(__doc__)
        return 2
    command, example = argv[0], find(argv[1])
    if command == "show":
        print(show(example, DATA, blind="--blind" in argv[2:]))
    elif len(argv) != 3:
        print(__doc__)
        return 2
    elif command == "probe":
        print(probe(DATA / example.db_path, argv[2]))
    else:
        print(compare(example, DATA, argv[2]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
