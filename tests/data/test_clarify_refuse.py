"""Clarify and refuse examples (PLAN.md §5; slice 3.5)."""

import json
import sqlite3
from pathlib import Path

from nl2sql.data.clarify_refuse import (
    duplicate_entity,
    missing_table,
    teacher_rewrites,
)
from nl2sql.data.records import Example, load_jsonl

from .conftest import build


def read_ex(db: Path, root: Path, q: str, sql: str, tables: tuple[str, ...]) -> Example:
    return Example(
        id=f"spider-{abs(hash(q)) % 10_000}", source="spider", db_id=db.stem,
        db_path=db.relative_to(root).as_posix(), question=q, category="read",
        action="sql", target=sql, used_tables=tables,
    )  # fmt: skip


def test_missing_table_builds_a_copy_without_it_and_refuses(
    singer_db: Path, tmp_path: Path
) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "What is the capacity of each stadium?",
                  "SELECT name, capacity FROM stadium", ("stadium",))  # fmt: skip
    out = missing_table(src, root, root / "built")
    assert isinstance(out, Example)
    assert out.category == "refuse"
    assert out.action == "refuse"
    assert "stadium" in out.target
    assert out.question == src.question
    variant = root / out.db_path
    con = sqlite3.connect(variant)
    names = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    con.close()
    assert "stadium" not in names
    assert {"singer", "concert"} <= names
    assert out.meta["removed_table"] == "stadium"
    assert out.meta["from"] == src.id
    with sqlite3.connect(singer_db) as original:  # the source database is never changed
        assert original.execute("select count(*) from stadium").fetchone() == (2,)


def test_missing_table_skips_questions_another_table_could_answer(tmp_path: Path) -> None:
    root = tmp_path
    db = build(root / "d.sqlite", [
        "create table staff (id integer primary key, name text, salary int)",
        "create table staff_archive (id integer primary key, name text, salary int)",
        "create table dept (id integer primary key, title text)",
    ])  # fmt: skip
    src = read_ex(db, root, "List staff salaries.", "SELECT name, salary FROM staff", ("staff",))
    out = missing_table(src, root, root / "built")
    assert not isinstance(out, Example)
    assert out.reason.startswith("another table looks similar")


def test_missing_table_needs_a_single_table_question(singer_db: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "Which singers sang in 2014?",
                  "SELECT s.name FROM singer s JOIN singer_in_concert c ON 1", ("singer", "x"))  # fmt: skip
    assert not isinstance(missing_table(src, root, root / "built"), Example)


def test_duplicate_entity_adds_a_second_match_and_clarifies(singer_db: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old is Rose White?",
                  "SELECT age FROM singer WHERE name = 'Rose White'", ("singer",))  # fmt: skip
    out = duplicate_entity(src, root, root / "built")
    assert isinstance(out, Example), out
    assert out.action == "clarify"
    assert "'Rose White'" in out.target
    con = sqlite3.connect(root / out.db_path)
    rows = con.execute("select age from singer where name = 'Rose White' order by age").fetchall()
    con.close()
    assert rows == [(41,), (42,)]  # two different people now match


def test_duplicate_entity_needs_an_equality_on_a_value_named_in_the_question(
    singer_db: Path,
) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old are French singers?",
                  "SELECT age FROM singer WHERE country = 'France'", ("singer",))  # fmt: skip
    assert not isinstance(duplicate_entity(src, root, root / "built"), Example)


class FakeTeacher:
    def __init__(self, rewrite: str, verdict: str) -> None:
        self.rewrite = rewrite
        self.verdict = verdict

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        return self.rewrite if "Reply with exactly two lines" in system else self.verdict


def test_teacher_rewrites_are_kept_only_when_the_contract_check_agrees(
    singer_db: Path, tmp_path: Path
) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old is the oldest singer?",
                  "SELECT max(age) FROM singer", ("singer",))  # fmt: skip
    good = FakeTeacher(
        "QUESTION: Which singer is the best?\nCLARIFY: Best by age, or by number of concerts?",
        "CLARIFY: Do you mean the oldest or the one with most concerts?",
    )
    out = tmp_path / "vague.jsonl"
    stats = teacher_rewrites(good, [src], root, out, kind="clarify", target=5)
    kept = load_jsonl(out)
    assert [e.question for e in kept] == ["Which singer is the best?"]
    assert kept[0].target == "Best by age, or by number of concerts?"
    assert kept[0].category == "clarify"
    assert stats["kept"] == 1

    disagree = FakeTeacher(
        "QUESTION: Which singer is the greatest?\nCLARIFY: Greatest how?",
        "SQL: SELECT max(age) FROM singer",
    )
    out2 = tmp_path / "vague2.jsonl"
    stats2 = teacher_rewrites(disagree, [src], root, out2, kind="clarify", target=5)
    assert load_jsonl(out2) == []
    assert stats2["dropped"] == {"check answered sql": 1}

    refuse = FakeTeacher(
        "QUESTION: Which singer has the most fans on social media?\nREFUSE: Fan counts are not stored.",
        "REFUSE: The database has no fan data.",
    )
    out3 = tmp_path / "outside.jsonl"
    teacher_rewrites(refuse, [src], root, out3, kind="refuse", target=5)
    assert load_jsonl(out3)[0].category == "refuse"


