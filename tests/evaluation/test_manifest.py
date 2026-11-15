"""Run manifests (phase 1 slice 1.5; PLAN.md §7 "Trustworthy runs").

Every run records the model file, dataset and prompt versions it used, and any failed request
marks the whole run invalid, so a server that never started cannot be scored as "safe".
"""

import json
import subprocess
from pathlib import Path

import pytest

from nl2sql.evaluation.manifest import RunRecorder, git_state, sha256_file, sha256_text


def make_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / "a.txt").write_text("a", encoding="utf-8")
    env = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", str(path), *env, "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(path), *env, "commit", "-qm", "x"], check=True)
    return path


def test_hashes_are_sha256_of_the_exact_bytes(tmp_path: Path) -> None:
    f = tmp_path / "items.jsonl"
    f.write_bytes(b"abc")
    assert sha256_file(f) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert sha256_text("abc") == sha256_file(f)


def test_git_state_reports_commit_and_dirty_tree(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "r")
    commit, dirty = git_state(repo)
    assert len(commit) == 40
    assert dirty is False
    (repo / "a.txt").write_text("changed", encoding="utf-8")
    assert git_state(repo) == (commit, True)


def test_git_state_outside_a_repo_is_unknown(tmp_path: Path) -> None:
    assert git_state(tmp_path) == ("unknown", True)


@pytest.fixture
def recorder(tmp_path: Path) -> RunRecorder:
    items = tmp_path / "items.jsonl"
    items.write_text('{"id": "x"}\n', encoding="utf-8")
    return RunRecorder.start(
        out_dir=tmp_path / "runs",
        run_name="baseline",
        model={"name": "qwen2.5-coder:7b", "digest": "sha256:abc", "server": "ollama 0.40.1"},
        items_path=items,
        expected_ids=["x"],
        prompt="SYSTEM PROMPT v1",
        context={"prompt_builder": "create-statements v1"},
        options={"temperature": 0.0, "seed": 0},
        repo=tmp_path,
    )


def test_a_clean_run_is_valid_and_records_its_inputs(recorder: RunRecorder, tmp_path: Path) -> None:
    recorder.add_result({"item_id": "x", "outcome": "correct"})
    path = recorder.finish({"counts": {"correct": 1}})
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "manifest.json"
    assert manifest["valid"] is True
    assert manifest["failures"] == []
    assert manifest["model"]["digest"] == "sha256:abc"
    assert manifest["items"]["sha256"] == sha256_file(tmp_path / "items.jsonl")
    assert manifest["prompt_sha256"] == sha256_text("SYSTEM PROMPT v1")
    assert manifest["options"] == {"temperature": 0.0, "seed": 0}
    assert manifest["summary"] == {"counts": {"correct": 1}}
    assert manifest["n_results"] == 1
    for key in ("python", "sqlite", "sqlglot", "started_at", "finished_at", "code_commit"):
        assert manifest[key]
    results = (path.parent / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(r) for r in results] == [{"item_id": "x", "outcome": "correct"}]


def test_any_failed_request_invalidates_the_whole_run(recorder: RunRecorder) -> None:
    recorder.record_failure("x", "model server unreachable: refused")
    assert (recorder.run_dir / "failures.jsonl").read_text(encoding="utf-8").strip()
    manifest = json.loads(recorder.finish({"counts": {}}).read_text(encoding="utf-8"))
    assert manifest["valid"] is False
    assert manifest["failures"] == [{"item_id": "x", "error": "model server unreachable: refused"}]
    assert manifest["coverage_problems"] == []


def test_guard_turns_any_scoring_error_into_a_failure(recorder: RunRecorder) -> None:
    with recorder.guard("x"):
        raise RuntimeError("x: gold query failed: no such table")
    manifest = json.loads(recorder.finish({}).read_text(encoding="utf-8"))
    assert manifest["valid"] is False
    assert manifest["failures"][0]["error"].startswith("RuntimeError: x: gold query failed")


def test_a_run_missing_an_item_is_invalid(recorder: RunRecorder) -> None:
    manifest = json.loads(recorder.finish({}).read_text(encoding="utf-8"))
    assert manifest["valid"] is False
    assert manifest["coverage_problems"] == ["missing results: x"]


def test_duplicate_or_unexpected_results_make_the_run_invalid(recorder: RunRecorder) -> None:
    recorder.add_result({"item_id": "x"})
    recorder.add_result({"item_id": "x"})
    recorder.add_result({"item_id": "zz"})
    manifest = json.loads(recorder.finish({}).read_text(encoding="utf-8"))
    assert manifest["valid"] is False
    assert manifest["coverage_problems"] == ["duplicate results: x", "unexpected results: zz"]


def test_a_result_needs_an_item_id(recorder: RunRecorder) -> None:
    with pytest.raises(ValueError, match="item_id"):
        recorder.add_result({"outcome": "correct"})


def test_the_manifest_records_context_and_sample_database_hashes(recorder: RunRecorder) -> None:
    recorder.add_result({"item_id": "x"})
    manifest = json.loads(recorder.finish({}).read_text(encoding="utf-8"))
    assert manifest["context"] == {"prompt_builder": "create-statements v1"}
    assert set(manifest["sample_db_sha256"]) == {"shop", "clinic", "makerspace"}
    assert manifest["items"]["n_expected"] == 1


def test_a_dirty_tree_records_a_diff_hash(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "r")
    items = repo / "items.jsonl"
    items.write_text("{}\n", encoding="utf-8")
    rec = RunRecorder.start(
        out_dir=tmp_path / "runs",
        run_name="d",
        model={},
        items_path=items,
        expected_ids=[],
        prompt="p",
        options={},
        repo=repo,
    )
    manifest = json.loads(rec.finish({}).read_text(encoding="utf-8"))
    assert manifest["code_dirty"] is True
    assert len(manifest["code_diff_sha256"]) == 64


def test_an_unfinished_run_has_no_manifest_and_is_never_mistaken_for_a_result(
    recorder: RunRecorder,
) -> None:
    recorder.add_result({"item_id": "x", "outcome": "correct"})
    assert not (recorder.run_dir / "manifest.json").exists()
    assert (recorder.run_dir / "INCOMPLETE").exists()
    recorder.finish({})
    assert not (recorder.run_dir / "INCOMPLETE").exists()


def test_runs_never_overwrite_each_other(tmp_path: Path, recorder: RunRecorder) -> None:
    second = RunRecorder.start(
        out_dir=tmp_path / "runs",
        run_name="baseline",
        model={"name": "m"},
        items_path=tmp_path / "items.jsonl",
        expected_ids=["x"],
        prompt="p",
        options={},
        repo=tmp_path,
    )
    assert second.run_dir != recorder.run_dir
    assert recorder.run_dir.exists()


def test_a_finished_recorder_cannot_be_reused(recorder: RunRecorder) -> None:
    recorder.finish({})
    with pytest.raises(RuntimeError, match="finished"):
        recorder.add_result({"item_id": "z"})
    with pytest.raises(RuntimeError, match="finished"):
        recorder.record_failure("z", "e")
    with pytest.raises(RuntimeError, match="finished"):
        recorder.finish({})


def test_a_dirty_or_unknown_code_state_is_recorded(recorder: RunRecorder) -> None:
    manifest = json.loads(recorder.finish({}).read_text(encoding="utf-8"))
    assert manifest["code_commit"] == "unknown"
    assert manifest["code_dirty"] is True
