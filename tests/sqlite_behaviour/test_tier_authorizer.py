"""Per-tier SQLite authorizer: each write tier can do its own operation and nothing more.

Replaces spikes/auth2.py. Facts from build_questions.md §18 ("Authorizer tiers") and
PLAN.md §4.5 ("Engine-level allow-list").
"""

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

S = sqlite3
BASE = frozenset({S.SQLITE_READ, S.SQLITE_SELECT, S.SQLITE_FUNCTION, S.SQLITE_TRANSACTION})
INSERT_TIER = BASE | {S.SQLITE_INSERT}
DELETE_TIER = BASE | {S.SQLITE_DELETE}
UPDATE_TIER = BASE | {S.SQLITE_UPDATE}
ROW_WRITES = frozenset({S.SQLITE_INSERT, S.SQLITE_DELETE, S.SQLITE_UPDATE})

Seen = list[tuple[int, str | None, str | None]]


def tier_authorizer(
    allowed: frozenset[int], seen: Seen
) -> Callable[[int, str | None, str | None, str | None, str | None], int]:
    """Allow only `allowed` actions; never allow row writes to sqlite_* schema tables."""

    def auth(
        action: int, arg1: str | None, arg2: str | None, db: str | None, trigger: str | None
    ) -> int:
        seen.append((action, arg1, trigger))
        if action not in allowed:
            return S.SQLITE_DENY
        if action in ROW_WRITES and (arg1 or "").startswith("sqlite_"):
            return S.SQLITE_DENY
        return S.SQLITE_OK

    return auth


def attempt(db: Path, allowed: frozenset[int], sql: str) -> tuple[bool, Seen, int]:
    """Run `sql` under the tier inside a transaction that is always rolled back."""
    seen: Seen = []
    con = S.connect(db, isolation_level=None)
    try:
        con.set_authorizer(tier_authorizer(allowed, seen))
        con.execute("begin")
        error = ""
        before_changes = con.total_changes
        try:
            con.execute(sql)
        except S.DatabaseError as exc:
            error = str(exc)
        changed = con.total_changes - before_changes
        con.execute("rollback")
    finally:
        con.close()
    assert error in ("", "not authorized"), error  # any other error is a broken test
    kept = [entry for entry in seen if entry[0] != S.SQLITE_TRANSACTION]
    return error == "", kept, changed


def snapshot(db: Path) -> tuple[object, ...]:
    con = S.connect(db)
    try:
        return (
            con.execute("select count(*) from users").fetchone(),
            con.execute("select * from audit").fetchall(),
            sorted(r[0] for r in con.execute("select name from sqlite_master")),
        )
    finally:
        con.close()


@pytest.mark.parametrize(
    ("label", "allowed", "sql", "should_run"),
    [
        ("insert tier: plain insert", INSERT_TIER, "insert into audit values ('n')", True),
        ("insert tier: create table", INSERT_TIER, "create table z(a)", False),
        ("delete tier: plain delete", DELETE_TIER, "delete from audit where msg='keep'", True),
        ("delete tier: drop table", DELETE_TIER, "drop table audit", False),
        ("update tier: plain update", UPDATE_TIER, "update users set age=1 where id=1", True),
        ("update tier: alter table", UPDATE_TIER, "alter table users add column q", False),
        ("read tier: with-prefix delete", BASE, "with x as (select 1) delete from users", False),
        (
            "delete tier: with-prefix delete",
            DELETE_TIER,
            "with x as (select id from users where age>25) delete from users "
            "where id in (select id from x)",
            True,
        ),
    ],
)
def test_tier_allows_only_its_own_operation(
    trigger_db: Path, label: str, allowed: frozenset[int], sql: str, should_run: bool
) -> None:
    before = snapshot(trigger_db)
    ok, _, changed = attempt(trigger_db, allowed, sql)
    assert ok is should_run
    assert (changed > 0) is should_run  # an allowed statement really changed rows
    assert snapshot(trigger_db) == before  # always rolled back


def test_insert_that_fires_a_deleting_trigger_is_denied_on_the_insert_tier(
    trigger_db: Path,
) -> None:
    ok, seen, _ = attempt(trigger_db, INSERT_TIER, "insert into users values (9,'z',1)")
    assert ok is False
    # The authorizer sees the trigger's own DELETE, attributed to trigger "tr".
    assert (S.SQLITE_DELETE, "audit", "tr") in seen


def test_schema_guard_stops_ddl_at_the_sqlite_master_write(trigger_db: Path) -> None:
    # With the guard, CREATE TABLE is refused at its first step: the INSERT into sqlite_master.
    ok, seen, _ = attempt(trigger_db, INSERT_TIER, "create table z(a)")
    assert ok is False
    assert seen[-1][:2] == (S.SQLITE_INSERT, "sqlite_master")
