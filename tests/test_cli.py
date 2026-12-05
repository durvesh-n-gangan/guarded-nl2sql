"""The command-line tool (phase 7 slice 7.2), with a scripted model and scripted keyboard input.
A write is applied only after the user answers yes at the keyboard."""

import io
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from nl2sql.cli import main

from .data.conftest import build


class Scripted:
    def __init__(self, answers: Mapping[str, Sequence[str]]) -> None:
        self.answers = answers

    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]:
        question = messages[-1]["content"].rsplit("Question: ", 1)[-1]
        return list(self.answers[question])[:n]


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    return build(
        tmp_path / "shop.sqlite",
        ["create table customers (id integer primary key, name text, city text)",
         "create table orders (id integer primary key, customer_id integer references "
         "customers(id), total real)",
         "insert into customers values (1, 'Ann', 'Paris'), (2, 'Bo', 'Lyon')",
         "insert into orders values (1, 1, 10)"],
    )  # fmt: skip


MOVE = ["SQL: UPDATE customers SET city = 'Paris' WHERE id = 2"] * 5
COUNT = ["SQL: SELECT count(*) FROM customers"] * 5


def run(shop: Path, tmp_path: Path, argv: list[str], keys: str,
        answers: Mapping[str, Sequence[str]]) -> tuple[int, str]:  # fmt: skip
    out = io.StringIO()
    code = main(["--db", str(shop), "--state", str(tmp_path / "state"), *argv],
                model=Scripted(answers), stdin=io.StringIO(keys), stdout=out,
                interactive=True)  # fmt: skip
    return code, out.getvalue()


def _city(db: Path) -> str:
    con = sqlite3.connect(db)
    try:
        return str(con.execute("select city from customers where id = 2").fetchone()[0])
    finally:
        con.close()


def test_one_question_prints_the_sql_and_the_rows(shop: Path, tmp_path: Path) -> None:
    q = "How many customers are there?"
    code, out = run(shop, tmp_path, ["ask", q], "", {q: COUNT})
    assert code == 0
    assert "SQL: SELECT count(*) FROM customers" in out
    assert "2" in out


