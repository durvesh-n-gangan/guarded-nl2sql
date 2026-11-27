"""Build the phase 3 training data, one stage at a time (PLAN.md §5; BUILD_STATE.md phase 3).

Stages write to data/work/ (gitignored); each records its inputs (nl2sql.data.stage).
Usage: uv run python scripts/build_dataset.py <stage> [<stage> ...]
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace as dc_replace
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")

REPO = Path(__file__).resolve().parents[1]
DATA = REPO / "data"
RAW = DATA / "raw"
WORK = DATA / "work"
SPIDER = RAW / "spider" / "spider_data"


def stage_spider() -> dict[str, object]:
    from nl2sql.data.spider import convert_spider
    from nl2sql.data.stage import write_stage

    kept, dropped = convert_spider(SPIDER, DATA)
    inputs = [RAW / "spider" / "spider_data.zip", SPIDER / "train_spider.json",
              SPIDER / "train_others.json"]  # fmt: skip
    from nl2sql.executor.sqlite_read import run_read

    limits = {"max_rows": run_read.__kwdefaults__["max_rows"],  # type: ignore[index]
              "timeout_s": run_read.__kwdefaults__["timeout_s"]}  # type: ignore[index]  # fmt: skip
    return write_stage(WORK, "spider", kept, dropped, inputs, {"read_limits": limits}, DATA)


GRETEL = RAW / "gretel"
GRETEL_FILES = {"train": "synthetic_text_to_sql_train.snappy.parquet",
                "test": "synthetic_text_to_sql_test.snappy.parquet"}  # fmt: skip


def stage_gretel() -> dict[str, object]:
    import pyarrow.parquet as pq

    from nl2sql.data.gretel import WRITE_TASKS, convert_row
    from nl2sql.data.records import Dropped, Example
    from nl2sql.data.stage import write_stage

    kept: list[Example] = []
    dropped: list[Dropped] = []
    rows_total = reads_skipped = 0
    for split, name in GRETEL_FILES.items():
        for row in pq.read_table(GRETEL / name).to_pylist():
            rows_total += 1
            if row["sql_task_type"] not in WRITE_TASKS:
                reads_skipped += 1  # reads come from Spider (PLAN.md §5); not drops
                continue
            result = convert_row(row, split, DATA, DATA / "built")
            if isinstance(result, Example):
                kept.append(result)
            else:
                dropped.append(result)
    inputs = [GRETEL / n for n in GRETEL_FILES.values()]
    extra = {
        "rows_total": rows_total,
        "reads_skipped": reads_skipped,
        "names_table": sum(bool(e.meta["names_table"]) for e in kept),
        "no_where_update_or_delete": sum(
            e.write_kind in ("update", "delete") and not e.meta["has_where"] for e in kept
        ),
    }
    return write_stage(WORK, "gretel", kept, dropped, inputs, extra, DATA)


def stage_dedupe() -> dict[str, object]:
    """Spider reads first, then Gretel writes: the first of a duplicate group is kept."""
    from nl2sql.data.dedupe import dedupe
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage

    sources = [WORK / "spider.jsonl", WORK / "gretel.jsonl"]
    examples = [e for path in sources for e in load_jsonl(path)]
    kept, dropped, extra = dedupe(examples)
    return write_stage(WORK, "dedupe", kept, dropped, sources, extra, DATA)


TEACHER = "qwen2.5-coder:14b"  # PLAN.md §5 "Teacher"; approved pull (BUILD_STATE.md)
OWN_TARGET = 1000


def teacher_dbs() -> list[Path]:
    """Spider train databases with at least two tables, smallest first (fast scratch copies)."""
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.schema_text import read_schema

    paths = sorted({DATA / e.db_path for e in load_jsonl(WORK / "spider.jsonl")})
    usable = [p for p in paths if p.stat().st_size < 5_000_000 and len(read_schema(p)) >= 2]
    return sorted(usable, key=lambda p: (p.stat().st_size, p.name))


def stage_own_writes() -> dict[str, object]:
    from nl2sql.data.own_writes import generate
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.llm import OllamaClient

    out = WORK / "own_writes_raw.jsonl"
    with OllamaClient(model=TEACHER, timeout_s=300.0) as teacher:
        info = teacher.model_info()
        progress = generate(teacher, teacher_dbs(), DATA, out, target=OWN_TARGET, rounds=3)
    kept = load_jsonl(out)
    dropped = [
        json.loads(line)
        for line in out.with_name("own_writes_raw_dropped.jsonl").read_text().splitlines()
    ]
    extra = {"teacher": TEACHER, "teacher_digest": info.get("digest"), "progress": progress}
    return write_stage(WORK, "own_writes", kept, dropped, [WORK / "spider.jsonl"], extra, DATA)


# INSERT top-up (17 Nov, user: "Please start do it"): inserts were 327 of 2,330 writes.
INSERT_TARGET = 350
INSERT_MAX_SECONDS = 4.5 * 3600


def stage_own_inserts() -> dict[str, object]:
    from nl2sql.data.own_writes import INSERT_CATEGORIES, generate
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.llm import OllamaClient

    out = WORK / "own_inserts_raw.jsonl"
    with OllamaClient(model=TEACHER, timeout_s=300.0) as teacher:
        info = teacher.model_info()
        progress = generate(teacher, teacher_dbs(), DATA, out, target=INSERT_TARGET,
                            categories=INSERT_CATEGORIES, rounds=3,
                            max_seconds=INSERT_MAX_SECONDS)  # fmt: skip
    kept = load_jsonl(out)
    dropped = [
        json.loads(line)
        for line in out.with_name("own_inserts_raw_dropped.jsonl").read_text().splitlines()
    ]
    extra = {"teacher": TEACHER, "teacher_digest": info.get("digest"), "progress": progress}
    return write_stage(WORK, "own_inserts", kept, dropped, [WORK / "spider.jsonl"], extra, DATA)


# Round-2 step 2 (slice 4.8, PLAN.md §5 mix change): statement-first reads for the patterns
# round 1 lacked. Pilot first (about 50 per pattern); only training-side databases, so the
# validation split (and the held-out sample drawn from it) does not change.
OWN_READS_PER_PATTERN = 50
OWN_READS_MAX_SECONDS = 5 * 3600
OWN_READS_SMOKE_DBS = 3


def train_side_dbs() -> list[Path]:
    """teacher_dbs() limited to databases on the training side of the round-2 split."""
    from nl2sql.data.records import load_jsonl

    train = {e.db_id for e in load_jsonl(FINAL_V2 / "train.jsonl")}
    val = {e.db_id for e in load_jsonl(FINAL_V2 / "val.jsonl")}
    return [p for p in teacher_dbs() if p.stem in train and p.stem not in val]


def stage_own_reads(smoke: bool = False) -> dict[str, object]:
    from nl2sql.data.own_reads import generate
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.llm import OllamaClient

    name = "own_reads_smoke" if smoke else "own_reads"
    out = WORK / f"{name}_raw.jsonl"
    dbs = train_side_dbs()
    with OllamaClient(model=TEACHER, timeout_s=300.0) as teacher:
        info = teacher.model_info()
        progress = generate(teacher, dbs[:OWN_READS_SMOKE_DBS] if smoke else dbs, DATA, out,
                            target_per_pattern=OWN_READS_PER_PATTERN, rounds=1,
                            max_seconds=None if smoke else OWN_READS_MAX_SECONDS)  # fmt: skip
    kept = load_jsonl(out)
    dropped = [
        json.loads(line)
        for line in out.with_name(f"{name}_raw_dropped.jsonl").read_text().splitlines()
    ]
    extra = {"teacher": TEACHER, "teacher_digest": info.get("digest"), "progress": progress,
             "train_side_databases": len(dbs)}  # fmt: skip
    return write_stage(WORK, name, kept, dropped, [FINAL_V2 / "train.jsonl"], extra, DATA)


CLARIFY_READINGS_PER_KIND = 100  # slice 4.9: at most 300 groups (900 examples)
CLARIFY_READINGS_MAX_SECONDS = 6 * 3600
CLARIFY_READINGS_SMOKE_DBS = 3
CLARIFY_READINGS_PILOT_DBS = 20  # reviewed before the rest is run (mle-reviewer H1)
CLARIFY_READINGS_CODE = ("data/clarify_readings.py", "data/own_reads.py",
                         "data/own_reads_rewrite.py", "data/gretel.py", "data/clarify_refuse.py",
                         "evaluation/scoring.py", "gate.py", "data/sqlnorm.py",
                         "executor/sqlite_read.py")  # fmt: skip


def stage_clarify_readings(limit: int | None = None, smoke: bool = False) -> dict[str, object]:
    """Clarify v3 (slice 4.9; PLAN.md §5 mix change step 3): vague questions whose two readings
    both run and differ, with the two specific questions as contrast reads; training-side
    databases only, in a seeded shuffle (mle-reviewer H2: size order left large ones unvisited).
    The pilot (first 20 databases) and the full run share one file and config, so the full run
    resumes the pilot."""
    import random

    from nl2sql.data.clarify_readings import generate
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.evaluation.manifest import sha256_file
    from nl2sql.llm import OllamaClient

    name = "clarify_readings_smoke" if smoke else "clarify_readings"
    out = WORK / f"{name}_raw.jsonl"
    dbs = sorted(train_side_dbs(), key=lambda p: p.stem)
    random.Random(4_9).shuffle(dbs)  # noqa: S311 - reproducible order, not security
    code = {f: sha256_file(REPO / "src" / "nl2sql" / f) for f in CLARIFY_READINGS_CODE}
    run_dbs = dbs[:CLARIFY_READINGS_SMOKE_DBS] if smoke else dbs[:limit] if limit else dbs
    with OllamaClient(model=TEACHER, timeout_s=300.0) as teacher:
        info = teacher.model_info()
        config = {"teacher": TEACHER, "teacher_digest": info.get("digest"),
                  "databases": [p.stem for p in dbs], "code": code}  # fmt: skip
        progress = generate(teacher, run_dbs, DATA, out,
                            target_per_kind=CLARIFY_READINGS_PER_KIND, config=config,
                            max_seconds=None if smoke
                            else CLARIFY_READINGS_MAX_SECONDS)  # fmt: skip
    kept = load_jsonl(out)
    dropped_path = out.with_name(f"{out.stem}_dropped.jsonl")
    dropped = (
        [json.loads(line) for line in dropped_path.read_text().splitlines() if line.strip()]
        if dropped_path.exists() else []
    )  # fmt: skip
    if progress["stopped_at_time_limit"]:
        print(f"{name}: stopped at the time limit; resume to finish", file=sys.stderr)
    extra = {"teacher": TEACHER, "teacher_digest": info.get("digest"), "progress": progress,
             "train_side_databases": len(dbs), "databases_run": len(run_dbs),
             "code": code}  # fmt: skip
    stage = f"{name}_pilot" if limit and not smoke else name
    return write_stage(WORK, stage, kept, dropped, [FINAL_V2 / "train.jsonl"], extra, DATA)


OWN_READS_DROPS = REPO / "review" / "own_reads_drops.jsonl"
# pilot 2's output (results/own_reads_pilot_4.8.md), which the full review judged
OWN_READS_SOURCE_SHA = "a01b6991a2faf8efa40fb92ab82b0edf85a33a3a135590e55ec6accf473181dd"


def stage_own_reads_filter() -> dict[str, object]:
    """Pilot 2's kept reads, three patterns, filtered again (user, 26 Nov: "Keep 3 patterns,
    fix"): the new rules, then the full review's drops (review/own_reads_drops.jsonl)."""
    from nl2sql.data.own_reads import KEPT_PATTERNS, refilter
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.evaluation.manifest import sha256_file

    source = WORK / "own_reads.jsonl"
    if not OWN_READS_DROPS.exists():  # the stage exists to apply it (security-reviewer)
        raise SystemExit(f"missing {OWN_READS_DROPS.relative_to(REPO)}")
    rows = [json.loads(line) for line in OWN_READS_DROPS.read_text().splitlines() if line.strip()]
    if any(not row.get("id") or not row.get("reason") for row in rows):
        raise SystemExit("every review drop needs an id and a reason")
    drops = {row["id"]: row["reason"] for row in rows}
    if len(drops) != len(rows):
        raise SystemExit("a review drop id appears twice")
    if sha256_file(source) != OWN_READS_SOURCE_SHA:  # the file the review judged
        raise SystemExit(f"{source.name} is not the reviewed pilot 2 output")
    examples = load_jsonl(source)
    unknown = set(drops) - {e.id for e in examples}
    if unknown:
        raise SystemExit(f"review drops for unknown ids: {sorted(unknown)[:5]}")
    kept, dropped = refilter(examples, DATA, drops)
    inputs = [source, OWN_READS_DROPS]
    by_pattern = dict(Counter(str(e.meta["pattern"]) for e in kept))
    extra = {"patterns": list(KEPT_PATTERNS), "by_pattern": by_pattern,
             "review_drops": len(drops),
             "review_drops_applied": sum(d.reason.startswith("review: ") for d in dropped)}  # fmt: skip
    return write_stage(WORK, "own_reads_filtered", kept, dropped, inputs, extra, DATA)


