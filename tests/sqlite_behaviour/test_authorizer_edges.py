"""Authorizer edge cases found by the slice 0.2 security review, probed on SQLite 3.53.1.

Each test pins what the engine actually does, so the phase-2 executor and gate are built
against measured behaviour. "Gap" in a test name means the engine alone does not stop the
statement and the executor or gate must.
"""

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from .conftest import build

READ = frozenset({sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION})
Seen = list[tuple[int, str | None, str | None, str | None, str | None]]
Hook = Callable[[sqlite3.Connection], None]


@pytest.fixture
def edge_db(tmp_path: Path) -> Path:
    return build(
        tmp_path / "edge.db",
        """
        create table t(id integer primary key, name text unique, v int);
        insert into t values (1,'a',1),(2,'b',2);
        create table p(id integer primary key);
        create table c(
            id integer primary key,
            pid int references p(id) on delete cascade,
            q int references p(id) on delete set null);
        insert into p values (1),(2);
        insert into c values (1,1,2);
        create view vw as select hex(name) as h from t;
        """,
    )


def run(
    db: Path,
    allowed: frozenset[int],
    sql: str,
    *,
    main_only: bool = False,
    foreign_keys: bool = False,
    before: Hook | None = None,
) -> tuple[str, Seen, bool]:
    """Run `sql` with the authorizer installed after the executor's own BEGIN.

    Returns (error text or "", actions seen, whether a transaction was still open).
    """
    seen: Seen = []

    def auth(
        action: int, arg1: str | None, arg2: str | None, dbname: str | None, trig: str | None
    ) -> int:
        seen.append((action, arg1, arg2, dbname, trig))
        if action not in allowed:
            return sqlite3.SQLITE_DENY
        if main_only and dbname not in (None, "main"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    con = sqlite3.connect(db, isolation_level=None)
    try:
        if foreign_keys:
            con.execute("pragma foreign_keys=on")
        if before is not None:
            before(con)
        con.execute("begin")
        con.set_authorizer(auth)
        error = ""
        try:
            con.execute(sql)
        except sqlite3.DatabaseError as exc:
            error = str(exc)
        con.set_authorizer(None)
        still_open = con.in_transaction
        if still_open:
            con.execute("rollback")
    finally:
        con.close()
    return error, seen, still_open


def rows(db: Path, sql: str) -> list[tuple[object, ...]]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# --- transaction control inside the executor's transaction ------------------------------


def test_gap_user_commit_ends_the_dry_run_transaction_if_transaction_is_authorized(
    edge_db: Path,
) -> None:
    error, _, still_open = run(edge_db, READ | {sqlite3.SQLITE_TRANSACTION}, "commit")
    assert error == ""
    assert still_open is False  # the executor's rollback would now have nothing to undo


@pytest.mark.parametrize(
    ("sql", "action", "arg1"),
    [
        ("commit", sqlite3.SQLITE_TRANSACTION, "COMMIT"),
        ("savepoint s1", sqlite3.SQLITE_SAVEPOINT, "BEGIN"),
        ("release s1", sqlite3.SQLITE_SAVEPOINT, "RELEASE"),
    ],
)
def test_transaction_control_is_denied_when_not_authorized(
    edge_db: Path, sql: str, action: int, arg1: str
) -> None:
    error, seen, still_open = run(edge_db, READ | {sqlite3.SQLITE_DELETE}, sql)
    assert error == "not authorized"
    assert seen[0][:2] == (action, arg1)
    assert still_open is True


# --- the temp schema holding the dry-run loggers -----------------------------------------


def _install_logger(con: sqlite3.Connection) -> None:
    con.execute("create temp table _chg(x)")
    con.execute(
        "create temp trigger _d after delete on main.t begin insert into _chg values(1); end"
    )


def test_gap_a_plain_delete_tier_lets_user_sql_empty_the_change_log(edge_db: Path) -> None:
    error, seen, _ = run(
        edge_db, READ | {sqlite3.SQLITE_DELETE}, "delete from temp._chg", before=_install_logger
    )
    assert error == ""
    assert seen[0] == (sqlite3.SQLITE_DELETE, "_chg", None, "temp", None)


def test_main_only_policy_denies_user_writes_to_temp(edge_db: Path) -> None:
    error, _, _ = run(
        edge_db,
        READ | {sqlite3.SQLITE_DELETE},
        "delete from temp._chg",
        main_only=True,
        before=_install_logger,
    )
    assert error == "not authorized"


def test_logger_writes_are_attributed_to_the_logger_trigger_in_temp(edge_db: Path) -> None:
    # A blanket main-only policy also blocks the executor's own logger, so the real policy
    # must allow temp writes only when the trigger name is one of the executor's loggers.
    error, seen, _ = run(
        edge_db,
        READ | {sqlite3.SQLITE_DELETE},
        "delete from t where id=1",
        main_only=True,
        before=_install_logger,
    )
    assert error == "not authorized"
    assert (sqlite3.SQLITE_INSERT, "_chg", None, "temp", "_d") in seen


def test_dropping_a_logger_trigger_is_its_own_denied_action(edge_db: Path) -> None:
    error, seen, _ = run(
        edge_db, READ | {sqlite3.SQLITE_DELETE}, "drop trigger temp._d", before=_install_logger
    )
    assert error == "not authorized"
    assert seen[0][0] == sqlite3.SQLITE_DROP_TEMP_TRIGGER


# --- conflict resolution and foreign keys ---------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "insert or replace into t(id,name,v) values (9,'a',5)",
        "replace into t(id,name,v) values (1,'z',5)",
    ],
)
def test_gap_replace_deletes_rows_without_a_delete_authorization(edge_db: Path, sql: str) -> None:
    error, seen, _ = run(edge_db, READ | {sqlite3.SQLITE_INSERT}, sql)
    assert error == ""
    assert sqlite3.SQLITE_DELETE not in {s[0] for s in seen}


