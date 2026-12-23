"""The product pipeline (phase 7 slice 7.1): one request end to end, with a scripted model in
place of the fine-tuned one. Every query runs through the executor."""

import sqlite3
from collections.abc import Sequence
from pathlib import Path

import pytest

from nl2sql.pipeline import ConfirmationNeeded, Pipeline, SqliteBackend

from .data.conftest import build


class Scripted:
    """Answers with a fixed list of candidates per question; records every prompt."""

    def __init__(self, answers: dict[str, Sequence[str]]) -> None:
        self.answers = answers
        self.prompts: list[str] = []

    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]:
        user = messages[-1]["content"]
        self.prompts.append(user)
        question = user.rsplit("Question: ", 1)[-1]
        return list(self.answers[question])[:n]


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return build(
        tmp_path / "shop.sqlite",
        ["create table customers (id integer primary key, name text, city text)",
         "create table orders (id integer primary key, customer_id integer, total real)",
         "insert into customers values (1, 'Ann', 'Paris'), (2, 'Bo', 'Lyon'), "
         "(3, 'Cy', 'Paris')",
         "insert into orders values (1, 1, 10), (2, 1, 20), (3, 2, 5)"],
    )  # fmt: skip


def make(
    shop: Path, tmp_path: Path, answers: dict[str, Sequence[str]]
) -> tuple[Pipeline, Scripted]:
    model = Scripted(answers)
    return Pipeline(SqliteBackend(shop), model, tmp_path / "state"), model


MOVE = "SQL: UPDATE customers SET city = 'Paris' WHERE id = 2"


def test_a_read_all_candidates_agree_on_is_answered_with_its_rows(
    shop: Path, tmp_path: Path
) -> None:
    q = "How many customers are there?"
    pipe, _ = make(shop, tmp_path, {q: ["SQL: SELECT count(*) FROM customers"] * 5})
    answer = pipe.ask(q)
    assert answer.kind == "answer"
    assert answer.sql == "SELECT count(*) FROM customers"
    assert answer.rows == ((3,),)
    assert answer.warnings == ()


def test_a_split_between_readings_asks_back(shop: Path, tmp_path: Path) -> None:
    q = "Show the Paris people"
    pipe, _ = make(shop, tmp_path, {q: [
        "SQL: SELECT name FROM customers WHERE city = 'Paris'",
        "SQL: SELECT name FROM customers",
        "SQL: SELECT name FROM customers WHERE city = 'Paris'",
        "SQL: SELECT name FROM customers", "SQL: SELECT id FROM orders"]})  # fmt: skip
    answer = pipe.ask(q)
    assert answer.kind == "clarify"
    assert answer.text.startswith("The request can be read in more than one way")


def test_a_write_waits_for_confirmation_then_applies_is_audited_and_can_be_undone(
    shop: Path, tmp_path: Path
) -> None:
    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.kind == "confirm"
    assert answer.text == ("This will change city from 'Lyon' to 'Paris' in 1 row of customers "
                           "where id = 2.")  # fmt: skip
    assert _city(shop, 2) == "Lyon"  # nothing changed before confirmation
    assert answer.write_id is not None
    pipe.confirm(answer.write_id)
    assert _city(shop, 2) == "Paris"
    assert [e["outcome"] for e in pipe.audit.entries()][-1] == "confirmed"
    pipe.undo()
    assert _city(shop, 2) == "Lyon"


def test_a_confirmation_can_be_used_once_and_only_for_its_own_write(
    shop: Path, tmp_path: Path
) -> None:
    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.write_id is not None
    pipe.confirm(answer.write_id)
    with pytest.raises(KeyError):
        pipe.confirm(answer.write_id)
    with pytest.raises(KeyError):
        pipe.confirm("not-a-write")


def test_a_destructive_change_needs_the_table_name_typed(shop: Path, tmp_path: Path) -> None:
    q = "Drop the orders table"
    pipe, _ = make(shop, tmp_path, {q: ["SQL: DROP TABLE orders"] * 5})
    answer = pipe.ask(q)
    assert answer.kind == "confirm"
    assert answer.typed_confirmation == "orders"
    assert answer.write_id is not None
    with pytest.raises(ConfirmationNeeded):
        pipe.confirm(answer.write_id)
    pipe.confirm(answer.write_id, typed="orders")
    assert "orders" not in _tables(shop)