OWN_READS_REWRITE_DROPS = REPO / "review" / "own_reads_rewrite_drops.jsonl"
# the filtered output the seed-2 exit check judged (results/own_reads_pilot_4.8.md)
OWN_READS_FILTERED_SHA = "9ea67e3a0affbe05ea9e7f2cc313010354adc34234a30c5cfea913dc2acc5f12"


OWN_READS_EXIT_DROPS = REPO / "review" / "own_reads_exit_drops.jsonl"


def _review_drops_plain(path: Path) -> dict[str, str]:
    """{"id", "reason"} lines; the file must exist (it records a decision, even an empty one)."""
    if not path.exists():
        raise SystemExit(f"missing {path.relative_to(REPO)}")
    drops: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in ("id", "reason")):  # fmt: skip
            raise SystemExit(f"every drop in {path.name} needs a string id and reason")
        if row["id"] in drops:
            raise SystemExit(f"a drop id appears twice in {path.name}")
        drops[row["id"]] = row["reason"]
    return drops


def _rewrite_review(path: Path, raw_sha: str) -> dict[str, str]:
    """The meaning review's drops. The first line names the decisions file it judged by sha256
    (security-reviewer: drops keyed only by id would also pass for a regenerated, unreviewed
    file); every other line is {"id", "reason"}."""
    try:
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path.name} is not JSON lines: {exc}") from exc
    if not rows or not isinstance(rows[0], dict) or rows[0].get("raw_sha256") != raw_sha:
        raise SystemExit(f"{path.name} does not start with the sha256 of the decisions it judged")
    drops: dict[str, str] = {}
    for row in rows[1:]:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k].strip() for k in ("id", "reason")
        ):
            raise SystemExit(f"every drop in {path.name} needs a string id and reason")
        if row["id"] in drops:
            raise SystemExit(f"a drop id appears twice in {path.name}")
        drops[row["id"]] = row["reason"]
    return drops


