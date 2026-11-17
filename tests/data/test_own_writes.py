"""Own write examples, statement first (PLAN.md §5; slice 3.4), with a scripted fake teacher."""

import json
from pathlib import Path

import pytest

from nl2sql.data.own_writes import (
    CATEGORIES,
    generate,
    parse_statements,
    sample_rows,
    verify_statement,
)
from nl2sql.data.records import Example, load_jsonl


class ScriptedTeacher:
    """Answers by prompt kind: proposals, questions, round trips."""

    def __init__(self, proposals: list[str], questions: dict[str, str], back: dict[str, str]):
        self.proposals = proposals
        self.questions = questions
        self.back = back
        self.calls: list[str] = []

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        self.calls.append(system.split("\n")[0])
        if "propose" in system:
            return "\n".join(self.proposals)
        if "user request" in system:
            sql = user.rsplit("SQL: ", 1)[1].strip()
            return self.questions.get(sql, "Do something.")
        question = user.rsplit("Request: ", 1)[1].strip()
        return self.back.get(question, "SQL: SELECT 1")


INSERT_SELECT = (
    "INSERT INTO stadium (stadium_id, name, capacity) "
    "SELECT 9, name, age FROM singer WHERE name = 'Joe Sharp'"
)
ADD_COLUMN = "ALTER TABLE singer ADD COLUMN genre TEXT"


def test_parse_statements_reads_sql_lines_only() -> None:
    text = "Here you go:\nSQL: DELETE FROM a WHERE x = 1;\nnote\nSQL:  UPDATE a SET y = 2\nSQL:"
    assert parse_statements(text) == ["DELETE FROM a WHERE x = 1;", "UPDATE a SET y = 2"]


def test_sample_rows_are_short_and_read_only(singer_db: Path) -> None:
    text = sample_rows(singer_db, per_table=2)
    assert "singer: (1, 'Joe Sharp', 'Netherlands', 52)" in text
    assert text.count("\n") < 20


def test_verify_statement_keeps_effective_writes_only(singer_db: Path) -> None:
    ok = verify_statement(singer_db, ADD_COLUMN)
    assert not isinstance(ok, str)
    assert ok.decision.kind == "schema"
    assert verify_statement(singer_db, "DELETE FROM singer WHERE age > 500") == "no change"
    assert verify_statement(singer_db, "SELECT * FROM singer") == "not a write"
    assert str(verify_statement(singer_db, "DROP TABLE nowhere")).startswith("gate")


def test_generate_keeps_only_round_tripped_grounded_examples(
    singer_db: Path, tmp_path: Path
) -> None:
    q_insert = "Add a stadium 9 named after singer Joe Sharp, with his age as its capacity."
    q_column = "Give singers a new text field called genre."
    teacher = ScriptedTeacher(
        proposals=[
            f"SQL: {INSERT_SELECT}",
            f"SQL: {ADD_COLUMN}",
            "SQL: DELETE FROM singer WHERE age > 500",  # no change: dropped
            "SQL: UPDATE singer SET age = 30 WHERE name = 'Rose White'",  # single table
        ],
        questions={
            INSERT_SELECT: q_insert,
            ADD_COLUMN: q_column,
            "UPDATE singer SET age = 30 WHERE name = 'Rose White'": "Make Rose younger.",
        },
        back={
            q_insert: f"SQL: {INSERT_SELECT}",
            q_column: "SQL: ALTER TABLE singer ADD COLUMN genre text",
        },
    )
    data_root = singer_db.parent
    out = tmp_path / "own.jsonl"
    stats = generate(
        teacher, [singer_db], data_root, out, target=10, categories=["multi_table"], rounds=1
    )
    kept = load_jsonl(out)
    assert [e.question for e in kept] == [q_insert]  # the ADD COLUMN is not a multi-table write
    first = kept[0]
    assert isinstance(first, Example)
    assert first.source == "own-write"
    assert first.write_kind == "insert"
    assert first.meta["round_trip"] is True
    assert first.meta["teacher_category"] == "multi_table"
    assert first.db_path == "concert_singer.sqlite"
    assert stats["dropped"]["no change"] == 1
    assert stats["dropped"]["structure not multi_table"] == 1  # one table only
    assert stats["dropped"]["kind not asked"] == 1
    lines = (tmp_path / "own_dropped.jsonl").read_text().splitlines()
    assert len([json.loads(line) for line in lines]) == 3


