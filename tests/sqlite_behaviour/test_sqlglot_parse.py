"""sqlglot (SQLite dialect) facts the gate depends on (PLAN.md §4.3, §4.5 "Gate detail").

Replaces section 6 of spikes/sqlite_tests.py. Pinned to sqlglot 30.31.0; if an upgrade
changes any of these, the gate's design must be re-checked.
"""

from importlib.metadata import version

import pytest
import sqlglot
from sqlglot import exp

WRITE_NODES: tuple[type[exp.Expr], ...] = (
    exp.Delete,
    exp.Update,
    exp.Insert,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Pragma,
    exp.Attach,
)


def parse(sql: str) -> list[exp.Expr]:
    return [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]


def kinds(sql: str) -> list[str]:
    return [type(s).__name__ for s in parse(sql)]


def write_nodes(sql: str) -> set[str]:
    return {type(n).__name__ for s in parse(sql) for n in s.walk() if isinstance(n, WRITE_NODES)}


def functions(sql: str) -> set[str]:
    names: set[str] = set()
    for s in parse(sql):
        for f in s.find_all(exp.Func):
            names.add(f.name if isinstance(f, exp.Anonymous) else f.sql_name())
    return {n.lower() for n in names}


def test_sqlglot_version_is_the_pinned_one() -> None:
    assert version("sqlglot") == "30.31.0"


def test_delete_hidden_in_a_cte_is_found_by_walking_the_tree() -> None:
    sql = "with d as (delete from users returning *) select * from d"
    assert kinds(sql) == ["Select"]  # the top node alone would say "read"
    assert write_nodes(sql) == {"Delete"}


def test_with_prefixed_delete_is_a_delete_at_the_top() -> None:
    sql = (
        "with x as (select id from users where age>25) "
        "delete from users where id in (select id from x)"
    )
    assert kinds(sql) == ["Delete"]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select 1; drop table users", ["Select", "Drop"]),
        ("select * from users; ", ["Select"]),
        ("SELECT * FROM users WHERE id=1 -- ; drop", ["Select"]),
    ],
)
def test_statement_count(sql: str, expected: list[str]) -> None:
    assert kinds(sql) == expected


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("update users set age=1", "Update"),
        ("delete from users", "Delete"),
        ("insert into users select * from users", "Insert"),
        ("insert into users values (9,'z',1) returning *", "Insert"),
        ("pragma writable_schema=1", "Pragma"),
        ("attach database 'x' as e", "Attach"),
    ],
)
def test_modelled_statement_types(sql: str, expected: str) -> None:
    assert kinds(sql) == [expected]


@pytest.mark.parametrize(
    "sql",
    [
        "create trigger tr after insert on users begin delete from orders; end",
        "replace into users values(1,'x',1)",
        "vacuum into 'copy.db'",
    ],
)
def test_unmodelled_statements_fall_back_to_a_generic_command_node(sql: str) -> None:
    # The gate must reject Command nodes outright.
    assert kinds(sql)[0] == "Command"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select load_extension('x')", {"load_extension"}),
        ("select * from pragma_table_info('users')", {"pragma_table_info"}),
    ],
)
def test_dangerous_calls_surface_as_functions_for_the_allow_list(
    sql: str, expected: set[str]
) -> None:
    assert functions(sql) == expected
