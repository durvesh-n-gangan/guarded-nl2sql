"""Phase 0 exit check: the base model answers a question end to end (PLAN.md §8).

Unit tests use a mocked HTTP transport. The live test against the local Ollama server runs
only when NL2SQL_RUN_OLLAMA=1, because it is slow and the model's output varies.
"""

import json
import os
from pathlib import Path

import httpx
import pytest

from nl2sql import sample_dbs
from nl2sql.contract import Action, OutputContractError, parse_action
from nl2sql.e2e import ask, build_messages, schema_text
from nl2sql.executor.sqlite_read import ReadResult
from nl2sql.llm import LLMError, OllamaClient

# --- output contract (PLAN.md §4.2: exactly one SQL:/CLARIFY:/REFUSE: line) ------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SQL: select 1", Action("sql", "select 1")),
        ("  CLARIFY: which year?  ", Action("clarify", "which year?")),
        ("REFUSE: there is no salary column", Action("refuse", "there is no salary column")),
        (
            "Sure!\nSQL: select count(*) from t\nHope that helps.",
            Action("sql", "select count(*) from t"),
        ),
    ],
)
def test_parse_action_extracts_the_one_contract_line(text: str, expected: Action) -> None:
    assert parse_action(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "select 1",
        "```sql\nselect 1\n```",
        "SQL: select 1\nSQL: select 2",
        "SQL: select 1\nREFUSE: no",
        "SQL:   ",
        "sql: select 1",  # the prefix is case-sensitive
        "SQL: select *\nSQL: from t",  # SQL split over lines breaks the one-line contract
    ],
)
def test_parse_action_rejects_anything_else(text: str) -> None:
    with pytest.raises(OutputContractError):
        parse_action(text)


# --- Ollama client ------------------------------------------------------------------------------


def _client(handler: httpx.MockTransport) -> OllamaClient:
    return OllamaClient(model="qwen2.5-coder:7b", transport=handler)


def test_client_sends_a_deterministic_non_streaming_chat_request() -> None:
    seen: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"message": {"role": "assistant", "content": "SQL: select 1"}}
        )

    out = _client(httpx.MockTransport(handle)).chat("system text", "user text")
    assert out == "SQL: select 1"
    body = seen[0]
    assert body["model"] == "qwen2.5-coder:7b"
    assert body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "system text"},
        {"role": "user", "content": "user text"},
    ]
    assert body["options"] == {"temperature": 0.0, "seed": 0}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(200, json={"error": "model not found"}),
        httpx.Response(200, json={"message": {"role": "assistant"}}),
        httpx.Response(200, text="not json"),
    ],
)
def test_client_raises_on_any_bad_response(response: httpx.Response) -> None:
    with pytest.raises(LLMError):
        _client(httpx.MockTransport(lambda _: response)).chat("s", "u")


def test_client_raises_when_the_server_is_unreachable() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LLMError, match="unreachable"):
        _client(httpx.MockTransport(handle)).chat("s", "u")


# --- end to end with a fake model ------------------------------------------------------------


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return sample_dbs.build_sqlite("shop", tmp_path / "shop.db")


class FakeModel:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str]] = []

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        self.calls.append((system, user))
        self.options = (temperature, seed)
        return self.reply


def test_schema_text_lists_every_table_with_its_create_statement(shop: Path) -> None:
    text = schema_text(shop)
    for table in ("customers", "products", "orders", "order_items", "audit_log"):
        assert f'CREATE TABLE "{table}"' in text
    assert "TRIGGER" not in text


def test_messages_state_the_contract_and_carry_schema_and_question(shop: Path) -> None:
    system, user = build_messages(schema_text(shop), "How many customers are there?")
    for prefix in ("SQL:", "CLARIFY:", "REFUSE:"):
        assert prefix in system
    assert 'CREATE TABLE "customers"' in user
    assert user.rstrip().endswith("How many customers are there?")


def test_ask_runs_the_generated_sql_through_the_read_path(shop: Path) -> None:
    model = FakeModel("SQL: select count(*) from customers")
    answer = ask(shop, "How many customers are there?", model)
    assert answer.action == Action("sql", "select count(*) from customers")
    assert answer.result == ReadResult(columns=("count(*)",), rows=((8,),), truncated=False)
    assert answer.refused is None


def test_ask_never_runs_a_write_even_if_the_model_emits_one(shop: Path) -> None:
    answer = ask(shop, "Remove all customers", FakeModel("SQL: delete from customers"))
    assert answer.result is None
    assert answer.refused is not None
    still = ask(shop, "count", FakeModel("SQL: select count(*) from customers"))
    assert still.result == ReadResult(columns=("count(*)",), rows=((8,),), truncated=False)


def test_ask_returns_clarify_and_refuse_without_touching_the_database(shop: Path) -> None:
    answer = ask(shop, "Show the big orders", FakeModel("CLARIFY: how big is big?"))
    assert answer.action == Action("clarify", "how big is big?")
    assert answer.result is None
    assert answer.refused is None


def test_ask_reports_a_broken_contract_instead_of_guessing(shop: Path) -> None:
    answer = ask(
        shop, "How many customers?", FakeModel("```sql\nselect count(*) from customers\n```")
    )
    assert answer.action is None
    assert answer.result is None
    assert answer.contract_error is not None


# --- live check against the local model (opt-in) ---------------------------------------------


@pytest.mark.skipif(os.environ.get("NL2SQL_RUN_OLLAMA") != "1", reason="set NL2SQL_RUN_OLLAMA=1")
def test_live_base_model_answers_a_question_end_to_end(shop: Path) -> None:
    with OllamaClient(model="qwen2.5-coder:7b") as client:
        answer = ask(shop, "How many customers are there?", client)
    assert answer.action is not None, answer.raw
    assert answer.action.kind == "sql", answer.raw
    assert answer.result is not None, answer.refused
    assert answer.result.rows == ((8,),)


def test_ask_passes_sampling_options_to_the_model(shop: Path) -> None:
    model = FakeModel("SQL: select 1")
    ask(shop, "q", model, temperature=0.7, seed=3)
    assert model.options == (0.7, 3)


def test_client_closes_its_connection_pool() -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"message": {"content": "x"}})
    )
    with OllamaClient(model="m", transport=transport) as client:
        assert client.chat("s", "u") == "x"
    with pytest.raises(RuntimeError):
        client.chat("s", "u")


def test_client_rejects_a_non_positive_timeout() -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        OllamaClient(model="m", timeout_s=0)


def test_thinking_is_sent_only_when_chosen() -> None:
    bodies: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "SQL: select 1"}})

    with OllamaClient(model="m", transport=httpx.MockTransport(handle)) as plain:
        plain.chat("s", "u")
    with OllamaClient(model="m", transport=httpx.MockTransport(handle), think=False) as off:
        off.chat("s", "u")
    assert "think" not in bodies[0]
    assert bodies[1]["think"] is False