def test_round_trip_failure_drops_the_example(singer_db: Path, tmp_path: Path) -> None:
    q = "Give singers a new text field called genre."
    teacher = ScriptedTeacher(
        proposals=[f"SQL: {ADD_COLUMN}"],
        questions={ADD_COLUMN: q},
        back={q: "SQL: ALTER TABLE singer ADD COLUMN style TEXT"},
    )
    out = tmp_path / "own.jsonl"
    stats = generate(teacher, [singer_db], singer_db.parent, out, target=5,
                     categories=["schema"], rounds=1)  # fmt: skip
    assert load_jsonl(out) == []
    assert stats["dropped"]["round trip differs"] == 1


def test_generation_resumes_without_redoing_finished_work(singer_db: Path, tmp_path: Path) -> None:
    q = "Give singers a new text field called genre."

    def make() -> ScriptedTeacher:
        return ScriptedTeacher(
            proposals=[f"SQL: {ADD_COLUMN}"],
            questions={ADD_COLUMN: q},
            back={q: f"SQL: {ADD_COLUMN}"},
        )

    out = tmp_path / "own.jsonl"
    generate(make(), [singer_db], singer_db.parent, out, target=5, categories=["schema"], rounds=1)
    second = make()
    generate(second, [singer_db], singer_db.parent, out, target=5, categories=["schema"], rounds=1)
    assert second.calls == []  # that (database, category, round) was already done
    assert len(load_jsonl(out)) == 1


def test_every_category_names_the_write_kinds_it_aims_at() -> None:
    assert {"schema", "multi_table", "subquery"} <= set(CATEGORIES)
    for spec in CATEGORIES.values():
        assert spec.instruction
        assert spec.kinds <= {"insert", "update", "delete", "schema"}


@pytest.mark.parametrize("bad", ["SQL: SELECT 1", "nothing"])
def test_a_teacher_that_never_writes_produces_nothing(
    singer_db: Path, tmp_path: Path, bad: str
) -> None:
    teacher = ScriptedTeacher(proposals=[bad], questions={}, back={})
    out = tmp_path / "own.jsonl"
    generate(teacher, [singer_db], singer_db.parent, out, target=5, categories=["schema"], rounds=1)
    assert load_jsonl(out) == []


def test_round_trip_compares_column_types_by_affinity(singer_db: Path) -> None:
    from nl2sql.data.own_writes import affinity, same_effect

    a = verify_statement(singer_db, "ALTER TABLE singer ADD COLUMN score int")
    b = verify_statement(singer_db, "ALTER TABLE singer ADD COLUMN score INTEGER")
    c = verify_statement(singer_db, "ALTER TABLE singer ADD COLUMN score TEXT")
    assert not isinstance(a, str)
    assert not isinstance(b, str)
    assert not isinstance(c, str)
    assert same_effect(a.after, b.after)
    assert not same_effect(a.after, c.after)
    assert [affinity(t) for t in ("bigint", "varchar(9)", "double", "", "decimal")] == [
        "INTEGER",
        "TEXT",
        "REAL",
        "BLOB",
        "NUMERIC",
    ]


def test_structure_is_checked_not_claimed(singer_db: Path) -> None:
    from nl2sql.data.own_writes import structure_matches

    one = verify_statement(singer_db, "UPDATE singer SET age = 30 WHERE name = 'Rose White'")
    sub = verify_statement(
        singer_db, "UPDATE singer SET age = (SELECT min(age) FROM singer) WHERE name = 'Joe Sharp'"
    )
    two = verify_statement(singer_db, INSERT_SELECT)
    assert not isinstance(one, str)
    assert not isinstance(sub, str)
    assert not isinstance(two, str)
    assert structure_matches("plain", one)
    assert not structure_matches("multi_table", one)
    assert not structure_matches("subquery", one)
    assert structure_matches("subquery", sub)
    assert structure_matches("multi_table", two)