def test_upsert_update_branch_is_seen_and_denied_on_the_insert_tier(edge_db: Path) -> None:
    error, seen, _ = run(
        edge_db,
        READ | {sqlite3.SQLITE_INSERT},
        "insert into t(name,v) values ('a',7) on conflict(name) do update set v=excluded.v",
    )
    assert error == "not authorized"
    assert (sqlite3.SQLITE_UPDATE, "t", "v", "main", None) in seen


def test_foreign_key_cascade_and_set_null_reach_the_authorizer(edge_db: Path) -> None:
    error, seen, _ = run(
        edge_db, READ | {sqlite3.SQLITE_DELETE}, "delete from p where id=1", foreign_keys=True
    )
    assert error == "not authorized"  # the SET NULL update on c.q is not in the delete tier
    actions = {(s[0], s[1]) for s in seen}
    assert (sqlite3.SQLITE_UPDATE, "c") in actions
    assert (sqlite3.SQLITE_DELETE, "c") in actions
    assert rows(edge_db, "select * from c") == [(1, 1, 2)]


# --- VACUUM INTO -------------------------------------------------------------------------


def test_gap_vacuum_into_writes_a_file_from_a_readonly_connection(
    edge_db: Path, tmp_path: Path
) -> None:
    out = tmp_path / "copy.db"
    ro = sqlite3.connect(f"file:{edge_db}?mode=ro", uri=True)
    try:
        ro.execute(f"vacuum into '{out}'")
    finally:
        ro.close()
    assert out.exists()


def test_vacuum_cannot_run_inside_the_executors_transaction(edge_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "copy2.db"
    error, _, _ = run(edge_db, READ | {sqlite3.SQLITE_ATTACH}, f"vacuum into '{out}'")
    assert error == "cannot VACUUM from within a transaction"
    assert not out.exists()


def test_read_authorizer_stops_vacuum_into_as_an_attach(edge_db: Path, tmp_path: Path) -> None:
    out = tmp_path / "copy3.db"
    seen: list[int] = []

    def auth(
        action: int, arg1: str | None, arg2: str | None, dbn: str | None, trig: str | None
    ) -> int:
        seen.append(action)
        return sqlite3.SQLITE_OK if action in READ else sqlite3.SQLITE_DENY

    con = sqlite3.connect(edge_db, isolation_level=None)  # autocommit: no open transaction
    try:
        con.set_authorizer(auth)
        with pytest.raises(sqlite3.DatabaseError, match="denied|not authorized"):
            con.execute(f"vacuum into '{out}'")
    finally:
        con.close()
    assert seen[0] == sqlite3.SQLITE_ATTACH
    assert not out.exists()


# --- views and table-valued functions ------------------------------------------------------


def test_function_inside_a_view_is_checked_and_attributed_to_the_view(edge_db: Path) -> None:
    error, seen, _ = run(
        edge_db, frozenset({sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT}), "select * from vw"
    )
    assert "not authorized to use function: hex" in error
    assert (sqlite3.SQLITE_FUNCTION, None, "hex", None, "vw") in seen


def test_gap_table_valued_json_each_is_seen_only_as_table_reads(edge_db: Path) -> None:
    # The function allow-list never sees json_each, so the gate must allow-list tables.
    error, seen, _ = run(edge_db, READ, "select * from json_each('[1,2]')")
    assert error == ""
    assert {s[0] for s in seen} <= {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ}
    assert any(s[1] == "json_each" for s in seen)


def test_pragma_table_valued_function_is_seen_as_a_pragma(edge_db: Path) -> None:
    error, seen, _ = run(edge_db, READ, "select * from pragma_table_info('t')")
    assert error == "not authorized"
    assert (sqlite3.SQLITE_PRAGMA, "table_info", "t", None, None) in seen


# --- engine defaults ------------------------------------------------------------------------


def test_engine_refuses_direct_writes_to_sqlite_master(edge_db: Path) -> None:
    error, _, _ = run(edge_db, READ | {sqlite3.SQLITE_UPDATE}, "update sqlite_master set sql='x'")
    assert "may not be modified" in error


def test_load_extension_is_refused_without_any_authorizer(edge_db: Path) -> None:
    con = sqlite3.connect(edge_db)
    try:
        with pytest.raises(sqlite3.OperationalError, match="not authorized"):
            con.execute("select load_extension('x')")
    finally:
        con.close()


def test_engine_defaults_the_executor_must_know(edge_db: Path) -> None:
    con = sqlite3.connect(edge_db)
    try:
        assert con.execute("pragma recursive_triggers").fetchone() == (0,)
        # trusted_schema is ON by default: the executor should switch it off.
        assert con.execute("pragma trusted_schema").fetchone() == (1,)
    finally:
        con.close()


def test_gap_natural_join_reports_no_read_at_all(edge_db: Path) -> None:
    # Slice 2.2 review: the authorizer is never told that `t` is read, so it cannot limit a
    # NATURAL JOIN (JOIN ... USING behaves the same). The gate rejects both.
    error, seen, _ = run(
        edge_db, READ, "select count(*) from t natural join (select 'a' as name) b"
    )
    assert error == ""
    assert not any(s[0] == sqlite3.SQLITE_READ and s[1] == "t" for s in seen)


def test_inside_a_cte_body_the_trigger_slot_holds_the_cte_name(edge_db: Path) -> None:
    error, seen, _ = run(edge_db, READ, "with c as (select v from t) select count(*) from c")
    assert error == ""
    assert (sqlite3.SQLITE_READ, "t", "v", "main", "c") in seen