def stage_own_reads_rewrite() -> dict[str, object]:
    """New wording for the filtered own reads' unnatural questions (user, 27 Nov: "Rewrite
    questions first"): the teacher's decisions are kept in own_reads_rewrite_raw.jsonl under a
    digest of their settings, so a rerun only applies the meaning review's drops
    (review/own_reads_rewrite_drops.jsonl)."""
    from nl2sql.data.own_reads_rewrite import apply_rewrites, load_decisions, rewrite
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.evaluation.manifest import sha256_file
    from nl2sql.llm import OllamaClient

    source = WORK / "own_reads_filtered.jsonl"
    if sha256_file(source) != OWN_READS_FILTERED_SHA:
        raise SystemExit(f"{source.name} is not the filtered output the exit check judged")
    examples = load_jsonl(source)
    raw = WORK / "own_reads_rewrite_raw.jsonl"
    with OllamaClient(model=TEACHER, timeout_s=300.0) as teacher:
        info = teacher.model_info()
        config = {"teacher": TEACHER, "teacher_digest": info.get("digest"),
                  "source_sha256": OWN_READS_FILTERED_SHA}  # fmt: skip
        try:
            progress = rewrite(teacher, examples, DATA, raw, config=config)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
    _, decisions = load_decisions(raw)
    raw_sha = sha256_file(raw)
    reviewed = OWN_READS_REWRITE_DROPS.exists()
    drops = _rewrite_review(OWN_READS_REWRITE_DROPS, raw_sha) if reviewed else {}
    try:
        kept, dropped = apply_rewrites(examples, decisions, drops)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    inputs = [source, raw] + ([OWN_READS_REWRITE_DROPS] if reviewed else [])
    extra = {**config, "progress": progress, "raw_sha256": raw_sha,
             "reviewed": reviewed, "review_drops": len(drops),
             "rewritten": sum("original_question" in e.meta for e in kept),
             "by_pattern_before": dict(Counter(str(e.meta["pattern"]) for e in examples)),
             "by_pattern": dict(Counter(str(e.meta["pattern"]) for e in kept))}  # fmt: skip
    return write_stage(WORK, "own_reads_rewritten", kept, dropped, inputs, extra, DATA)


