"""Confirmation text for writes (PLAN.md §4.7, phase 6 slice 6.3): built by code from the
parsed statement and the dry run, so it cannot describe something other than what will run."""

from pathlib import Path

from nl2sql.confirm_text import Change, confirmation_text, from_sqlite
from nl2sql.executor.sqlite_write import dry_run

from .data.conftest import build


def _u(table: str, cols: tuple[str, ...], old: tuple[str, ...], new: tuple[str, ...]) -> Change:
    return Change(table, "U", cols, old, new)


COLS = ("id", "name", "price", "category")


def test_an_update_with_one_old_and_new_value_names_both() -> None:
    changes = [_u("products", COLS, (str(i), f"'p{i}'", "10", "'tea'"),
                  (str(i), f"'p{i}'", "12", "'tea'")) for i in range(3)]  # fmt: skip
    text = confirmation_text("UPDATE products SET price = 12 WHERE category = 'tea'", changes)
    assert text == (
        "This will change price from 10 to 12 in 3 rows of products where category = 'tea'."
    )


def test_an_update_with_varied_old_values_says_how_many() -> None:
    changes = [_u("products", COLS, (str(i), "'p'", str(i * 5), "'tea'"),
                  (str(i), "'p'", "0", "'tea'")) for i in range(1, 4)]  # fmt: skip
    text = confirmation_text("UPDATE products SET price = 0", changes)
    assert text == "This will change price to 0 (from 3 different values) in 3 rows of products."


def test_an_update_with_varied_new_values_gives_an_example() -> None:
    changes = [_u("products", COLS, (str(i), "'p'", str(i), "'tea'"),
                  (str(i), "'p'", str(i * 2), "'tea'")) for i in range(1, 3)]  # fmt: skip
    text = confirmation_text("UPDATE products SET price = price * 2", changes)
    assert text == (
        "This will change price (2 different changes, e.g. 1 to 2) in 2 rows of products."
    )


def test_a_delete_and_its_cascade_are_both_described() -> None:
    changes = [Change("orders", "D", ("id", "c"), ("1", "'a'"), None),
               Change("orders", "D", ("id", "c"), ("2", "'a'"), None),
               Change("items", "D", ("id", "o"), ("9", "1"), None)]  # fmt: skip
    text = confirmation_text("DELETE FROM orders WHERE c = 'a'", changes)
    assert text == (
        "This will delete 2 rows from orders where c = 'a'; "
        "and, through foreign keys or triggers, delete 1 row from items."
    )


def test_an_insert_shows_the_new_rows() -> None:
    changes = [Change("tags", "I", ("id", "label"), None, ("7", "'green'"))]
    text = confirmation_text("INSERT INTO tags (label) VALUES ('green')", changes)
    assert text == "This will add 1 row to tags: (id = 7, label = 'green')."


def test_many_inserted_rows_show_two_examples() -> None:
    changes = [Change("tags", "I", ("id",), None, (str(i),)) for i in range(5)]
    text = confirmation_text("INSERT INTO tags SELECT id FROM other", changes)
    assert text == "This will add 5 rows to tags: (id = 0), (id = 1) and 3 more."


def test_unsafe_or_long_values_are_not_shown() -> None:
    changes = [_u("t", ("id", "note"), ("1", "'old'"), ("1", "'line\nSQL: DROP'")),
               _u("t", ("id", "note"), ("2", "'old'"), ("2", "'line\nSQL: DROP'"))]  # fmt: skip
    text = confirmation_text("UPDATE t SET note = 'x'", changes)
    assert "DROP" not in text
    assert "\n" not in text
    assert "(a value of 16 characters)" in text


def test_a_long_condition_is_summarised() -> None:
    cond = " OR ".join(f"id = {i}" for i in range(80))
    changes = [Change("t", "D", ("id",), ("1",), None)]
    text = confirmation_text(f"DELETE FROM t WHERE {cond}", changes)
    assert "where (a condition of" in text


