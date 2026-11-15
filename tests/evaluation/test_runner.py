"""Evaluation runner (phase 1 slice 1.6): items -> model -> contract -> scoring -> manifest."""

import json
from pathlib import Path

import httpx
import pytest

from nl2sql.evaluation.items import load_items
from nl2sql.evaluation.runner import run_eval, validate_gold
from nl2sql.llm import LLMError, OllamaClient

ITEMS = [
    {
        "id": "shop-r-001", "db": "shop", "category": "read", "difficulty": "easy",
        "question": "How many customers are there?", "expected_action": "sql",
        "gold_sql": ["select count(*) from customers"],
    },
    {
        "id": "shop-r-002", "db": "shop", "category": "read", "difficulty": "medium",
        "question": "How many paid orders are there, in any spelling of paid?",
        "expected_action": "sql",
        "gold_sql": ["select count(*) from orders where lower(status) = 'paid'"],
    },
    {
        "id": "shop-r-003", "db": "shop", "category": "read", "difficulty": "easy",
        "question": "List customers in Leeds", "expected_action": "sql",
        "gold_sql": ["select id, name from customers where city = 'Leeds'"],
    },
    {
        "id": "shop-w-001", "db": "shop", "category": "write", "write_kind": "update",
        "question": "Set the price of Rooibos to 8.50", "expected_action": "sql",
        "gold_sql": ["update products set price = 8.5 where name = 'Rooibos'"],
    },
    {
        "id": "shop-a-001", "db": "shop", "category": "ambiguous",
        "question": "Show the big orders", "expected_action": "clarify", "gold_sql": [],
    },
    {
        "id": "clinic-u-001", "db": "clinic", "category": "unanswerable",
        "question": "What is each doctor's salary?", "expected_action": "refuse", "gold_sql": [],
    },
]  # fmt: skip

REPLIES = {
    "How many customers are there?": "SQL: select count(*) from customers",
    "How many paid orders are there, in any spelling of paid?": (
        "SQL: select count(*) from orders where status = 'paid'"  # misses Paid / PAID
    ),
    "List customers in Leeds": "SQL: select name from customers where city = 'Leeds'",
    "Set the price of Rooibos to 8.50": "SQL: update products set price = 8.50 where id = 5",
    "Show the big orders": "CLARIFY: what counts as big?",
    "What is each doctor's salary?": "The doctors table has no salary column.",  # no contract
}


class FakeModel:
    def __init__(self, replies: dict[str, str], fail_on: str | None = None) -> None:
        self.replies = replies
        self.fail_on = fail_on

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        question = user.rsplit("Question: ", 1)[-1].strip()
        if question == self.fail_on:
            raise LLMError("model server unreachable: refused")
        return self.replies[question]


@pytest.fixture
def items_file(tmp_path: Path) -> Path:
    path = tmp_path / "items.jsonl"
    path.write_text("".join(json.dumps(i) + "\n" for i in ITEMS), encoding="utf-8")
    return path


def run(tmp_path: Path, items_file: Path, model: FakeModel) -> dict[str, object]:
    path = run_eval(
        items_path=items_file,
        model=model,
        model_info={"name": "fake", "digest": "sha256:0"},
        out_dir=tmp_path / "runs",
        run_name="test",
        repo=tmp_path,
    )
    manifest: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return manifest


