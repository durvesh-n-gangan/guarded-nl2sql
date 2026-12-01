"""The product pipeline on MySQL (phase 7 slice 7.1): the same flow as on SQLite, through the
MySQL executor and its per-tier accounts; the model writes SQLite and each statement is
transpiled first."""

from collections.abc import Callable, Sequence
from pathlib import Path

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
