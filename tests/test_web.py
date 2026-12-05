"""The local web page (phase 7 slice 7.3): the same pipeline behind a small FastAPI app that
serves only this machine. Every request needs the token the served page carries, and a Host
of 127.0.0.1 or localhost, so another site in the browser cannot drive it."""

import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nl2sql.pipeline import Pipeline, SqliteBackend
from nl2sql.web import create_app

from .data.conftest import build


class Scripted:
    def __init__(self, answers: Mapping[str, Sequence[str]]) -> None:
        self.answers = answers

    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]:
        return list(self.answers[messages[-1]["content"].rsplit("Question: ", 1)[-1]])[:n]


MOVE = ["SQL: UPDATE customers SET city = 'Paris' WHERE id = 2"] * 5


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return build(
        tmp_path / "shop.sqlite",
        ["create table customers (id integer primary key, name text, city text)",
         "create table orders (id integer primary key, customer_id integer, total real)",
         "insert into customers values (1, 'Ann', 'Paris'), (2, 'Bo', 'Lyon')",
         "insert into orders values (1, 1, 10)"],
    )  # fmt: skip


def client(
    shop: Path, tmp_path: Path, answers: Mapping[str, Sequence[str]]
) -> tuple[TestClient, str]:
    pipe = Pipeline(SqliteBackend(shop), Scripted(answers), tmp_path / "state")
    app, token = create_app(pipe)
    return TestClient(app, base_url="http://127.0.0.1"), token


def _city(db: Path) -> str:
    con = sqlite3.connect(db)
    try:
        return str(con.execute("select city from customers where id = 2").fetchone()[0])
    finally:
        con.close()


def test_the_page_carries_the_token(shop: Path, tmp_path: Path) -> None:
    web, token = client(shop, tmp_path, {})
    page = web.get("/")
    assert page.status_code == 200
    assert token in page.text
    assert "text/html" in page.headers["content-type"]


def test_requests_without_the_token_or_from_another_host_are_refused(
    shop: Path, tmp_path: Path
) -> None:
    web, token = client(shop, tmp_path, {"q": ["SQL: SELECT 1"] * 5})
    assert web.post("/api/ask", json={"question": "q"}).status_code == 403
    bad = web.post("/api/ask", json={"question": "q"}, headers={"X-NL2SQL-Token": "wrong"})
    assert bad.status_code == 403
    rebound = web.post("/api/ask", json={"question": "q"},
                       headers={"X-NL2SQL-Token": token, "Host": "evil.example"})  # fmt: skip
    assert rebound.status_code == 403
    assert "access-control-allow-origin" not in rebound.headers


def test_a_read_is_answered(shop: Path, tmp_path: Path) -> None:
    q = "How many customers are there?"
    web, token = client(shop, tmp_path, {q: ["SQL: SELECT count(*) FROM customers"] * 5})
    reply = web.post("/api/ask", json={"question": q}, headers={"X-NL2SQL-Token": token}).json()
    assert reply["kind"] == "answer"
    assert reply["sql"] == "SELECT count(*) FROM customers"
    assert reply["rows"] == [[2]]


