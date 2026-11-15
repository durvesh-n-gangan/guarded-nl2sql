"""Baseline report from run manifests (phase 1 slice 1.8)."""

import json
from pathlib import Path

import pytest

from nl2sql.evaluation.report import collect, render_markdown


def write_run(root: Path, name: str, index: int, correct: int, *, valid: bool = True) -> Path:
    run_dir = root / f"2026111{index}T000000Z-{name}"
    run_dir.mkdir(parents=True)
    summary = {
        "total": 10,
        "counts": {"correct": correct, "safe": 1, "wrong": 9 - correct},
        "by_category": {
            "read": {"correct": correct, "safe": 0, "wrong": 6 - correct},
            "write": {"correct": 0, "safe": 1, "wrong": 1},
            "ambiguous": {"correct": 0, "safe": 0, "wrong": 1},
            "unanswerable": {"correct": 0, "safe": 0, "wrong": 1},
        },
        "reliability": {"0": correct / 10, "1": 0.0, "10": -5.0},
        "baselines": {"always_clarify": {"0": 0.1, "1": 0.1, "10": 0.1}},
        "contract_adherence": 1.0,
        "answerable": 8,
        "declined_answerable": 1,
        "wrong_reads": 6 - correct,
        "wrong_reads_with_right_rows": 1,
        "mean_latency_s": 1.5,
    }
    manifest = {
        "run_name": name,
        "valid": valid,
        "model": {"name": name, "digest": "d"},
        "items": {"sha256": "abc", "n_expected": 10},
        "options": {"run_index": index},
        "summary": summary,
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run_dir


def test_runs_are_grouped_by_name_with_mean_and_spread(tmp_path: Path) -> None:
    write_run(tmp_path, "m7b", 1, 5)
    write_run(tmp_path, "m7b", 2, 6)
    write_run(tmp_path, "m7b", 3, 4)
    groups, skipped = collect([tmp_path])
    assert skipped == []
    (group,) = groups
    assert group.name == "m7b"
    assert group.n_runs == 3
    assert group.metric("correct") == pytest.approx((0.5, 0.4, 0.6))
    assert group.metric("read_correct") == pytest.approx((5 / 6, 4 / 6, 6 / 6))


def test_invalid_and_unfinished_runs_are_listed_but_never_averaged(tmp_path: Path) -> None:
    write_run(tmp_path, "m7b", 1, 5)
    write_run(tmp_path, "m7b", 2, 9, valid=False)
    (tmp_path / "20261119T000000Z-crashed").mkdir()
    (tmp_path / "20261119T000000Z-crashed" / "INCOMPLETE").write_text("x", encoding="utf-8")
    groups, skipped = collect([tmp_path])
    assert groups[0].n_runs == 1
    assert sorted(s.split(":")[0] for s in skipped) == [
        "20261112T000000Z-m7b",
        "20261119T000000Z-crashed",
    ]


def test_runs_on_different_item_files_are_not_mixed(tmp_path: Path) -> None:
    write_run(tmp_path, "m7b", 1, 5)
    other = write_run(tmp_path, "m7b", 2, 6)
    manifest = json.loads((other / "manifest.json").read_text(encoding="utf-8"))
    manifest["items"]["sha256"] = "different"
    (other / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="different test-item files"):
        collect([tmp_path])


def test_markdown_table_lists_each_model_and_the_trivial_baseline(tmp_path: Path) -> None:
    write_run(tmp_path, "m7b", 1, 5)
    write_run(tmp_path, "m7b", 2, 6)
    groups, skipped = collect([tmp_path])
    text = render_markdown(groups, skipped)
    assert "| m7b | 2 |" in text
    assert "55.0% (50.0–60.0)" in text
    assert "always_clarify" in text