def test_the_executor_self_test_runs_when_the_pipeline_starts(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[Path] = []
    monkeypatch.setattr("nl2sql.pipeline.self_test", lambda p: called.append(p))
    make(shop, tmp_path, {})
    assert called == [shop]


def test_inferred_keys_are_offered_once_and_used_only_after_confirmation(
    shop: Path, tmp_path: Path
) -> None:
    q = "Total per customer"
    pipe, model = make(shop, tmp_path, {q: ["SQL: SELECT customer_id, sum(total) FROM orders "
                                            "GROUP BY customer_id"] * 5})  # fmt: skip
    answer = pipe.ask(q)
    assert [k.as_text() for k in answer.pending_keys] == ["orders.customer_id = customers.id"]
    assert "Foreign keys:" not in model.prompts[-1]
    pipe.decide_key(answer.pending_keys[0], confirmed=True)
    again = pipe.ask(q)
    assert again.pending_keys == ()
    assert "orders.customer_id = customers.id" in model.prompts[-1]


def test_confirmed_read_pairs_become_examples_and_writes_are_refused(
    shop: Path, tmp_path: Path
) -> None:
    q1, q2 = "How many orders are there?", "How many orders did Ann place?"
    pipe, model = make(shop, tmp_path, {
        q1: ["SQL: SELECT count(*) FROM orders"] * 5,
        q2: ["SQL: SELECT count(*) FROM orders WHERE customer_id = 1"] * 5})  # fmt: skip
    pipe.remember(q1, "SELECT count(*) FROM orders")
    with pytest.raises(ValueError, match="only reads"):
        pipe.remember("Delete everything", "DELETE FROM orders")
    pipe.ask(q2)
    assert "Examples:\nQuestion: How many orders are there?" in model.prompts[-1]


def test_stored_values_matching_the_question_reach_the_prompt(shop: Path, tmp_path: Path) -> None:
    q = "Who lives in lyon?"
    pipe, model = make(
        shop, tmp_path, {q: ["SQL: SELECT name FROM customers WHERE city = 'Lyon'"] * 5}
    )
    pipe.ask(q)
    assert "'Lyon'" in model.prompts[-1]


def _city(db: Path, cid: int) -> str:
    con = sqlite3.connect(db)
    try:
        return str(con.execute("select city from customers where id = ?", (cid,)).fetchone()[0])
    finally:
        con.close()


def _tables(db: Path) -> set[str]:
    con = sqlite3.connect(db)
    try:
        return {r[0] for r in con.execute("select name from sqlite_master where type = 'table'")}
    finally:
        con.close()


def test_a_declined_write_changes_nothing_and_is_audited(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.write_id is not None
    pipe.decline(answer.write_id)
    assert _city(shop, 2) == "Lyon"
    assert pipe.audit.entries()[-1]["outcome"] == "declined"


@pytest.mark.parametrize(
    ("kind", "output"),
    [("clarify", "CLARIFY: Which year do you mean?"), ("refuse", "REFUSE: There is no such data.")],
)
def test_a_kept_question_or_refusal_is_audited(
    shop: Path, tmp_path: Path, kind: str, output: str
) -> None:
    # Fact check of 23 Dec: when no candidate read runs, consensus keeps the greedy output; a
    # question or refusal kept that way was returned without an audit entry.
    q = "Show last year's refunds"
    outputs = [output] + ["SQL: SELECT * FROM refunds"] * 4
    pipe, _ = make(shop, tmp_path, {q: outputs})
    answer = pipe.ask(q)
    text = output.split(": ", 1)[1]
    assert (answer.kind, answer.text) == (kind, text)
    [entry] = pipe.audit.entries()
    assert (entry["question"], entry["candidates"]) == (q, outputs)
    assert (entry["kind"], entry["outcome"], entry["chosen_sql"]) == (kind, "declined", None)
    assert entry["detail"] == f"by the model: {text}"


def test_answers_that_cannot_run_are_refused_with_the_reason(shop: Path, tmp_path: Path) -> None:
    pipe, _ = make(shop, tmp_path, {
        "a": ["SQL: SELECT nope FROM nowhere"] * 5,
        "b": ["SQL: UPDATE nowhere SET x = 1"] * 5,
        "c": ["no contract line"] * 5,
        "d": ["REFUSE: there is no salary data"] * 5})  # fmt: skip
    assert pipe.ask("a").kind == "refused"
    assert pipe.ask("b").kind == "refused"
    broken = pipe.ask("c")
    assert broken.kind == "refused"
    assert "contract" in broken.text
    refused = pipe.ask("d")
    assert (refused.kind, refused.text) == ("refuse", "there is no salary data")


def test_the_value_index_is_rebuilt_after_a_write(shop: Path, tmp_path: Path) -> None:
    move, ask = "Move Bo to Nantes", "Who lives in nantes?"
    pipe, model = make(shop, tmp_path, {
        move: ["SQL: UPDATE customers SET city = 'Nantes' WHERE id = 2"] * 5,
        ask: ["SQL: SELECT name FROM customers WHERE city = 'Nantes'"] * 5})  # fmt: skip
    pipe.ask(ask)
    assert "'Nantes'" not in model.prompts[-1]
    answer = pipe.ask(move)
    assert answer.write_id is not None
    pipe.confirm(answer.write_id)
    pipe.ask(ask)
    assert "'Nantes'" in model.prompts[-1]


def test_a_refused_apply_is_audited_and_the_write_can_be_retried(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.executor.sqlite_write import WriteRefused

    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.write_id is not None
    real = pipe.backend.apply

    def moved(*args: object) -> object:
        raise WriteRefused("the data changed since the preview")

    monkeypatch.setattr(pipe.backend, "apply", moved)
    with pytest.raises(WriteRefused):
        pipe.confirm(answer.write_id)
    assert pipe.audit.entries()[-1]["outcome"] == "refused"
    monkeypatch.setattr(pipe.backend, "apply", real)
    pipe.confirm(answer.write_id)
    assert _city(shop, 2) == "Paris"


def test_a_refused_undo_keeps_its_record_and_an_empty_undo_says_so(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.executor.sqlite_apply import UndoRefused

    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    with pytest.raises(IndexError, match="nothing to undo"):
        pipe.undo()
    answer = pipe.ask(q)
    assert answer.write_id is not None
    pipe.confirm(answer.write_id)
    real = pipe.backend.undo

    def refused(*args: object) -> None:
        raise UndoRefused("the rows changed since")

    monkeypatch.setattr(pipe.backend, "undo", refused)
    with pytest.raises(UndoRefused):
        pipe.undo()
    assert pipe.audit.entries()[-1]["outcome"] == "refused"
    monkeypatch.setattr(pipe.backend, "undo", real)
    pipe.undo()
    assert _city(shop, 2) == "Lyon"


def test_warnings_and_the_consensus_note_reach_the_answer(shop: Path, tmp_path: Path) -> None:
    q = "How many customers are in 'Rome'?"
    pipe, _ = make(shop, tmp_path, {q: ["SQL: SELECT count(*) FROM customers"] * 3
                                    + ["SQL: SELECT 7", "SQL: SELECT 8"]})  # fmt: skip
    answer = pipe.ask(q)
    assert answer.kind == "answer"
    assert any("Rome" in w for w in answer.warnings)
    assert "3 of 5 candidates agree on this result" in answer.warnings


def test_a_write_split_asks_back(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo"
    pipe, _ = make(shop, tmp_path, {q: [MOVE, "SQL: UPDATE customers SET city = 'Rome' WHERE id = 2",
                                        MOVE, MOVE, MOVE]})  # fmt: skip
    answer = pipe.ask(q)
    assert answer.kind == "clarify"
    assert "with different changes" in answer.text
    with pytest.raises(KeyError):
        pipe.decline("unknown")


def _audit_fails_on(monkeypatch: pytest.MonkeyPatch, *outcomes: str) -> None:
    from nl2sql.executor.audit import AuditLog

    real = AuditLog.record

    def record(self: AuditLog, **kwargs: object) -> object:
        if kwargs.get("outcome") in outcomes:
            raise OSError("disk full")
        return real(self, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(AuditLog, "record", record)


def test_an_audit_failure_after_a_commit_says_the_change_was_applied(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Phase 2 review: an audit write that failed after the commit raised as if the change had
    # failed, while it stayed committed.
    from nl2sql.pipeline import AuditNotWritten

    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.write_id is not None
    _audit_fails_on(monkeypatch, "confirmed", "undone")
    with pytest.raises(AuditNotWritten, match="was applied.*disk full") as caught:
        pipe.confirm(answer.write_id)
    assert caught.value.applied is not None
    assert _city(shop, 2) == "Paris"
    with pytest.raises(AuditNotWritten, match="was undone.*disk full"):
        pipe.undo()  # the undo record was kept
    assert _city(shop, 2) == "Lyon"


def test_an_audit_failure_while_recording_a_refusal_keeps_the_refusal(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.write_id is not None
    con = sqlite3.connect(shop)
    con.execute("update customers set city = 'Rome' where id = 2")  # the data moves
    con.commit()
    con.close()
    _audit_fails_on(monkeypatch, "refused")
    with pytest.raises(Exception, match="changed since the preview") as caught:
        pipe.confirm(answer.write_id)
    assert any("audit" in n for n in getattr(caught.value, "__notes__", []))


def test_a_broken_audit_chain_after_a_commit_is_named_as_possible_tampering(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.executor.audit import AuditLog, AuditTampered
    from nl2sql.pipeline import AuditNotWritten

    q = "Move Bo to Paris"
    pipe, _ = make(shop, tmp_path, {q: [MOVE] * 5})
    answer = pipe.ask(q)
    assert answer.write_id is not None

    def tampered(self: AuditLog, **kwargs: object) -> None:
        raise AuditTampered("entry 3 does not match its hash")

    monkeypatch.setattr(AuditLog, "record", tampered)
    with pytest.raises(AuditNotWritten, match="TAMPERED WITH"):
        pipe.confirm(answer.write_id)
    assert _city(shop, 2) == "Paris"


class _Down:
    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]:
        raise RuntimeError("model crashed on 'Ann'")


def test_a_model_crash_is_audited_and_still_raised(shop: Path, tmp_path: Path) -> None:
    # An exception before an answer left no audit entry, although every question is logged.
    pipe = Pipeline(SqliteBackend(shop), _Down(), tmp_path / "state")
    with pytest.raises(RuntimeError, match="model crashed"):
        pipe.ask("Who?")
    [entry] = pipe.audit.entries()
    assert (entry["question"], entry["outcome"]) == ("Who?", "failed")
    assert (entry["candidates"], entry["chosen_sql"]) == ([], None)
    assert entry["detail"] == "RuntimeError"  # error text can hold row values


@pytest.mark.parametrize("step", ["tables", "read"])
def test_a_lost_connection_is_audited_and_still_raised(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    pipe, _ = make(shop, tmp_path, {"Who?": ["SQL: SELECT name FROM customers"] * 5})

    def lost(*_: object) -> None:
        raise ConnectionError("connection lost")

    monkeypatch.setattr(pipe.backend, step, lost)
    with pytest.raises(ConnectionError, match="connection lost"):
        pipe.ask("Who?")
    [entry] = pipe.audit.entries()
    assert (entry["question"], entry["outcome"]) == ("Who?", "failed")
    assert len(entry["candidates"]) == (5 if step == "read" else 0)


def test_an_audit_failure_while_recording_a_crash_keeps_the_crash(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = Pipeline(SqliteBackend(shop), _Down(), tmp_path / "state")
    _audit_fails_on(monkeypatch, "failed")
    with pytest.raises(RuntimeError, match="model crashed") as caught:
        pipe.ask("Who?")
    assert any("audit" in n for n in getattr(caught.value, "__notes__", []))


def test_a_question_stopped_with_ctrl_c_is_audited(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = Pipeline(SqliteBackend(shop), _Down(), tmp_path / "state")

    def stopped(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(pipe.model, "candidates", stopped)
    with pytest.raises(KeyboardInterrupt):
        pipe.ask("Who?")
    [entry] = pipe.audit.entries()
    assert (entry["outcome"], entry["detail"]) == ("failed", "KeyboardInterrupt")


def test_a_tampered_log_is_named_in_the_note_on_a_crash(shop: Path, tmp_path: Path) -> None:
    pipe = Pipeline(SqliteBackend(shop), _Down(), tmp_path / "state")
    pipe.audit.path.write_text("not json\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="model crashed") as caught:
        pipe.ask("Who?")
    assert any("TAMPERED WITH" in n for n in caught.value.__notes__)