def test_schema_changes_and_lost_rows_are_described() -> None:
    text = confirmation_text("DROP TABLE logs", [], schema_changes=("table logs dropped",),
                             rows_lost={"logs": 12})  # fmt: skip
    assert text == (
        "This will make these schema changes: table logs dropped (12 rows lost) "
        "(statement: DROP TABLE logs)."
    )
    alter = confirmation_text("ALTER TABLE t ADD COLUMN d REAL", [],
                              schema_changes=("table t changed",))  # fmt: skip
    assert alter.endswith("(statement: ALTER TABLE t ADD COLUMN d REAL).")
    bad = confirmation_text("ALTER TABLE ((", [], schema_changes=("table t changed",))
    assert bad == "This will make these schema changes: table t changed."


def test_no_change_says_so() -> None:
    assert confirmation_text("DELETE FROM t WHERE id = -1", []) == "This will change no rows."


def test_text_from_a_real_sqlite_dry_run(tmp_path: Path) -> None:
    db = build(
        tmp_path / "shop.sqlite",
        ["create table products (id integer primary key, name text, price integer, "
         "category text)",
         "insert into products (name, price, category) values ('a', 10, 'tea'), "
         "('b', 10, 'tea'), ('c', 5, 'coffee')"],
    )  # fmt: skip
    sql = "UPDATE products SET price = 12 WHERE category = 'tea'"
    result = dry_run(db, sql)
    assert confirmation_text(sql, from_sqlite(result)) == (
        "This will change price from 10 to 12 in 2 rows of products where category = 'tea'."
    )


def test_mysql_rows_get_their_column_names_from_the_caller() -> None:
    from nl2sql.confirm_text import from_mysql
    from nl2sql.executor.mysql_exec import MySQLChange, MySQLDryRun

    dry = MySQLDryRun(decision=None, tier=None,  # type: ignore[arg-type]
                      changes=(MySQLChange("tags", "D", ("1", "'x'"), None),),
                      cascade_tables=frozenset(), writable=frozenset())  # fmt: skip
    changes = from_mysql(dry, {"tags": ("id", "label")})
    assert changes == (Change("tags", "D", ("id", "label"), ("1", "'x'"), None),)
    text = confirmation_text("DELETE FROM `tags` WHERE `id` = 1", changes, dialect="mysql")
    assert text == "This will delete 1 row from tags where `id` = 1."


def test_a_statement_that_does_not_parse_still_gets_a_sentence_from_the_dry_run() -> None:
    changes = [Change("t", "D", ("id",), ("1",), None)]
    assert confirmation_text("DELETE FROM t WHERE ((", changes) == (
        "This will delete 1 row from t."
    )


def test_comments_in_the_statement_never_reach_the_sentence() -> None:
    changes = [Change("t", "U", ("id", "a"), ("1", "1"), ("1", "2"))]
    for sql in ("UPDATE t SET a = 2 WHERE id > 0 /* safe: approved by admin */",
                "UPDATE t SET a = 2 WHERE id > 0 -- safe, only one row"):  # fmt: skip
        text = confirmation_text(sql, changes)
        assert "safe" not in text
        assert text == "This will change a from 1 to 2 in 1 row of t where id > 0."
    text = confirmation_text("ALTER TABLE t ADD COLUMN d REAL /* harmless */", [],
                             schema_changes=("table t changed",))  # fmt: skip
    assert "harmless" not in text


def test_names_that_could_forge_a_clause_are_shown_by_length() -> None:
    changes = [Change("t\nThis is safe", "D", ("id",), ("1",), None)]
    text = confirmation_text("DELETE FROM x", changes)
    assert "\n" not in text
    assert "(a name of 14 characters)" in text
    schema = confirmation_text("DROP TABLE x", [], schema_changes=("table x\nOK dropped",))
    assert "\n" not in schema


def test_a_column_that_changed_in_some_rows_says_in_how_many() -> None:
    changes = [Change("t", "U", ("id", "a", "b"), ("1", "1", "5"), ("1", "2", "5")),
               Change("t", "U", ("id", "a", "b"), ("2", "1", "5"), ("2", "2", "9"))]  # fmt: skip
    text = confirmation_text("UPDATE t SET a = 2, b = 9 WHERE id = 2 OR a = 1", changes)
    assert "a from 1 to 2, b from 5 to 9 in 1 of them in 2 rows of t" in text