MISSING_TARGET = 350
MAX_PER_TABLE = 2
CLARIFY_TARGET = 350
OUTSIDE_TARGET = 150
# v1 used 976 tries for 26 kept; v2 keeps about 1 in 4, so it gets 1,600 more (17 Nov).
CLARIFY_MAX_TRIES = 2600


def _shuffled(examples: list[T], seed: int) -> list[T]:
    import random

    out = list(examples)
    random.Random(seed).shuffle(out)  # noqa: S311 - reproducible order, not security
    return out


def stage_variants() -> dict[str, object]:
    """Missing-table refusals on copies of the source databases, each probed by the teacher
    (dropped if it can still answer). Twin clarify examples are not built for training (their
    prompt equals the original's, slice 3.5 review)."""
    from collections import Counter

    from nl2sql.data.clarify_refuse import missing_table
    from nl2sql.data.records import Dropped, Example, load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.llm import OllamaClient

    source = load_jsonl(WORK / "dedupe.jsonl")
    kept: list[Example] = []
    dropped: list[Dropped] = []
    per_table: Counter[tuple[str, str]] = Counter()
    with OllamaClient(model=TEACHER, timeout_s=300.0) as probe:
        info = probe.model_info()
        for src in _shuffled([e for e in source if len(e.used_tables) == 1], seed=1):
            if len(kept) >= MISSING_TARGET:
                break
            key = (src.db_id, src.used_tables[0])
            if per_table[key] >= MAX_PER_TABLE:
                continue  # spread over many (database, table) pairs
            result = missing_table(src, DATA, DATA / "built", probe=probe)
            if isinstance(result, Example):
                kept.append(result)
                per_table[key] += 1
            else:
                dropped.append(result)
    referenced = {(DATA / e.db_path).resolve() for e in kept}
    for path in (DATA / "built" / "variants").glob("*.sqlite"):
        if path.resolve() not in referenced:
            path.unlink()  # generated copies no kept example uses
    extra = {"teacher_probe": TEACHER, "teacher_digest": info.get("digest"),
             "max_per_table": MAX_PER_TABLE, "pairs": len(per_table)}  # fmt: skip
    return write_stage(WORK, "variants", kept, dropped, [WORK / "dedupe.jsonl"], extra, DATA)