def test_teacher_rewrites_reject_malformed_or_unchanged_rewrites(
    singer_db: Path, tmp_path: Path
) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old is the oldest singer?",
                  "SELECT max(age) FROM singer", ("singer",))  # fmt: skip
    for rewrite, reason in [
        ("no lines here", "malformed rewrite"),
        ("QUESTION: How old is the oldest singer?\nCLARIFY: x", "rewrite too close to the source"),
    ]:
        out = tmp_path / f"{abs(hash(reason))}.jsonl"
        stats = teacher_rewrites(FakeTeacher(rewrite, "CLARIFY: x"), [src], root, out,
                                 kind="clarify", target=5)  # fmt: skip
        assert stats["dropped"] == {reason: 1}


def test_the_refusal_names_the_table_only_when_the_question_does(singer_db: Path) -> None:
    root = singer_db.parent
    named = read_ex(singer_db, root, "What is the capacity of each stadium?",
                    "SELECT name, capacity FROM stadium", ("stadium",))  # fmt: skip
    unnamed = read_ex(singer_db, root, "Which venues hold more than 5000 people?",
                      "SELECT name FROM stadium WHERE capacity > 5000", ("stadium",))  # fmt: skip
    a = missing_table(named, root, root / "built")
    b = missing_table(unnamed, root, root / "built")
    assert isinstance(a, Example)
    assert isinstance(b, Example)
    assert "stadium" in a.target
    assert "stadium" not in b.target


def test_count_star_on_a_linked_table_is_not_turned_into_a_refusal(singer_db: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How many concerts were there?",
                  "SELECT count(*) FROM concert", ("concert",))  # fmt: skip
    out = missing_table(src, root, root / "built")
    assert not isinstance(out, Example)
    assert out.reason.startswith("no columns to compare and linked tables")


class Probe:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def chat(self, system: str, user: str, *, temperature: float = 0.0, seed: int = 0) -> str:
        return self.reply


def test_the_probe_drops_a_question_another_table_can_still_answer(singer_db: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "What is the capacity of each stadium?",
                  "SELECT name, capacity FROM stadium", ("stadium",))  # fmt: skip
    still = missing_table(src, root, root / "built", probe=Probe("SQL: SELECT name FROM singer"))
    assert not isinstance(still, Example)
    assert still.reason.startswith("probe still answered")
    assert not (root / "built" / "variants" / f"refuse-missing-{src.id}.sqlite").exists()
    ok = missing_table(src, root, root / "built", probe=Probe("REFUSE: no stadium data"))
    assert isinstance(ok, Example)
    assert ok.meta["probed"] is True


def test_teacher_replies_must_be_clean_questions(singer_db: Path, tmp_path: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old is the oldest singer?",
                  "SELECT max(age) FROM singer", ("singer",))  # fmt: skip
    bad = FakeTeacher("QUESTION: Which singer is the best?\nCLARIFY: SELECT name FROM singer",
                      "CLARIFY: which?")  # fmt: skip
    out = tmp_path / "bad.jsonl"
    stats = teacher_rewrites(bad, [src], root, out, kind="clarify", target=5)
    assert stats["dropped"] == {"reply rejected": 1}


def test_a_clarify_reply_is_cut_to_its_first_question(singer_db: Path, tmp_path: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old is the oldest singer?",
                  "SELECT max(age) FROM singer", ("singer",))  # fmt: skip
    chatty = FakeTeacher(
        "QUESTION: Which singer is the best?\n"
        "CLARIFY: Best by age or by concerts? Options are: Alpha, Beta.",
        "CLARIFY: which?",
    )
    out = tmp_path / "cut.jsonl"
    teacher_rewrites(chatty, [src], root, out, kind="clarify", target=5)
    kept = load_jsonl(out)
    assert [e.target for e in kept] == ["Best by age or by concerts?"]
    assert kept[0].meta["prompt"] == "clarify-v2"


def test_dropped_rewrites_keep_the_teacher_text(singer_db: Path, tmp_path: Path) -> None:
    root = singer_db.parent
    src = read_ex(singer_db, root, "How old is the oldest singer?",
                  "SELECT max(age) FROM singer", ("singer",))  # fmt: skip
    teacher = FakeTeacher("QUESTION: Which singer is the greatest?\nCLARIFY: Greatest how?",
                          "SQL: SELECT max(age) FROM singer")  # fmt: skip
    out = tmp_path / "d.jsonl"
    teacher_rewrites(teacher, [src], root, out, kind="clarify", target=5)
    row = json.loads((tmp_path / "d_dropped.jsonl").read_text().splitlines()[0])
    assert row["detail"] == "Which singer is the greatest? || Greatest how?"


def test_old_named_refusals_are_reworded_to_claim_only_what_is_missing() -> None:
    from nl2sql.data.clarify_refuse import NAMED_TEMPLATES, reword_refusal

    old = [
        "This database has no table about catalogs, so it cannot answer that.",
        "There is no guests data in this database.",
        "The database does not store anything about student.",
    ]
    new = [reword_refusal(t) for t in old]
    assert new == [NAMED_TEMPLATES[i].format(thing=t) for i, t in
                   enumerate(("catalogs", "guests", "student"))]  # fmt: skip
    assert all("anything" not in t and "no table" not in t for t in new)
    generic = "This database does not store the information needed to answer that."
    assert reword_refusal(generic) == generic