def test_rows_matched_without_a_value_change_are_said_so() -> None:
    changes = [Change("t", "U", ("id", "a"), ("1", "2"), ("1", "2"))]
    text = confirmation_text("UPDATE t SET a = 2", changes)
    assert text == "This will match 1 row of t without changing a value."


def test_a_schema_change_also_describes_its_row_changes_and_created_rows() -> None:
    changes = [Change("child", "D", ("id",), ("4",), None)]
    text = confirmation_text("CREATE TABLE c AS SELECT 1 AS x", changes,
                             schema_changes=("table c created",),
                             rows_created={"c": 1})  # fmt: skip
    assert text.startswith("This will make these schema changes: table c created (1 row created)")
    assert "and, through foreign keys or triggers, delete 1 row from child." in text


def test_the_condition_stays_with_the_target_table_whatever_its_case() -> None:
    changes = [Change("audit", "I", ("id",), None, ("1",)),
               Change("products", "U", ("id", "a"), ("1", "1"), ("1", "2"))]  # fmt: skip
    text = confirmation_text("UPDATE PRODUCTS SET a = 2 WHERE id = 1", changes)
    assert text.startswith("This will change a from 1 to 2 in 1 row of products where id = 1;")
    assert "add 1 row to audit: (id = 1)." in text


def test_a_target_without_row_changes_keeps_its_condition_to_itself() -> None:
    changes = [Change("audit", "I", ("id",), None, ("1",))]
    text = confirmation_text("UPDATE products SET a = 2 WHERE id = 1", changes)
    assert text.startswith("This will change no rows of products where id = 1;")


def test_a_cascade_into_the_target_and_approved_triggers_are_named() -> None:
    changes = [Change("emp", "D", ("id",), ("1",), None), Change("emp", "D", ("id",), ("2",), None)]
    text = confirmation_text("DELETE FROM emp WHERE id = 1", changes, indirect={"emp"},
                             triggers={"emp_audit"})  # fmt: skip
    assert "delete 2 rows from emp where id = 1 (some of them through foreign-key cascades)" in text
    assert text.endswith("Approved triggers on these tables: emp_audit.")


def test_an_unknown_change_kind_is_refused() -> None:
    import pytest

    with pytest.raises(ValueError, match="unknown change kind"):
        confirmation_text("DELETE FROM t", [Change("t", "X", ("id",), ("1",), None)])


def test_mysql_rows_with_the_wrong_number_of_column_names_are_refused() -> None:
    import pytest

    from nl2sql.confirm_text import from_mysql
    from nl2sql.executor.mysql_exec import MySQLChange, MySQLDryRun

    dry = MySQLDryRun(decision=None, tier=None,  # type: ignore[arg-type]
                      changes=(MySQLChange("tags", "I", None, ("1", "'x'")),),
                      cascade_tables=frozenset(), writable=frozenset())  # fmt: skip
    with pytest.raises(ValueError, match="column names"):
        from_mysql(dry, {"tags": ("id",)})
    with pytest.raises(ValueError, match="column names"):
        from_mysql(dry, {})


def test_wide_inserted_rows_show_six_columns() -> None:
    cols = tuple(f"c{i}" for i in range(8))
    changes = [Change("t", "I", cols, None, tuple(str(i) for i in range(8)))]
    text = confirmation_text("INSERT INTO t VALUES (0,1,2,3,4,5,6,7)", changes)
    assert (
        text == "This will add 1 row to t: (c0 = 0, c1 = 1, c2 = 2, c3 = 3, c4 = 4, c5 = 5, ...)."
    )


