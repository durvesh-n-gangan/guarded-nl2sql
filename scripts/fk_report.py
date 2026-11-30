"""Phase 5 slice 5.2: foreign-key inference measured by removing Spider's declared keys.

    uv run python scripts/fk_report.py        # -> results/context_5.2.md, runs/fk_5.2/*.jsonl

For every Spider database, the declared keys are stripped and inferred again
(src/nl2sql/data/fk_infer.py). Each declared key is counted once, as recovered or by the
reason it was not: its target is not a single-column primary key, the types differ, the name
rule misses it, under 95% of its values exist in the target, the column holds no values, or
the overlap query ran out of time or was not tried (nl2sql.evaluation.fk_measure).
Inferred keys that Spider does not declare are counted as
"not declared": Spider's declarations are incomplete, so some of them may be real.

The name rule was written against the 20 Spider dev databases, so they are reported apart; the
146 other databases (the training databases) were not inspected before this report and are the
fair measure. A second row drops the name rule (types and value overlap only), the evidence for
PLAN §4.1's caution that overlap alone misleads on integer keys.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from nl2sql.data.fk_infer import MAX_PAIRS, infer_sqlite, strip_keys
from nl2sql.data.schema_text import SchemaUnsafe, read_schema
from nl2sql.evaluation.fk_measure import REASONS, classify, summarise
from nl2sql.evaluation.manifest import git_state

REPO = Path(__file__).resolve().parents[1]
SPIDER = REPO / "data" / "raw" / "spider" / "spider_data"
RESULT = REPO / "results" / "context_5.2.md"
DETAILS = REPO / "runs" / "fk_5.2"
CODE = ("src/nl2sql/data/fk_infer.py", "src/nl2sql/data/schema_text.py",
        "src/nl2sql/evaluation/fk_measure.py", "scripts/fk_report.py")  # fmt: skip
TOTAL_SECONDS = 120.0  # per database and rule; out-of-time pairs are counted, not hidden


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(db: Path) -> dict[str, Any]:
    try:
        tables = read_schema(db)
    except (SchemaUnsafe, sqlite3.Error) as exc:
        return {"db": db.parent.name, "unreadable": f"{type(exc).__name__}: {exc}"}
    declared = sorted({(t.name.lower(), c.lower(), rt.lower(), rc.lower())
                       for t in tables for c, rt, rc in t.foreign_keys})  # fmt: skip
    stripped = strip_keys(tables)
    started = time.monotonic()
    named = infer_sqlite(db, stripped, total_seconds=TOTAL_SECONDS)
    loose = infer_sqlite(db, stripped, require_names=False, total_seconds=TOTAL_SECONDS)
    return {
        "db": db.parent.name,
        "declared": [list(k) for k in declared],
        "reasons": {"/".join(k): classify(tables, k, named) for k in declared},
        "inferred": [list(c.key()) for c in named.keys],
        "inferred_without_names": [list(c.key()) for c in loose.keys],
        "not_tried_without_names": len(loose.timed_out) + loose.not_tried,
        "seconds": round(time.monotonic() - started, 2),
    }


def main() -> int:
    commit, dirty = git_state(REPO)
    if dirty:
        raise SystemExit("commit the code first: the report records the commit it ran on")
    dev_dbs = {q["db_id"] for q in json.loads((SPIDER / "dev.json").read_text())}
    sets: dict[str, list[dict[str, Any]]] = {"train": [], "dev": []}
    hashes = {}
    for folder in sorted(p for p in (SPIDER / "database").iterdir() if p.is_dir()):
        db = folder / f"{folder.name}.sqlite"
        if db.exists():
            hashes[folder.name] = _sha256(db)
            sets["dev" if folder.name in dev_dbs else "train"].append(measure(db))
    DETAILS.mkdir(parents=True, exist_ok=True)
    for name, rows in sets.items():
        (DETAILS / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    inputs = {
        "code_commit": commit, "code_dirty": dirty,
        "code_files": {f: _sha256(REPO / f) for f in CODE},
        "spider_dev_json_sha256": _sha256(SPIDER / "dev.json"),
        "spider_db_sha256": hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
        "total_seconds_per_database": TOTAL_SECONDS, "max_pairs": MAX_PAIRS,
    }  # fmt: skip
    (DETAILS / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n")
    summary = {name: summarise(rows) for name, rows in sets.items()}
    label = {"train": "training databases (not inspected; the fair measure)",
             "dev": "dev databases (the name rule was written against these)"}  # fmt: skip
    out = ["# Phase 5 slice 5.2: foreign-key inference on Spider", "",
           "Each Spider database's declared foreign keys are removed and inferred again: a "
           "candidate needs compatible types, a name that points to the target table and 95%+ "
           "of its distinct values present in a single-column primary key. Inferred keys are "
           "candidates for the user to confirm, never used without that confirmation (PLAN "
           "§4.1). No model run: the prompt is unchanged when a database declares its keys, "
           "so the keep rule has nothing to judge here.", "",
           f"Code commit {commit[:7]}; details in runs/fk_5.2/ (gitignored).", "",
           "## Declared keys, each counted once", "",
           "| set | databases | without declared keys | declared keys | "
           + " | ".join(REASONS) + " |",
           "|---|---|---|---|" + "---|" * len(REASONS)]  # fmt: skip
    for name in ("train", "dev"):
        s = summary[name]
        out.append(f"| {label[name]} | {s['databases']} | {s['without_declared_keys']} | "
                   f"{s['declared']} | " + " | ".join(str(s["reasons"][k]) for k in REASONS)
                   + " |")  # fmt: skip
    out += ["", "## Inferred keys", "",
            "\"Not declared\" means Spider does not declare it; Spider's declarations are "
            "incomplete, so some of these may be real keys.", "",
            "| set | rule | inferred | declared (recovered) | not declared | recall | "
            "share declared |", "|---|---|---|---|---|---|---|"]  # fmt: skip
    for name in ("train", "dev"):
        s = summary[name]
        for rule, field in (("types + names + overlap", "named"),
                            ("types + overlap only", "loose")):  # fmt: skip
            inferred, hits = s[field]
            recall = f"{hits / s['declared']:.1%}" if s["declared"] else "-"
            share = f"{hits / inferred:.1%}" if inferred else "-"
            out.append(f"| {name} | {rule} | {inferred} | {hits} | {inferred - hits} | "
                       f"{recall} | {share} |")  # fmt: skip
    unread = {n: s["unreadable"] for n, s in summary.items() if s["unreadable"]}
    out += ["", "Pairs out of time or not tried (budget or pair cap) without the name rule: "
            f"train {summary['train']['loose_not_tried']}, dev {summary['dev']['loose_not_tried']}."
            + (f" Unreadable databases (left out): {unread}." if unread else "")]  # fmt: skip
    RESULT.write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