def test_a_torn_last_line_is_cut_on_resume(singer_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "own.jsonl"
    q = "Give singers a new text field called genre."
    teacher = ScriptedTeacher([f"SQL: {ADD_COLUMN}"], {ADD_COLUMN: q}, {q: f"SQL: {ADD_COLUMN}"})
    generate(teacher, [singer_db], singer_db.parent, out, target=5, categories=["schema"], rounds=1)
    with out.open("a") as f:
        f.write('{"id": "torn')
    stats = generate(teacher, [singer_db], singer_db.parent, out, target=5,
                     categories=["schema"], rounds=1)  # fmt: skip
    assert stats["kept"] == 1
    assert len(load_jsonl(out)) == 1


def test_insert_categories_ask_for_inserts_only_and_check_their_shape(singer_db: Path) -> None:
    from nl2sql.data.own_writes import INSERT_CATEGORIES, structure_matches

    assert set(INSERT_CATEGORIES) == {"insert_rows", "insert_select"}
    for name in INSERT_CATEGORIES:
        assert CATEGORIES[name].kinds == frozenset({"insert"})
    rows = verify_statement(singer_db, "INSERT INTO singer VALUES (5, 'Ana Lee', 'Peru', 30)")
    select = verify_statement(singer_db, INSERT_SELECT)
    assert not isinstance(rows, str)
    assert not isinstance(select, str)
    assert structure_matches("insert_rows", rows)
    assert not structure_matches("insert_select", rows)
    assert structure_matches("insert_select", select)
    assert not structure_matches("insert_rows", select)


def test_next_free_ids_are_given_for_integer_keys(singer_db: Path) -> None:
    from nl2sql.data.own_writes import next_free_ids

    text = next_free_ids(singer_db)
    assert "singer.singer_id: next free 5" in text
    assert "stadium.stadium_id: next free 3" in text
    assert "singer_in_concert" not in text  # composite key: no single next id


def test_insert_only_generation_keeps_inserts_and_tells_the_teacher_free_ids(
    singer_db: Path, tmp_path: Path
) -> None:
    insert = "INSERT INTO singer VALUES (5, 'Ana Lee', 'Peru', 30)"
    question = "Add singer 5, Ana Lee from Peru, aged 30."
    teacher = ScriptedTeacher(
        proposals=[f"SQL: {insert}", "SQL: UPDATE singer SET age = 1 WHERE name = 'Joe Sharp'"],
        questions={insert: question},
        back={question: f"SQL: {insert}"},
    )
    seen_users: list[str] = []
    original = teacher.chat

    def spy(system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        seen_users.append(user)
        return original(system, user, temperature=temperature, seed=seed)

    teacher.chat = spy  # type: ignore[method-assign]
    out = tmp_path / "ins.jsonl"
    stats = generate(teacher, [singer_db], singer_db.parent, out, target=4,
                     categories=["insert_rows"], rounds=1)  # fmt: skip
    kept = load_jsonl(out)
    assert [e.write_kind for e in kept] == ["insert"]
    assert stats["dropped"] == {"kind not asked": 1}
    assert any("Next free ids" in u for u in seen_users)


def test_generation_stops_at_its_time_limit(singer_db: Path, tmp_path: Path) -> None:
    teacher = ScriptedTeacher(proposals=[f"SQL: {ADD_COLUMN}"], questions={}, back={})
    out = tmp_path / "late.jsonl"
    stats = generate(teacher, [singer_db], singer_db.parent, out, target=5,
                     categories=["schema"], rounds=1, max_seconds=0)  # fmt: skip
    assert teacher.calls == []
    assert stats["stopped_at_time_limit"] is True
