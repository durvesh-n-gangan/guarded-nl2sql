"""SQL normaliser for training targets: one line, one style, string literals single-quoted."""

import pytest

from nl2sql.data.sqlnorm import NormaliseError, normalise, outer_ordered, skeleton

NAMES = frozenset({"singer", "name", "country", "age", "t", "a", "b"})


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT count(*) FROM singer;", "SELECT count(*) FROM singer"),
        (
            'SELECT name FROM singer WHERE country  =  "France"',
            "SELECT name FROM singer WHERE country = 'France'",
        ),
        ('SELECT "name" FROM singer', 'SELECT "name" FROM singer'),
        ("SELECT name AS n FROM singer ORDER BY n", "SELECT name AS n FROM singer ORDER BY n"),
        ("select name\nfrom singer\nwhere age > 30;", "select name from singer where age > 30"),
        ("SELECT T1.name FROM singer AS T1", "SELECT T1.name FROM singer AS T1"),
        ('SELECT T1."name" FROM singer AS T1', 'SELECT T1."name" FROM singer AS T1'),
        (
            "SELECT a FROM t WHERE a NOT IN (SELECT b FROM t) -- c",
            "SELECT a FROM t WHERE a NOT IN (SELECT b FROM t)",
        ),
        ("SELECT a FROM t WHERE a != 'x''y'", "SELECT a FROM t WHERE a != 'x''y'"),
        ("SELECT a ,  b FROM t WHERE a IN ( 1 , 2 )", "SELECT a, b FROM t WHERE a IN (1, 2)"),
        ("SELECT COUNT ( a ) FROM t", "SELECT COUNT(a) FROM t"),
        ("INSERT INTO t (a, b) VALUES (1, 2)", "INSERT INTO t (a, b) VALUES (1, 2)"),
        (
            "UPDATE singer SET country = \"Spain\" WHERE name = 'X'",
            "UPDATE singer SET country = 'Spain' WHERE name = 'X'",
        ),
    ],
)
def test_normalise(sql: str, expected: str) -> None:
    assert normalise(sql, NAMES) == expected


def test_a_double_quoted_alias_stays_an_identifier() -> None:
    assert normalise('SELECT count(*) AS "total" FROM singer', NAMES) == (
        'SELECT count(*) AS "total" FROM singer'
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT FROM WHERE",
        "SELECT 1; SELECT 2",
        "SELECT 'a\nb' FROM singer",
        "",
    ],
)
def test_unusable_sql_is_refused(sql: str) -> None:
    with pytest.raises(NormaliseError):
        normalise(sql, NAMES)


def test_skeleton_masks_literals_and_case() -> None:
    a = skeleton("SELECT name FROM singer WHERE country = 'France' AND age > 30")
    b = skeleton('select NAME from SINGER where country = "Spain" and age > 41', NAMES)
    assert a == b == "SELECT name FROM singer WHERE country = ? AND age > ?"
    assert skeleton("SELECT FROM WHERE") == "SELECT FROM WHERE"  # unparseable: raw, folded


@pytest.mark.parametrize(
    ("sql", "ordered"),
    [
        ("SELECT a FROM t ORDER BY a", True),
        ("SELECT a FROM t WHERE a IN (SELECT a FROM t ORDER BY a LIMIT 1)", False),
        ("SELECT a FROM t WHERE b = 'order by'", False),
        ("SELECT a FROM t UNION SELECT b FROM t ORDER BY 1", True),
        ("WITH x AS (SELECT a FROM t ORDER BY a) SELECT a FROM x", False),
        ("SELECT FROM WHERE", False),
    ],
)
def test_outer_ordered(sql: str, ordered: bool) -> None:
    assert outer_ordered(sql) is ordered