def test_a_write_is_applied_only_after_yes(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo to Paris"
    code, out = run(shop, tmp_path, ["ask", q], "no\n", {q: MOVE})
    assert "This will change city from 'Lyon' to 'Paris'" in out
    assert _city(shop) == "Lyon"
    code, out = run(shop, tmp_path, ["ask", q], "yes\n", {q: MOVE})
    assert code == 0
    assert _city(shop) == "Paris"
    assert "Done." in out


def test_a_destructive_change_needs_the_table_name(shop: Path, tmp_path: Path) -> None:
    q = "Drop the orders table"
    drop = {q: ["SQL: DROP TABLE orders"] * 5}
    run(shop, tmp_path, ["ask", q], "yes\n", drop)
    con = sqlite3.connect(shop)
    assert con.execute("select count(*) from sqlite_master where name = 'orders'").fetchone()[0]
    con.close()
    code, out = run(shop, tmp_path, ["ask", q], "orders\n", drop)
    assert "Type the table name" in out
    con = sqlite3.connect(shop)
    assert not con.execute("select count(*) from sqlite_master where name = 'orders'").fetchone()[0]
    con.close()


def test_an_interactive_session_answers_undoes_and_lists_history(
    shop: Path, tmp_path: Path
) -> None:
    q1, q2 = "How many customers are there?", "Move Bo to Paris"
    keys = f"{q1}\n{q2}\nyes\n:undo\nno\n:undo\nyes\n:history\n:quit\n"
    code, out = run(shop, tmp_path, [], keys, {q1: COUNT, q2: MOVE})
    assert code == 0
    assert _city(shop) == "Lyon"  # applied, then undone
    assert "Not undone." in out
    assert "Undone." in out
    assert "confirmed" in out
    assert "undone" in out


def test_remember_keeps_the_last_read_as_an_example(shop: Path, tmp_path: Path) -> None:
    q = "How many customers are there?"
    run(shop, tmp_path, [], f"{q}\n:remember\n:quit\n", {q: COUNT})
    assert "How many customers are there?" in (tmp_path / "state" / "examples.json").read_text()


def test_inferred_keys_are_asked_about_once(tmp_path: Path) -> None:
    db = build(
        tmp_path / "plain.sqlite",
        ["create table customers (id integer primary key, name text)",
         "create table orders (id integer primary key, customer_id integer, total real)",
         "insert into customers values (1, 'Ann')", "insert into orders values (1, 1, 10)"],
    )  # fmt: skip
    q = "How many orders?"
    answers = {q: ["SQL: SELECT count(*) FROM orders"] * 5}
    _, out = run(db, tmp_path, ["ask", q], "yes\n", answers)
    assert "orders.customer_id = customers.id" in out
    _, out = run(db, tmp_path, ["ask", q], "", answers)
    assert "orders.customer_id = customers.id" not in out  # decided once, not asked again


def test_a_missing_database_is_an_error(tmp_path: Path) -> None:
    out = io.StringIO()
    code = main(["--db", str(tmp_path / "none.sqlite"), "ask", "x"], model=Scripted({}),
                stdin=io.StringIO(""), stdout=out)  # fmt: skip
    assert code == 2
    assert "not found" in out.getvalue()


def test_session_commands_without_anything_to_act_on(shop: Path, tmp_path: Path) -> None:
    _, out = run(shop, tmp_path, [], ":remember\n:undo\nyes\n:help\n\n", {})
    assert "No answered read to keep." in out
    assert "Nothing to undo." in out
    assert "Commands:" in out


def test_the_model_seed_depends_on_the_prompt_and_the_candidate() -> None:
    from nl2sql.serve import seed_for

    assert seed_for("p", 1) == seed_for("p", 1)
    assert seed_for("p", 1) != seed_for("p", 2)
    assert seed_for("p", 1) != seed_for("q", 1)


def test_data_and_model_text_cannot_carry_control_characters(shop: Path, tmp_path: Path) -> None:
    q = "Show the odd value"
    odd = "SQL: SELECT 'x\x1b[2K\x1b[Ahidden' AS \"col\x9bumn\""
    _, out = run(shop, tmp_path, ["ask", q], "", {q: [odd] * 5})
    assert "\x1b" not in out
    assert "\x9b" not in out
    assert "\\x1b" in out  # shown escaped instead


def test_piped_input_never_confirms_a_write(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo to Paris"
    out = io.StringIO()
    main(["--db", str(shop), "--state", str(tmp_path / "state"), "ask", q],
         model=Scripted({q: MOVE}), stdin=io.StringIO("yes\n"), stdout=out,
         interactive=False)  # fmt: skip
    assert "only from a terminal" in out.getvalue()
    assert _city(shop) == "Lyon"


def test_end_of_input_or_a_loose_answer_does_not_apply_a_write(shop: Path, tmp_path: Path) -> None:
    q = "Move Bo to Paris"
    for keys in ("", "\n", "YES\n", "yes please\n"):
        run(shop, tmp_path, ["ask", q], keys, {q: MOVE})
        assert _city(shop) == "Lyon"


def test_a_read_with_warnings_is_not_kept_as_an_example(shop: Path, tmp_path: Path) -> None:
    q = "How many customers are in 'Rome'?"
    _, out = run(shop, tmp_path, [], f"{q}\n:remember\n:quit\n", {q: COUNT})
    assert "No answered read to keep." in out


def test_an_audit_failure_after_a_commit_is_reported_as_done(
    shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nl2sql.executor.audit import AuditLog

    real = AuditLog.record

    def record(self: AuditLog, **kwargs: object) -> object:
        if kwargs.get("outcome") in ("confirmed", "undone"):
            raise OSError("disk full")
        return real(self, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(AuditLog, "record", record)
    q = "Move Bo to Paris"
    code, out = run(shop, tmp_path, [], f"{q}\nyes\n:undo\nyes\n:quit\n", {q: MOVE})
    assert code == 0
    assert "Refused" not in out
    assert "Cannot undo" not in out
    assert "Done, with a warning" in out
    assert "Undone, with a warning" in out
    assert _city(shop) == "Lyon"
