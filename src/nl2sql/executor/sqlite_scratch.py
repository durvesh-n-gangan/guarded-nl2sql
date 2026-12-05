"""Run one statement on a throwaway copy of a SQLite database and return the resulting state.

Used to score write statements (PLAN.md §7: "run gold and predicted statements on identical
fresh copies and compare the resulting database state"). The original file is only ever read
(through the backup API, from a ``mode=ro`` connection). The copy lives in its own temporary
folder that is always removed.

The copy is disposable, but the statement is still untrusted model output, so the engine
limits what it can reach: an authorizer allows reads, allow-listed functions, row writes and
table/index/view DDL on the main database only, and denies ATTACH and VACUUM INTO (no new
files), PRAGMA, transaction control, temp-schema objects, triggers and virtual tables.
Engine length limits and a time limit apply as on the read path.

This is not the confirmed write path; that is phase 2 (dry run, diff, confirm, backup, undo).
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

from nl2sql.executor.db_state import DbState, snapshot_connection
from nl2sql.executor.sqlite_auth import ALLOWED_FUNCTIONS, ENGINE_LIMITS, is_authorization_error

S = sqlite3
_ALLOWED_ANYWHERE = frozenset({S.SQLITE_SELECT, S.SQLITE_RECURSIVE, S.SQLITE_READ})
_ALLOWED_ON_MAIN = frozenset(
    {
        S.SQLITE_INSERT, S.SQLITE_UPDATE, S.SQLITE_DELETE,
        S.SQLITE_CREATE_TABLE, S.SQLITE_DROP_TABLE, S.SQLITE_ALTER_TABLE,
        S.SQLITE_CREATE_INDEX, S.SQLITE_DROP_INDEX,
        S.SQLITE_CREATE_VIEW, S.SQLITE_DROP_VIEW,
        S.SQLITE_REINDEX,  # CREATE INDEX builds the new index through a reindex step
    }
)  # fmt: skip
# Functions the engine itself calls while running ALTER TABLE (measured 15 Nov); allowed only
# once the statement has been authorised as an ALTER.
_DDL_FUNCTIONS = frozenset({"sqlite_rename_table", "sqlite_rename_column", "sqlite_rename_test",
                            "sqlite_drop_column", "sqlite_rename_quotefix", "printf",
                            "substr", "like", "length"})  # fmt: skip


MAX_GROWTH_BYTES = 10_000_000  # how much a statement may grow the copy


class ScratchRefused(Exception):
    """The statement was refused or failed on the scratch copy. The message says why."""


def run_on_scratch_copy(db_path: Path, sql: str, *, timeout_s: float = 5.0) -> DbState:
    folder = Path(tempfile.mkdtemp(prefix="nl2sql-scratch-"))
    try:
        copy = folder / "copy.db"
        try:
            src = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        except sqlite3.Error as exc:
            raise ScratchRefused(f"cannot open database: {exc}") from exc
        con = sqlite3.connect(copy, isolation_level=None)
        try:
            try:
                src.backup(con)
            except sqlite3.Error as exc:
                raise ScratchRefused(f"cannot copy database: {exc}") from exc
            finally:
                src.close()
            for limit, value in ENGINE_LIMITS.items():
                con.setlimit(limit, value)
            con.execute("pragma foreign_keys=on")
            con.execute("pragma trusted_schema=off")
            # Disk cap (slice 1.3 security review: one CREATE TABLE AS wrote 1.8 GB in 2 s).
            pages = int(con.execute("pragma page_count").fetchone()[0])
            page_size = int(con.execute("pragma page_size").fetchone()[0])
            con.execute(f"pragma max_page_count={pages + MAX_GROWTH_BYTES // page_size}")
            deadline = time.monotonic() + timeout_s
            _run(con, sql, deadline, timeout_s)
            try:
                return snapshot_connection(con)
            except sqlite3.Error as exc:
                raise ScratchRefused(f"cannot read the resulting state: {exc}") from exc
        finally:
            con.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _run(con: sqlite3.Connection, sql: str, deadline: float, timeout_s: float) -> None:
    denied: list[str] = []
    altering = False

    def authorizer(
        action: int, arg1: str | None, arg2: str | None, dbname: str | None, trig: str | None
    ) -> int:
        nonlocal altering
        if action in _ALLOWED_ANYWHERE:
            return S.SQLITE_OK
        if action in _ALLOWED_ON_MAIN and dbname == "main":
            return S.SQLITE_OK
        if action == S.SQLITE_ALTER_TABLE and arg1 == "main":  # ALTER passes the db name first
            altering = True
            return S.SQLITE_OK
        if (
            altering
            and action == S.SQLITE_UPDATE
            and (arg1, dbname) == ("sqlite_temp_master", "temp")
        ):
            return (
                S.SQLITE_OK
            )  # RENAME rewrites temp-schema references; user SQL cannot create temp objects
        if action == S.SQLITE_FUNCTION:
            name = (arg2 or "").lower()
            if name in ALLOWED_FUNCTIONS or (altering and name in _DDL_FUNCTIONS):
                return S.SQLITE_OK
            denied.append(f"function {arg2!r} is not allowed")
        else:
            denied.append(f"operation {action} ({arg1!r}, {dbname!r}) is not allowed")
        return S.SQLITE_DENY

    timed_out = False

    def progress() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1
        return 0

    con.set_progress_handler(progress, 1000)
    con.set_authorizer(authorizer)
    try:
        con.execute(sql).fetchall()
    except sqlite3.Error as exc:
        if denied and is_authorization_error(exc):
            raise ScratchRefused(denied[0]) from exc
        if timed_out:
            raise ScratchRefused(f"time limit of {timeout_s:g}s exceeded") from exc
        raise ScratchRefused(str(exc)) from exc
    # The progress handler stays on, so reading the resulting state is time-limited too.
