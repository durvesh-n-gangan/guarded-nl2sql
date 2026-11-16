"""Deduplicate by meaning (PLAN.md §6: count distinct questions, not rows)."""

from nl2sql.data.dedupe import dedupe, question_key
from nl2sql.data.records import Example


def ex(i: str, db: str, q: str, sql: str, source: str = "spider") -> Example:
    return Example(
        id=i, source=source, db_id=db, db_path=f"x/{db}.sqlite", question=q,
        category="read", action="sql", target=sql,
    )  # fmt: skip


def test_same_sql_on_the_same_database_is_one_meaning() -> None:
    kept, dropped, stats = dedupe(
        [
            ex("a", "db1", "How many singers are there?", "SELECT count(*) FROM singer"),
            ex("b", "db1", "Count the singers.", "SELECT  count(*)  FROM singer"),
            ex("c", "db2", "How many singers are there?", "SELECT count(*) FROM singer"),
        ]
    )
    assert [e.id for e in kept] == ["a", "c"]
    assert dropped[0].id == "b"
    assert dropped[0].reason == "duplicate of a (same SQL on the same database)"
    assert stats["distinct_questions"] == 1


def test_templated_rows_differing_only_in_values_are_one_meaning() -> None:
    kept, dropped, _ = dedupe(
        [
            ex("g1", "g1", "Delete vendors in 'USA'.", "DELETE FROM v WHERE c = 'USA'", "gretel"),
            ex("g2", "g2", "Delete vendors in 'Peru'.", "DELETE FROM v WHERE c = 'Peru'", "gretel"),
            ex("g3", "g3", "Delete shops in 'Peru'.", "DELETE FROM s WHERE c = 'Peru'", "gretel"),
        ]
    )
    assert [e.id for e in kept] == ["g1", "g3"]
    assert dropped[0].reason.startswith("duplicate of g1 (same question pattern")


def test_near_identical_wording_with_the_same_sql_shape_on_one_database() -> None:
    kept, dropped, _ = dedupe(
        [
            ex("a", "db1", "List the names of all singers from France.",
               "SELECT name FROM singer WHERE country = 'France'"),
            ex("b", "db1", "List the names of all singers from France?",
               "SELECT name FROM singer WHERE country = 'France' ORDER BY name"),
            ex("c", "db1", "List the names of all singers from Spain.",
               "SELECT name FROM singer WHERE country = 'Spain'"),
        ]
    )  # fmt: skip
    assert [e.id for e in kept] == ["a", "c"]
    assert "near-identical" in dropped[0].reason


def test_question_key_masks_values() -> None:
    assert question_key("Delete vendors in 'USA' after 2020!") == "delete vendors in ? after ?"
    assert question_key('Name "X" from 3.5 rows') == "name ? from ? rows"