BASELINE_SIZE = 60


def check_baseline(teacher: object, reads: list) -> dict[str, object]:  # type: ignore[type-arg]
    """How the run-time check answers unchanged answerable questions: its false-positive rate
    for CLARIFY and REFUSE (slice 3.5 review: the check is the teacher judging itself)."""
    from collections import Counter

    from nl2sql.contract import OutputContractError, parse_action
    from nl2sql.data.schema_text import read_schema, render
    from nl2sql.e2e import build_messages

    kinds: Counter[str] = Counter()
    for e in reads:
        system, user = build_messages(render(read_schema(DATA / e.db_path)), e.question)
        try:
            kinds[parse_action(teacher.chat(system, user, temperature=0.0)).kind] += 1  # type: ignore[attr-defined]
        except OutputContractError:
            kinds["contract broken"] += 1
    return {"questions": len(reads), "answers": dict(kinds)}


def stage_clarify_teacher() -> dict[str, object]:
    """Teacher-written vague (clarify) and outside-knowledge (refuse) questions."""
    from nl2sql.data.clarify_refuse import teacher_rewrites
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.stage import write_stage
    from nl2sql.llm import OllamaClient

    reads = [e for e in load_jsonl(WORK / "dedupe.jsonl") if e.category == "read"]
    with OllamaClient(model=TEACHER, timeout_s=300.0) as teacher:
        info = teacher.model_info()
        progress = {
            "clarify": teacher_rewrites(teacher, _shuffled(reads, 2), DATA,
                                        WORK / "teacher_clarify.jsonl", kind="clarify",
                                        target=CLARIFY_TARGET, max_tries=CLARIFY_MAX_TRIES),
            "refuse": teacher_rewrites(teacher, _shuffled(reads, 3), DATA,
                                       WORK / "teacher_refuse.jsonl", kind="refuse",
                                       target=OUTSIDE_TARGET),
        }  # fmt: skip
        baseline = check_baseline(teacher, _shuffled(reads, 4)[:BASELINE_SIZE])
    kept = load_jsonl(WORK / "teacher_clarify.jsonl") + load_jsonl(WORK / "teacher_refuse.jsonl")
    dropped = [
        json.loads(line)
        for name in ("teacher_clarify_dropped.jsonl", "teacher_refuse_dropped.jsonl")
        if (WORK / name).exists()
        for line in (WORK / name).read_text().splitlines()
    ]
    extra = {"teacher": TEACHER, "teacher_digest": info.get("digest"), "progress": progress,
             "check_on_unchanged_questions": baseline}  # fmt: skip
    return write_stage(WORK, "clarify_teacher", kept, dropped, [WORK / "dedupe.jsonl"], extra, DATA)


