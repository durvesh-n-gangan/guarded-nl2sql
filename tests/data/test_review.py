"""Agent review of training examples (PLAN.md §5 sample check; user's request 17 Nov).

All SQL here, the example's target and the reviewers' answers and probes alike, runs only
through the executor (run_read, scratch copies)."""

from pathlib import Path

from nl2sql.data.records import Example
from nl2sql.data.review import compare, probe, show


def ex(db: Path, q: str, target: str, cat: str = "read", kind: str | None = None) -> Example:
    action = {"read": "sql", "write": "sql"}.get(cat, cat)
    return Example(
        id="t-1", source="spider", db_id=db.stem, db_path=db.name, question=q,
        category=cat, action=action, target=target, write_kind=kind,  # type: ignore[arg-type]
    )  # fmt: skip


def test_show_gives_schema_rows_and_the_read_result(singer_db: Path) -> None:
    e = ex(singer_db, "Which singers are from France?",
           "SELECT name FROM singer WHERE country = 'France'")  # fmt: skip
    text = show(e, singer_db.parent)
    assert "CREATE TABLE" in text.upper()
    assert "Which singers are from France?" in text
    assert "SQL: SELECT name FROM singer" in text
    assert "Justin Brown" in text
    assert "Rose White" in text
    assert "2 row(s)" in text


def test_blind_show_hides_the_target_and_its_result(singer_db: Path) -> None:
    e = ex(singer_db, "Which singers are from France?",
           "SELECT name FROM singer WHERE country = 'Zzz'")  # fmt: skip
    text = show(e, singer_db.parent, blind=True)
    assert "Zzz" not in text
    assert "Target" not in text
    assert "Which singers are from France?" in text


def test_show_lists_the_rows_a_write_changes(singer_db: Path) -> None:
    e = ex(singer_db, "Remove singers older than 50.", "DELETE FROM singer WHERE age > 50",
           "write", "delete")  # fmt: skip
    text = show(e, singer_db.parent)
    assert "singer: 0 row(s) added, 1 row(s) removed" in text
    assert "Joe Sharp" in text


def test_probe_runs_reads_and_refuses_writes(singer_db: Path) -> None:
    assert "Timbaland" in probe(singer_db, "SELECT name FROM singer WHERE age < 33")
    out = probe(singer_db, "DELETE FROM singer")
    assert out.startswith("refused")
    assert "Joe Sharp" in probe(singer_db, "SELECT name FROM singer WHERE age > 50")  # unchanged


def test_compare_reads_by_result(singer_db: Path) -> None:
    e = ex(singer_db, "Which singers are from France?",
           "SELECT name FROM singer WHERE country = 'France'")  # fmt: skip
    root = singer_db.parent
    assert compare(e, root, "SQL: SELECT name FROM singer WHERE age < 45 AND age > 20 "
                            "AND country <> 'United States'").startswith("same")  # fmt: skip
    assert compare(e, root, "SQL: SELECT name FROM singer").startswith("different")
    assert compare(e, root, "CLARIFY: Which France?").startswith("different action")


def test_compare_writes_by_effect(singer_db: Path) -> None:
    e = ex(singer_db, "Remove singers older than 50.", "DELETE FROM singer WHERE age > 50",
           "write", "delete")  # fmt: skip
    root = singer_db.parent
    assert compare(e, root, "SQL: DELETE FROM singer WHERE name = 'Joe Sharp'").startswith("same")
    assert compare(e, root, "SQL: UPDATE singer SET age = 53 WHERE age > 50").startswith(
        "different resulting database"
    )
    assert compare(e, root, "SQL: DELETE FROM singer WHERE age > 40").startswith(
        "answer does not verify"  # Rose White (41) is in a concert: foreign key
    )
    assert compare(e, root, "SQL: DROP TABLE singer").startswith(("different", "answer"))


def test_compare_clarify_and_refuse_by_action(singer_db: Path) -> None:
    e = ex(singer_db, "Which singer is best?", "Best by age or by concerts?", "clarify")
    root = singer_db.parent
    assert compare(e, root, "CLARIFY: Best how?").startswith("same action")
    assert compare(e, root, "REFUSE: no data").startswith("different action")
    assert compare(e, root, "nonsense").startswith("answer not in the contract")