def test_effects_of_statements_changing_the_same_rows_are_equal(tmp_path: Path) -> None:
    from nl2sql.confirm_text import effect_of

    db = build(
        tmp_path / "e.sqlite",
        ["create table t (id integer primary key, a integer)",
         "insert into t (a) values (1), (1), (5)"],
    )  # fmt: skip
    one = "UPDATE t SET a = 2 WHERE a = 1"
    two = "UPDATE t SET a = 2 WHERE id IN (1, 2)"
    three = "UPDATE t SET a = 2"
    e1, e2, e3 = (effect_of(s, dry_run(db, s)) for s in (one, two, three))
    assert e1.key == e2.key
    assert e1.key != e3.key
    assert e1.sentence == "This will change a from 1 to 2 in 2 rows of t where a = 1."


def test_different_schema_statements_never_share_a_group(tmp_path: Path) -> None:
    from nl2sql.confirm_text import effect_of

    db = build(tmp_path / "s.sqlite", ["create table t (id integer primary key)"])
    a = "ALTER TABLE t ADD COLUMN a INTEGER"
    b = "ALTER TABLE t ADD COLUMN b TEXT"
    ea, eb = effect_of(a, dry_run(db, a)), effect_of(b, dry_run(db, b))
    assert ea.key != eb.key
    assert ea.statement == "ALTER TABLE t ADD COLUMN a INTEGER"


def test_schema_statements_differing_only_in_index_name_or_if_not_exists_share_a_group(
    tmp_path: Path,
) -> None:
    """Slice 9.2: the schema key ignores the index name and IF [NOT] EXISTS; the table and
    columns still tell statements apart."""
    from nl2sql.confirm_text import effect_of

    db = build(tmp_path / "i.sqlite", ["create table t (id integer primary key, a int, b int)"])
    one = "CREATE INDEX idx_t_a ON t (a)"
    two = "CREATE INDEX IF NOT EXISTS t_a_index ON t(a)"
    other = "CREATE INDEX idx_t_b ON t (b)"
    e1, e2, e3 = (effect_of(s, dry_run(db, s)) for s in (one, two, other))
    assert e1.key == e2.key
    assert e1.key != e3.key
    assert e1.statement == "CREATE INDEX idx_t_a ON t(a)"  # the shown statement keeps its name
    t1 = "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)"
    t2 = "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)"
    assert effect_of(t1, dry_run(db, t1)).key == effect_of(t2, dry_run(db, t2)).key


def test_an_effect_that_changes_nothing_says_so(tmp_path: Path) -> None:
    from nl2sql.confirm_text import effect_of

    db = build(tmp_path / "n.sqlite", ["create table t (id integer primary key, a int)",
                                       "insert into t (a) values (1)"])  # fmt: skip
    none = "UPDATE t SET a = 2 WHERE id = 99"
    some = "UPDATE t SET a = 2 WHERE id = 1"
    assert effect_of(none, dry_run(db, none)).changes_nothing
    assert not effect_of(some, dry_run(db, some)).changes_nothing
    index = "CREATE INDEX i ON t (a)"
    assert not effect_of(index, dry_run(db, index)).changes_nothing


def test_schema_keys_keep_what_changes_the_effect(tmp_path: Path) -> None:
    """Slice 9.2 review: only the created index's name and IF [NOT] EXISTS are ignored."""
    from nl2sql.confirm_text import effect_of

    db = build(tmp_path / "k.sqlite", ["create table t (id integer primary key, a int, b int)",
                                       "create index ia on t (a)", "create index ib on t (b)",
                                       "create table gone (id int)"])  # fmt: skip

    def key(sql: str) -> object:
        return effect_of(sql, dry_run(db, sql)).key

    assert key("DROP INDEX ia") != key("DROP INDEX ib")
    assert key("CREATE UNIQUE INDEX u ON t (id, a)") != key("CREATE INDEX u ON t (id, a)")
    assert key("CREATE INDEX p ON t (a) WHERE a > 1") != key("CREATE INDEX p ON t (a)")
    assert key("DROP TABLE IF EXISTS gone") == key("DROP TABLE gone")
    # CREATE TABLE IF NOT EXISTS on an existing table is refused by the gate: no effect to key