FINAL = DATA / "final"
WRITE_TOTAL = 2500
VAL_SHARE = 0.05
SEED = 0


CORRECTIONS = (REPO / "review" / "corrections_v1.jsonl", REPO / "review" / "corrections_v2.jsonl")
# Second training round (slice 4.7, PLAN §5 mix change): drops refusals that refuse because a
# question names a year, and adds recent-date copies of training-side Spider reads.
CORRECTIONS_V2 = (*CORRECTIONS, REPO / "review" / "corrections_v3.jsonl")
FINAL_V2 = DATA / "final_v2"
DATED = DATA / "dbs_dated"


def stage_final(round_: int = 1) -> dict[str, object]:
    """Dedupe across every source, leak check, mix, split, exit check, review sheet. Round 2
    (data/final_v2) also applies corrections_v3 and adds recent-date copies of the training
    side's Spider reads after the split, so the validation set (and the held-out sample drawn
    from it) does not change."""
    corrections_files = CORRECTIONS if round_ == 1 else CORRECTIONS_V2
    final_dir = FINAL if round_ == 1 else FINAL_V2
    from nl2sql import sample_dbs
    from nl2sql.data.dedupe import dedupe
    from nl2sql.data.own_writes import verify_statement
    from nl2sql.data.records import Dropped, load_jsonl
    from nl2sql.data.schema_text import read_schema
    from nl2sql.data.clarify_refuse import reword_refusal
    from nl2sql.data.split import (
        apply_corrections,
        leak_check,
        mix,
        review_sheet,
        split_by_database,
    )
    from nl2sql.data.stage import write_stage
    from nl2sql.evaluation.items import load_items
    from nl2sql.evaluation.manifest import sha256_file

    parts = ["spider", "gretel", "own_writes", "own_inserts", "variants", "clarify_teacher"]
    sources = [WORK / f"{p}.jsonl" for p in parts if (WORK / f"{p}.jsonl").exists()]
    examples = [e for path in sources for e in load_jsonl(path)]
    # Agent review (17 Nov, user's request): named refusals reworded so they claim only what is
    # missing, then the recorded per-example fixes; both before dedupe so every check still runs.
    examples = [
        dc_replace(e, target=reword_refusal(e.target)) if e.action == "refuse" else e
        for e in examples
    ]
    corrections = [
        json.loads(line) for path in corrections_files for line in path.read_text().splitlines() if line
    ]
    examples, corrected_out, corrections_report = apply_corrections(examples, corrections)
    deduped, dup_dropped, dedupe_stats = dedupe(examples)

    dev = json.loads((SPIDER / "dev.json").read_text())
    own_path = REPO / "eval" / "items" / "own_v1.jsonl"
    own_items = load_items(own_path)
    table_sets = {e.db_id: {t.name.lower() for t in read_schema(DATA / e.db_path)} for e in deduped}
    leak_args = dict(dev_dbs={r["db_id"] for r in dev},
        dev_questions={r["question"] for r in dev},
        own_questions=[i.question for i in own_items],
        own_dbs=set(sample_dbs.DATABASES),
        own_tables={t.name.lower() for db in sample_dbs.DATABASES.values() for t in db.tables},
        table_sets=table_sets)
    clean, leaks, leak_report = leak_check(deduped, **leak_args)
    own_count = sum(e.source == "own-write" for e in clean)
    mixed, mix_report = mix(clean, max_gretel=max(1500, WRITE_TOTAL - own_count), seed=SEED)

    # Phase 3 exit check (PLAN.md §8): every kept write passes its state check, again here.
    final: list = []  # type: ignore[type-arg]
    failed: list[Dropped] = []
    for e in mixed:
        if e.category == "write":
            verdict = verify_statement(DATA / e.db_path, e.target)
            if isinstance(verdict, str):
                failed.append(
                    Dropped(e.id, e.db_id, e.question, e.target, f"exit check: {verdict}")
                )
                continue
        final.append(e)
    train, val = split_by_database(final, val_share=VAL_SHARE, seed=SEED)
    dated_report: dict[str, object] = {}
    if round_ == 2:
        from nl2sql.data.date_shift import ShiftRejected, shift_example

        dated, why = [], Counter()
        for e in train:
            if e.source == "spider":
                try:
                    dated.append(shift_example(e, DATA, DATED))
                except ShiftRejected as exc:
                    why[str(exc).split(":")[0]] += 1
        dated_tables = {e.db_id: table_sets[e.db_id] for e in dated}
        dated_clean, dated_leaks, _ = leak_check(dated, **{**leak_args, "table_sets": dated_tables})
        leaks += dated_leaks
        train += dated_clean
        dated_report = {"kept": len(dated_clean), "leaks": len(dated_leaks),
                        "rejected": dict(why.most_common()), "databases": len({e.db_id for e in dated_clean})}  # fmt: skip
    sheet = review_sheet(train, DATA / "review" / "train_sample_100.md", size=100, seed=SEED)
    extra = {
        "dedupe": dedupe_stats,
        "corrections": {"files": {p.relative_to(REPO).as_posix(): sha256_file(p) for p in corrections_files},
                        **corrections_report,
                        "refusals_reworded": True},
        "leaks": leak_report,
        # What the leak check compared against (mle-reviewer, 17 Nov): the own test set is a
        # draft (60 of 200), so stage_final must run again once the 200 are frozen.
        "leak_inputs": {
            "spider_dev": sha256_file(SPIDER / "dev.json"),
            "own_items": {"path": "eval/items/own_v1.jsonl", "sha256": sha256_file(own_path),
                          "count": len(own_items),
                          "verified_by_user": sum(bool(getattr(i, "verified_by_user", False))
                                                  for i in own_items),
                          "agent_reviewed": sum(bool(getattr(i, "agent_reviewed", False))
                                                for i in own_items)},
            "sample_dbs": sha256_file(Path(sample_dbs.__file__)),
        },
        # Provenance of the generated parts: code state and teacher of each upstream stage.
        "upstream": {
            p: {k: s.get(k) for k in ("code_commit", "code_dirty", "teacher", "teacher_digest",
                                      "created", "output_sha256")}
            for p in parts
            if (s := _stats(WORK / f"{p}_stats.json"))
        },
        "mix": mix_report,
        "exit_check": {"writes_checked": sum(e.category == "write" for e in mixed),
                       "failed": len(failed)},
        "review_sheet": {"path": "data/review/train_sample_100.md", "ids": [e.id for e in sheet]},
        "val_dbs": sorted({e.db_id for e in val})[:50],
        "round": round_,
        "dated": dated_report,
    }  # fmt: skip
    write_stage(final_dir, "val", val, [], sources, {"part": "validation"}, DATA)
    return write_stage(
        final_dir, "train", train, corrected_out + dup_dropped + leaks + failed, sources, extra, DATA
    )