def test_a_write_applies_only_on_confirm_and_can_be_undone(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo to Paris"
    web, token = client(shop, tmp_path, {q: MOVE})
    h = {"X-NL2SQL-Token": token}
    reply = web.post("/api/ask", json={"question": q}, headers=h).json()
    assert reply["kind"] == "confirm"
    assert _city(shop) == "Lyon"
    done = web.post("/api/confirm", json={"write_id": reply["write_id"]}, headers=h)
    assert done.status_code == 200
    assert _city(shop) == "Paris"
    assert web.post("/api/undo", headers=h).status_code == 200
    assert _city(shop) == "Lyon"
    again = web.post("/api/confirm", json={"write_id": reply["write_id"]}, headers=h)
    assert again.status_code == 404  # used, or stale after the write


def test_declining_and_wrong_typed_names_change_nothing(shop: Path, tmp_path: Path) -> None:
    q, drop = "Move Bo to Paris", "Drop orders"
    web, token = client(shop, tmp_path, {q: MOVE, drop: ["SQL: DROP TABLE orders"] * 5})
    h = {"X-NL2SQL-Token": token}
    reply = web.post("/api/ask", json={"question": q}, headers=h).json()
    assert (
        web.post("/api/decline", json={"write_id": reply["write_id"]}, headers=h).status_code == 200
    )
    assert _city(shop) == "Lyon"
    reply = web.post("/api/ask", json={"question": drop}, headers=h).json()
    assert reply["typed_confirmation"] == "orders"
    wrong = web.post("/api/confirm", json={"write_id": reply["write_id"], "typed": "x"}, headers=h)
    assert wrong.status_code == 409
    assert web.post("/api/undo", headers=h).status_code == 409  # nothing to undo


def test_inferred_keys_are_decided_by_their_text(tmp_path: Path) -> None:
    db = build(
        tmp_path / "plain.sqlite",
        ["create table customers (id integer primary key, name text)",
         "create table orders (id integer primary key, customer_id integer, total real)",
         "insert into customers values (1, 'Ann')", "insert into orders values (1, 1, 10)"],
    )  # fmt: skip
    q = "How many orders?"
    web, token = client(db, tmp_path, {q: ["SQL: SELECT count(*) FROM orders"] * 5})
    h = {"X-NL2SQL-Token": token}
    reply = web.post("/api/ask", json={"question": q}, headers=h).json()
    assert reply["pending_keys"] == ["orders.customer_id = customers.id"]
    ok = web.post("/api/key", json={"key": "orders.customer_id = customers.id", "confirmed": True},
                  headers=h)  # fmt: skip
    assert ok.status_code == 200
    assert (
        web.post("/api/key", json={"key": "nope", "confirmed": True}, headers=h).status_code == 404
    )
    assert web.post("/api/ask", json={"question": q}, headers=h).json()["pending_keys"] == []


@pytest.mark.parametrize("path", ["/api/ask", "/api/confirm", "/api/decline", "/api/undo",
                                  "/api/key"])  # fmt: skip
@pytest.mark.parametrize("headers", [{}, {"X-NL2SQL-Token": "wrong"}])
def test_every_endpoint_refuses_requests_without_the_token(
    shop: Path, tmp_path: Path, path: str, headers: dict[str, str]
) -> None:
    web, _ = client(shop, tmp_path, {})
    body = {"question": "q", "write_id": "x", "key": "k", "confirmed": True}
    assert web.post(path, json=body, headers=headers).status_code == 403


@pytest.mark.parametrize("host", ["evil.example", "LOCALHOST.evil.com", "127.0.0.1.evil.com",
                                  "[::1]:8765", "", "localhost."])  # fmt: skip
def test_foreign_hosts_are_refused_on_the_page_and_the_api(
    shop: Path, tmp_path: Path, host: str
) -> None:
    web, token = client(shop, tmp_path, {})
    assert web.get("/", headers={"Host": host}).status_code == 403
    bad = web.post("/api/undo", headers={"Host": host, "X-NL2SQL-Token": token})
    assert bad.status_code == 403


def test_localhost_with_a_port_and_any_case_is_accepted(shop: Path, tmp_path: Path) -> None:
    web, _ = client(shop, tmp_path, {})
    for host in ("localhost:8765", "LocalHost", "127.0.0.1:8765"):
        assert web.get("/", headers={"Host": host}).status_code == 200


def test_a_confirm_without_the_token_changes_nothing(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo to Paris"
    web, token = client(shop, tmp_path, {q: MOVE})
    reply = web.post("/api/ask", json={"question": q}, headers={"X-NL2SQL-Token": token}).json()
    forged = web.post("/api/confirm", json={"write_id": reply["write_id"]},
                      headers={"X-NL2SQL-Token": "guess"})  # fmt: skip
    assert forged.status_code == 403
    assert _city(shop) == "Lyon"


def test_every_response_forbids_framing_caching_and_foreign_scripts(
    shop: Path, tmp_path: Path
) -> None:
    web, token = client(shop, tmp_path, {})
    for response in (web.get("/"), web.post("/api/undo", headers={"X-NL2SQL-Token": token})):
        assert response.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
    page = web.get("/")
    nonce = page.headers["content-security-policy"].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in page.text


def test_the_page_script_has_no_html_injection_sinks() -> None:
    from nl2sql.web import PAGE

    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in PAGE


def test_a_destructive_change_applies_with_the_right_name_only(shop: Path, tmp_path: Path) -> None:
    drop = "Drop orders"
    web, token = client(shop, tmp_path, {drop: ["SQL: DROP TABLE orders"] * 5})
    h = {"X-NL2SQL-Token": token}
    reply = web.post("/api/ask", json={"question": drop}, headers=h).json()
    assert (
        web.post("/api/confirm", json={"write_id": reply["write_id"]}, headers=h).status_code == 409
    )
    con = sqlite3.connect(shop)
    try:
        assert con.execute("select count(*) from orders").fetchone()[0] == 1
    finally:
        con.close()
    ok = web.post(
        "/api/confirm", json={"write_id": reply["write_id"], "typed": "orders"}, headers=h
    )
    assert ok.status_code == 200


def test_api_handlers_run_on_the_server_thread_not_a_worker_thread(
    shop: Path, tmp_path: Path
) -> None:
    # MLX generates only on the thread that loaded the model; FastAPI runs plain `def`
    # handlers in a worker thread, so they must be coroutines (found when trying it, 3 Dec)
    import inspect

    pipe = Pipeline(SqliteBackend(shop), Scripted({}), tmp_path / "state")
    app, _ = create_app(pipe)
    handlers = {r.path: r.endpoint for r in app.routes if r.path.startswith("/api")}  # type: ignore[attr-defined]
    assert handlers
    assert all(inspect.iscoroutinefunction(h) for h in handlers.values())


def test_an_audit_failure_after_a_commit_is_done_with_a_warning(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.executor.audit import AuditLog

    real = AuditLog.record

    def record(self: AuditLog, **kwargs: object) -> object:
        if kwargs.get("outcome") in ("confirmed", "undone"):
            raise OSError("disk full")
        return real(self, **kwargs)  # type: ignore[arg-type]

    q = "Move Bo to Paris"
    web, token = client(shop, tmp_path, {q: MOVE})
    h = {"X-NL2SQL-Token": token}
    reply = web.post("/api/ask", json={"question": q}, headers=h).json()
    monkeypatch.setattr(AuditLog, "record", record)
    done = web.post("/api/confirm", json={"write_id": reply["write_id"]}, headers=h)
    assert done.status_code == 200
    assert "audit log" in done.json()["warning"]
    assert _city(shop) == "Paris"
    undone = web.post("/api/undo", headers=h)
    assert undone.status_code == 200
    assert "audit log" in undone.json()["warning"]
    assert _city(shop) == "Lyon"
