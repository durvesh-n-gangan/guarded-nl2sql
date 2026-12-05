"""The product pipeline on MySQL (phase 7 slice 7.1): the same flow as on SQLite, through the
MySQL executor and its per-tier accounts; the model writes SQLite and each statement is
transpiled first."""

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from nl2sql.pipeline import MysqlBackend, Pipeline

from .conftest import Connect


class Scripted:
    def __init__(self, answers: dict[str, Sequence[str]]) -> None:
        self.answers = answers
        self.prompts: list[str] = []

    def candidates(self, messages: list[dict[str, str]], n: int) -> list[str]:
        user = messages[-1]["content"]
        self.prompts.append(user)
        return list(self.answers[user.rsplit("Question: ", 1)[-1]])[:n]


def test_read_write_undo_and_value_matches_on_mysql(
    tmp_path: Path, env: dict[str, str], mysql_db: Callable[[str], str], as_tier: Connect
) -> None:
    database = mysql_db("shop")
    count, move = "How many customers are there?", "Move customer 1 to Porto"
    model = Scripted({count: ["SQL: SELECT count(*) FROM customers"] * 5,
                      move: ["SQL: UPDATE customers SET city = 'Porto' WHERE id = 1"] * 5})  # fmt: skip
    pipe = Pipeline(MysqlBackend(env, database), model, tmp_path / "state")  # self-test runs
    answer = pipe.ask(count)
    assert answer.kind == "answer"
    assert answer.rows
    assert int(str(answer.rows[0][0])) > 0
    write = pipe.ask(move)
    assert write.kind == "confirm"
    assert "in 1 row of customers where" in write.text
    assert "'Porto'" in model.prompts[-1]  # a stored city matched a word of the question
    before = _city(as_tier, database)
    assert write.write_id is not None
    pipe.confirm(write.write_id)
    assert _city(as_tier, database) == "Porto"
    pipe.undo()
    assert _city(as_tier, database) == before


def _city(as_tier: Connect, database: str) -> str:
    con = as_tier("read", database)  # the fixture closes it
    with con.cursor() as cur:
        cur.execute("select city from customers where id = 1")
        return str(cur.fetchone()[0])


def test_a_sampled_candidate_that_changes_nothing_does_not_ask_on_mysql(
    tmp_path: Path, env: dict[str, str], mysql_db: Callable[[str], str]
) -> None:
    """Slice 9.2: the MySQL backend marks an effect that changes nothing, so a sampled no-op
    no longer turns an agreed write into a question."""
    database = mysql_db("shop")
    move = "Move customer 1 to Porto"
    real = "SQL: UPDATE customers SET city = 'Porto' WHERE id = 1"
    noop = "SQL: UPDATE customers SET city = 'Porto' WHERE id = -1"
    backend = MysqlBackend(env, database)
    pipe = Pipeline(backend, Scripted({move: [real, real, noop, real, real]}), tmp_path / "s")
    assert pipe.ask(move).kind == "confirm"
    sql = noop.removeprefix("SQL: ")
    assert backend.effect(sql, backend.dry(sql)).changes_nothing
    sql = real.removeprefix("SQL: ")
    assert not backend.effect(sql, backend.dry(sql)).changes_nothing


def test_a_mysql_schema_preview_is_never_called_a_no_op(
    env: dict[str, str], mysql_db: Callable[[str], str]
) -> None:
    """Slice 9.2 review: the MySQL schema comparison is too coarse to say "nothing", so a
    schema candidate is always grouped (fail closed)."""
    backend = MysqlBackend(env, mysql_db("shop"))
    sql = "CREATE INDEX ix_city ON customers (city)"
    assert not backend.effect(sql, backend.dry(sql)).changes_nothing


def test_starting_the_mysql_backend_sweeps_stale_scratch_copies(
    env: dict[str, str], mysql_db: Callable[[str], str], as_tier: Connect,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    import nl2sql.executor.mysql_apply as mysql_apply

    backend = MysqlBackend(env, mysql_db("shop"))
    stale = "nl2sql_scratch_1000000000_0123456789ab"
    admin = as_tier("admin", "")
    with admin.cursor() as cur:
        cur.execute(f"create database `{stale}`")
    backend.self_test()
    with admin.cursor() as cur:
        cur.execute("select count(*) from information_schema.schemata where schema_name = %s",
                    (stale,))  # fmt: skip
        assert cur.fetchone()[0] == 0

    def broken(env: dict[str, str]) -> list[str]:
        raise RuntimeError("no admin account")

    monkeypatch.setattr(mysql_apply, "sweep_scratch", broken)
    with caplog.at_level("WARNING", logger="nl2sql.pipeline"):
        backend.self_test()  # a failed sweep does not stop the start
    assert "scratch sweep failed" in caplog.text