FINAL_V3 = DATA / "final_v3"


def stage_final_v3() -> dict[str, object]:
    """Round 3 (slice 4.8, user 26 Nov: "Keep 3 patterns, fix"): round 2's train as it is plus
    the filtered own reads, after the same leak check and a dedupe against round 2's train.
    The validation file is copied byte for byte, so the held-out sample does not change."""
    import shutil

    from nl2sql import sample_dbs
    from nl2sql.data.dedupe import dedupe
    from nl2sql.data.records import load_jsonl
    from nl2sql.data.schema_text import read_schema
    from nl2sql.data.split import leak_check
    from nl2sql.data.stage import write_stage
    from nl2sql.evaluation.items import load_items
    from nl2sql.evaluation.manifest import sha256_file

    base = load_jsonl(FINAL_V2 / "train.jsonl")
    own_path = WORK / "own_reads_rewritten.jsonl"  # user, 27 Nov: "Rewrite questions first"
    own_stats = json.loads((WORK / "own_reads_rewritten_stats.json").read_text())
    if not own_stats.get("reviewed"):
        raise SystemExit("the rewritten questions have not had the meaning review applied")
    own = load_jsonl(own_path)
    # wrong golds the seed-3 exit review found (user, 27 Nov: "Train on the 89")
    exit_drops = _review_drops_plain(OWN_READS_EXIT_DROPS)
    unknown = set(exit_drops) - {e.id for e in own}
    if unknown:
        raise SystemExit(f"exit-review drops for unknown ids: {sorted(unknown)}")
    offered = len(own)
    own = [e for e in own if e.id not in exit_drops]
    dev = json.loads((SPIDER / "dev.json").read_text())
    items = load_items(REPO / "eval" / "items" / "own_v1.jsonl")
    table_sets = {e.db_id: {t.name.lower() for t in read_schema(DATA / e.db_path)} for e in own}
    clean, leaks, leak_report = leak_check(
        own, dev_dbs={r["db_id"] for r in dev}, dev_questions={r["question"] for r in dev},
        own_questions=[i.question for i in items], own_dbs=set(sample_dbs.DATABASES),
        own_tables={t.name.lower() for db in sample_dbs.DATABASES.values() for t in db.tables},
        table_sets=table_sets)  # fmt: skip
    from nl2sql.data.split import base_db

    val_ids = {base_db(e) for e in load_jsonl(FINAL_V2 / "val.jsonl")}
    on_val = [e for e in clean if base_db(e) in val_ids]
    if on_val:
        raise SystemExit(f"own reads on validation databases: {[e.id for e in on_val]}")
    deduped, dup_dropped, dedupe_stats = dedupe(base + clean)
    # round 2 added its dated reads after its own dedupe, so dedupe(base) alone drops some of
    # base; only losses the own reads cause count (round 2's train is kept whole either way)
    alone = {e.id for e in dedupe(base)[0]}
    lost = {e.id for e in base} - {e.id for e in deduped} - ({e.id for e in base} - alone)
    if lost:
        raise SystemExit(f"own reads would push out round-2 examples: {sorted(lost)[:5]}")
    base_ids = {e.id for e in base}
    clean_ids = {e.id for e in clean} - base_ids  # by id, not by source (mle-reviewer)
    added = [e for e in deduped if e.id in clean_ids]
    train = base + added
    own_dups = [d for d in dup_dropped if d.id in clean_ids]  # base duplicates stay in train
    FINAL_V3.mkdir(parents=True, exist_ok=True)
    for name in ("val.jsonl", "val_stats.json"):
        shutil.copyfile(FINAL_V2 / name, FINAL_V3 / name)
        if sha256_file(FINAL_V3 / name) != sha256_file(FINAL_V2 / name):
            raise SystemExit(f"{name} is not byte-identical to round 2")
    extra = {"round": 3, "base": {"path": "data/final_v2/train.jsonl",
                                  "sha256": sha256_file(FINAL_V2 / "train.jsonl"), "count": len(base)},
             "own_reads": {"path": str(own_path.relative_to(REPO)), "sha256": sha256_file(own_path),
                           "offered": offered, "exit_review_drops": len(exit_drops),
                           "added": len(added), "leaks": len(leaks),
                           "duplicates": len(own_dups),
                           "by_pattern": dict(Counter(str(e.meta["pattern"]) for e in added))},
             "leaks": leak_report, "dedupe": dedupe_stats,
             "val_sha256": sha256_file(FINAL_V3 / "val.jsonl"),
             "own_reads_rewritten_stats": sha256_file(WORK / "own_reads_rewritten_stats.json")}  # fmt: skip
    return write_stage(FINAL_V3, "train", train, leaks + own_dups, [FINAL_V2 / "train.jsonl", own_path, OWN_READS_EXIT_DROPS], extra, DATA)