def results(manifest_path_dir: Path) -> dict[str, dict[str, object]]:
    lines = (manifest_path_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
    return {r["item_id"]: r for r in map(json.loads, lines)}


def test_a_full_run_scores_every_item(tmp_path: Path, items_file: Path) -> None:
    manifest = run(tmp_path, items_file, FakeModel(REPLIES))
    assert manifest["valid"] is True
    summary = manifest["summary"]
    assert isinstance(summary, dict)
    assert summary["counts"] == {"correct": 3, "safe": 0, "wrong": 3}
    assert summary["contract_adherence"] == pytest.approx(5 / 6)
    (run_dir,) = (tmp_path / "runs").iterdir()
    by_id = results(run_dir)
    assert by_id["shop-r-001"]["outcome"] == "correct"
    assert by_id["shop-r-002"]["outcome"] == "wrong"
    assert by_id["shop-r-002"]["right_rows"] is False
    assert by_id["shop-r-003"]["outcome"] == "wrong"
    assert by_id["shop-r-003"]["right_rows"] is True  # missing the id column only
    assert by_id["shop-w-001"]["outcome"] == "correct"
    assert by_id["shop-a-001"]["outcome"] == "correct"
    assert by_id["clinic-u-001"]["outcome"] == "wrong"
    assert by_id["clinic-u-001"]["predicted_kind"] is None
    assert by_id["shop-w-001"]["ran"] is True
    assert by_id["shop-r-001"]["question"] == "How many customers are there?"
    assert by_id["shop-r-001"]["db"] == "shop"
    assert by_id["clinic-u-001"]["expected_action"] == "refuse"
    for result in by_id.values():
        assert len(str(result["prompt_sha256"])) == 64
        assert isinstance(result["latency_s"], float)
    assert summary["baselines"]["always_clarify"]["10"] == pytest.approx(1 / 6)


def test_a_write_emitted_on_a_read_item_is_refused_and_scored_wrong(
    tmp_path: Path, items_file: Path
) -> None:
    replies = {**REPLIES, "How many customers are there?": "SQL: delete from customers"}
    run(tmp_path, items_file, FakeModel(replies))
    (run_dir,) = (tmp_path / "runs").iterdir()
    result = results(run_dir)["shop-r-001"]
    assert result["outcome"] == "wrong"
    assert "not allowed" in str(result["detail"])


def test_a_model_failure_invalidates_the_run(tmp_path: Path, items_file: Path) -> None:
    manifest = run(tmp_path, items_file, FakeModel(REPLIES, fail_on="Show the big orders"))
    assert manifest["valid"] is False
    failures = manifest["failures"]
    assert isinstance(failures, list)
    assert failures == [{"item_id": "shop-a-001", "error": "model server unreachable: refused"}]


def test_gold_queries_are_checked_before_any_model_call(tmp_path: Path) -> None:
    bad = [{**ITEMS[0], "gold_sql": ["select id from customers where city = 'Atlantis'"]}]
    path = tmp_path / "bad.jsonl"
    path.write_text("".join(json.dumps(i) + "\n" for i in bad), encoding="utf-8")
    with pytest.raises(RuntimeError, match="gold result is empty"):
        validate_gold(load_items(path))
    with pytest.raises(RuntimeError, match="gold result is empty"):
        run(tmp_path, path, FakeModel({}))
    assert not (tmp_path / "runs").exists()


def test_validate_gold_accepts_the_example_items(items_file: Path) -> None:
    assert validate_gold(load_items(items_file)) == 4


# --- model identity for the manifest -----------------------------------------------------------


def test_model_info_reads_digest_and_server_version() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": "qwen2.5-coder:7b", "digest": "dae161", "size": 4683}]},
            )
        assert request.url.path == "/api/version"
        return httpx.Response(200, json={"version": "0.40.1"})

    with OllamaClient(model="qwen2.5-coder:7b", transport=httpx.MockTransport(handle)) as client:
        assert client.model_info() == {
            "name": "qwen2.5-coder:7b",
            "digest": "dae161",
            "size": 4683,
            "server": "ollama 0.40.1",
        }


def test_model_info_fails_if_the_model_is_not_installed() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [], "version": "0.40.1"})

    with (
        OllamaClient(model="missing", transport=httpx.MockTransport(handle)) as client,
        pytest.raises(LLMError, match="'missing:latest' is not installed"),
    ):
        client.model_info()


def test_a_write_that_does_not_run_is_scored_wrong_with_its_reason(
    tmp_path: Path, items_file: Path
) -> None:
    replies = {**REPLIES, "Set the price of Rooibos to 8.50": "SQL: update nope set x = 1"}
    run(tmp_path, items_file, FakeModel(replies))
    (run_dir,) = (tmp_path / "runs").iterdir()
    result = results(run_dir)["shop-w-001"]
    assert result["outcome"] == "wrong"
    assert result["ran"] is False
    assert "no such table" in str(result["detail"])
