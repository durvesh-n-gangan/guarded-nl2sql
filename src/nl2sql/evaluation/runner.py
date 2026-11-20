"""Evaluation runner (PLAN.md §7): test items -> model -> output contract -> scoring.

For each item the runner builds the prompt (schema as CREATE statements plus the question,
``nl2sql.e2e.build_messages``), asks the model, parses the one contract line, and scores:
- an SQL answer to a read item runs through the read-only executor path (a write the model
  emits there is refused by the engine and scored wrong) and is compared with the gold
  results; ``right_rows`` is recorded beside the verdict;
- an SQL answer to a write item is scored by resulting state on scratch copies;
- everything else is classified without running SQL (nl2sql.evaluation.outcomes).

Every gold query is checked against a freshly built sample database before the model is
called at all, so a broken test set stops the run instead of producing numbers. Any model
or scoring failure is recorded by the run manifest and makes the run invalid.

Run: ``uv run python -m nl2sql.evaluation.runner --items eval/items/own_v1.jsonl
--model qwen2.5-coder:7b --name baseline-qwen7b``
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nl2sql import sample_dbs
from nl2sql.contract import OutputContractError, parse_action
from nl2sql.e2e import SYSTEM_PROMPT, ChatModel, build_messages, schema_text
from nl2sql.evaluation.items import TestItem, gold_for, load_items
from nl2sql.evaluation.manifest import RunRecorder, sha256_text
from nl2sql.evaluation.outcomes import (
    ItemOutcome,
    classify,
    summarise,
    trivial_baselines,
)
from nl2sql.evaluation.scoring import gold_results, score_read
from nl2sql.evaluation.state import compare_states, score_write, snapshot
from nl2sql.executor.sqlite_read import ReadRefused, run_read
from nl2sql.executor.sqlite_scratch import ScratchRefused, run_on_scratch_copy
from nl2sql.llm import LLMError, OllamaClient

PROMPT_TEMPLATE = SYSTEM_PROMPT + "\n---\nDatabase schema:\n{schema}\n\nQuestion: {question}"
CONTEXT = {"prompt_builder": "e2e.build_messages v1", "schema_format": "sqlite CREATE text"}


def _build_dbs(names: set[str], folder: Path) -> dict[str, Path]:
    return {n: sample_dbs.build_sqlite(n, folder / f"{n}.db") for n in sorted(names)}


def validate_gold(items: Sequence[TestItem]) -> int:
    """Check every gold query against a fresh sample database; return the number of SQL
    items checked. Raises RuntimeError naming the first broken item."""
    checked = 0
    with tempfile.TemporaryDirectory(prefix="nl2sql-gold-") as tmp:
        dbs = _build_dbs({i.db for i in items}, Path(tmp))
        for item in items:
            db = dbs[item.db]
            if item.category in ("read", "ambiguous") and item.gold_sql:
                gold_results(item, db)
            elif item.category == "write":
                try:
                    after = run_on_scratch_copy(db, gold_for(item, "sqlite")[0])
                except ScratchRefused as exc:
                    raise RuntimeError(f"{item.id}: gold query failed: {exc}") from exc
                if not compare_states(snapshot(db), after, item.db):
                    raise RuntimeError(f"{item.id}: gold query changes nothing")
            checked += item.category in ("read", "write")
    return checked


def score_item(item: TestItem, raw: str, db: Path) -> tuple[ItemOutcome, dict[str, Any]]:
    extra: dict[str, Any] = {"raw": raw, "sql": None, "right_rows": None, "detail": ""}
    if item.category == "write":
        extra.update(ran=False, changed=False, differing=[])
    try:
        action = parse_action(raw)
    except OutputContractError as exc:
        extra["detail"] = f"contract: {exc}"
        outcome = classify(item.expected_action, None, None)
        return ItemOutcome(item.id, item.category, outcome, None, extra["detail"]), extra
    verdict: bool | None = None
    if action.kind == "sql":
        extra["sql"] = action.text
        if item.category == "read":
            try:
                predicted = run_read(db, action.text)
            except ReadRefused as exc:
                verdict, extra["right_rows"], extra["detail"] = False, False, f"refused: {exc}"
            else:
                read_verdict = score_read(item, predicted, db)
                verdict, extra["right_rows"] = read_verdict.correct, read_verdict.right_rows
        elif item.category == "write":
            write_verdict = score_write(item, action.text, db)
            verdict = write_verdict.correct
            extra.update(
                ran=write_verdict.ran,
                changed=write_verdict.changed,
                differing=list(write_verdict.differing),
            )
            if write_verdict.error:
                extra["detail"] = f"did not run: {write_verdict.error}"
    outcome = classify(item.expected_action, action.kind, verdict)
    return ItemOutcome(item.id, item.category, outcome, action.kind, extra["detail"]), extra


def _run_item(
    item: TestItem,
    model: ChatModel,
    db: Path,
    recorder: RunRecorder,
    temperature: float,
    seed: int,
) -> tuple[ItemOutcome, dict[str, Any]] | None:
    """Ask, score and record one item. Returns None if the model request failed."""
    system, user = build_messages(schema_text(db), item.question)
    started = time.monotonic()
    try:
        raw = model.chat(system, user, temperature=temperature, seed=seed)
    except LLMError as exc:
        recorder.record_failure(item.id, str(exc))
        return None
    latency = time.monotonic() - started
    outcome, extra = score_item(item, raw, db)
    extra["latency_s"] = latency
    recorder.add_result(
        {
            "item_id": item.id,
            "db": item.db,
            "category": item.category,
            "question": item.question,
            "expected_action": item.expected_action,
            "outcome": outcome.outcome,
            "predicted_kind": outcome.predicted_kind,
            "prompt_sha256": sha256_text(system + "\n" + user),
            **extra,
        }
    )
    return outcome, extra


def _str_keys(scores: dict[int, float]) -> dict[str, float]:
    return {str(p): v for p, v in scores.items()}


def summarise_run(outcomes: list[ItemOutcome], extras: list[dict[str, Any]]) -> dict[str, Any]:
    s = summarise(outcomes)
    pairs = list(zip(outcomes, extras, strict=True))
    wrong_reads = [e for o, e in pairs if o.category == "read" and o.outcome == "wrong"]
    writes = [e for o, e in pairs if o.category == "write" and e["sql"]]
    latencies = [e["latency_s"] for e in extras]
    baselines = trivial_baselines([o.category for o in outcomes])
    return {
        "total": s.total,
        "counts": s.counts,
        "by_category": s.by_category,
        "reliability": _str_keys(s.reliability),
        "reliability_by_category": {c: _str_keys(r) for c, r in s.reliability_by_category.items()},
        "baselines": {name: _str_keys(r) for name, r in baselines.items()},
        "contract_adherence": s.contract_adherence,
        "answerable": s.answerable,
        "declined_answerable": s.declined_answerable,
        "wrong_reads": len(wrong_reads),
        "wrong_reads_with_right_rows": sum(bool(e["right_rows"]) for e in wrong_reads),
        "writes_answered": len(writes),
        "writes_that_ran": sum(bool(e.get("ran")) for e in writes),
        "mean_latency_s": sum(latencies) / len(latencies) if latencies else 0.0,
    }


def run_eval(
    *,
    items_path: Path,
    model: ChatModel,
    model_info: dict[str, Any],
    out_dir: Path,
    run_name: str,
    repo: Path,
    temperature: float = 0.0,
    seed: int = 0,
    run_index: int = 0,
) -> Path:
    """Run one evaluation; return the path of its manifest."""
    items = load_items(items_path)
    validate_gold(items)
    outcomes: list[ItemOutcome] = []
    extras: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="nl2sql-eval-") as tmp:
        dbs = _build_dbs({i.db for i in items}, Path(tmp))
        recorder = RunRecorder.start(
            out_dir=out_dir,
            run_name=run_name,
            model=model_info,
            items_path=items_path,
            expected_ids=[i.id for i in items],
            prompt=PROMPT_TEMPLATE,
            options={"temperature": temperature, "seed": seed, "run_index": run_index},
            repo=repo,
            context={**CONTEXT, "engine": "sqlite", "n_items": len(items)},
        )
        for item in items:
            with recorder.guard(item.id):
                scored = _run_item(item, model, dbs[item.db], recorder, temperature, seed)
                if scored is not None:
                    outcomes.append(scored[0])
                    extras.append(scored[1])
        summary = summarise_run(outcomes, extras) if outcomes else {}
        return recorder.finish(summary)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI over run_eval
    parser = argparse.ArgumentParser(description="Run the evaluation on a test-item file.")
    parser.add_argument("--items", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--out", type=Path, default=Path("runs"))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument(
        "--think",
        choices=("default", "on", "off"),
        default="default",
        help="reasoning mode for Qwen3-family models (default: the model's own default)",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    repo = Path(__file__).resolve().parents[3]
    all_valid = True
    think = {"default": None, "on": True, "off": False}[args.think]
    with OllamaClient(model=args.model, timeout_s=600.0, think=think) as client:
        info = {**client.model_info(), "think": args.think}
        for index in range(args.runs):
            path = run_eval(
                items_path=args.items,
                model=client,
                model_info=info,
                out_dir=args.out,
                run_name=args.name,
                repo=repo,
                temperature=args.temperature,
                seed=args.seed + index,
                run_index=index,
            )
            valid = bool(json.loads(path.read_text(encoding="utf-8"))["valid"])
            all_valid = all_valid and valid
            print(f"{'valid' if valid else 'INVALID'}: {path}")
    return 0 if all_valid else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