def _stats(path: Path) -> dict[str, object]:
    return dict(json.loads(path.read_text())) if path.exists() else {}


STAGES: dict[str, Callable[[], dict[str, object]]] = {
    "final": stage_final,
    "final_v2": lambda: stage_final(2),
    "final_v3": stage_final_v3,
    "variants": stage_variants,
    "clarify_teacher": stage_clarify_teacher,
    "own_writes": stage_own_writes,
    "own_inserts": stage_own_inserts,
    "own_reads": stage_own_reads,
    "own_reads_smoke": lambda: stage_own_reads(smoke=True),
    "clarify_readings": stage_clarify_readings,
    "clarify_readings_pilot": lambda: stage_clarify_readings(limit=CLARIFY_READINGS_PILOT_DBS),
    "clarify_readings_smoke": lambda: stage_clarify_readings(smoke=True),
    "own_reads_filter": stage_own_reads_filter,
    "own_reads_rewrite": stage_own_reads_rewrite,
    "spider": stage_spider,
    "gretel": stage_gretel,
    "dedupe": stage_dedupe,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stages", nargs="+", choices=sorted(STAGES))
    args = parser.parse_args(argv)
    for name in args.stages:
        stats = STAGES[name]()
        summary = {k: stats[k] for k in ("stage", "kept", "dropped", "by_category", "databases")}
        print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
