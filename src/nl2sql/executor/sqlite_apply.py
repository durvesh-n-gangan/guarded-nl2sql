"""Confirm and re-apply a previewed write; backup; undo (PLAN.md §4.5).

``apply(db, preview, ...)`` runs a statement the user confirmed after ``dry_run``:

- tier 3 needs the target table's name typed as confirmation, and a backup is taken with
  SQLite's backup API before anything runs (``<db>-<UTC time>[-n].db`` in ``backup_dir``);
- the statement runs again in a new transaction, with the same reach, loggers and an
  authorizer at the preview's tier; it commits only if the recorded changes (exact type and
  bytes) and schema changes are identical to the preview. Otherwise it rolls back and raises
  DataMoved. No transaction is held open while the user decides;
- deletes are counted against the session's delete budget;
- the result carries an undo record.

``undo(db, record)`` reverses the most recent confirmed change, and only if nothing has
changed since:

- row changes are reversed by inverse statements in one transaction (foreign keys checked
  at commit), and the result is verified: every touched table must hold exactly its rows
  from before the change, and every other table must be as it was before the undo. If a
  trigger would make that impossible, everything is rolled back and the backup is the way
  back. Real numbers are restored from their 15-digit text form, so a value that needs more
  digits fails the check and is refused rather than restored inexactly;
- schema changes are undone by restoring the backup (AUTOINCREMENT counters included), and
  only if the whole database is exactly as the change left it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from nl2sql import gate
from nl2sql.executor.db_state import snapshot_connection
from nl2sql.executor.sqlite_auth import foreign_key_neighbours, policy_for
from nl2sql.executor.sqlite_read import schema_of
from nl2sql.executor.sqlite_write import (
    DryRunResult,
    RowChange,
    WriteRefused,
    _as_rename,
    _cascade_children,
    _columns,
    _install_loggers,
    _open,
    _parse_log,
    _q,
    _run_timed,
    _schema_changes,
    _table_names,
    _trigger_targets,
    dry_run,
)
from nl2sql.executor.tiers import DeleteBudget, Tier

ExactRow = tuple[str, ...]


class DataMoved(WriteRefused):
    """The data changed between the preview and the confirmation; nothing was committed."""


class UndoRefused(Exception):
    """The change cannot be undone safely; nothing was changed. The message says why."""


@dataclass(frozen=True)
class UndoRecord:
    db_path: Path
    changes: tuple[RowChange, ...]
    schema_changed: bool
    rows_before: dict[str, Counter[ExactRow]]
    rows_after: dict[str, Counter[ExactRow]]
    fingerprint_after: str
    backup: Path | None


@dataclass(frozen=True)
class Applied:
    tier: Tier
    changes: tuple[RowChange, ...]
    schema_changes: tuple[str, ...]
    backup: Path | None
    undo: UndoRecord


def _exact_select(con: sqlite3.Connection, table: str) -> str:
    cols = _columns(con, table)
    exprs = ", ".join(f"typeof({_q(c)}) || ':' || hex({_q(c)})" for c in cols)
    return f"select {exprs} from main.{_q(table)}"  # noqa: S608


def _exact_rows(con: sqlite3.Connection, tables: frozenset[str]) -> dict[str, Counter[ExactRow]]:
    existing = {t.lower() for t in _table_names(con)}
    return {
        t: Counter(tuple(r) for r in con.execute(_exact_select(con, t)))
        for t in sorted(tables)
        if t in existing
    }


def _fingerprint(con: sqlite3.Connection) -> str:
    digest = hashlib.sha256(repr(snapshot_connection(con).schema).encode())
    for table, rows in _exact_rows(con, frozenset(t.lower() for t in _table_names(con))).items():
        digest.update(table.encode())
        for row in sorted(rows.elements()):
            digest.update(repr(row).encode())
    return digest.hexdigest()


def _signature(
    changes: tuple[RowChange, ...], exact_tables: frozenset[str]
) -> Counter[tuple[object, ...]]:
    """Exact rows for the tables the statement and its cascades change; for rows written by
    approved triggers only table, operation and count (a trigger may stamp the time)."""
    return Counter(
        (c.table.lower(), c.op, c.old_exact, c.new_exact)
        if c.table.lower() in exact_tables
        else (c.table.lower(), c.op)
        for c in changes
    )


def _backup(db_path: Path, folder: Path) -> Path:
    """A private copy (file 0600, folder 0700) made through a separate read connection."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    for n in range(1000):
        target = folder / (f"{db_path.stem}-{stamp}" + (f"-{n}" if n else "") + ".db")
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            continue
        src = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        except BaseException:
            dst.close()
            target.unlink(missing_ok=True)  # never leave a partial backup to restore from
            raise
        finally:
            src.close()
            dst.close()
        return target
    raise WriteRefused("could not create a backup file")  # pragma: no cover


def apply(
    db_path: Path,
    preview: DryRunResult,
    *,
    backup_dir: Path,
    typed_confirmation: str | None = None,
    approved_triggers: frozenset[str] = frozenset(),
    budget: DeleteBudget | None = None,
    timeout_s: float = 5.0,
) -> Applied:
    approved = frozenset(t.lower() for t in approved_triggers)
    # Never trust the preview object (it may have crossed a trust boundary): derive it again
    # and refuse if it differs; the tier is the higher of the two (slice 2.5 review).
    fresh = dry_run(db_path, preview.decision.sql, approved_triggers=approved, budget=budget)
    exact = fresh.decision.tables_written | fresh.cascade_tables
    if (
        _signature(fresh.changes, exact) != _signature(preview.changes, exact)
        or fresh.schema_changes != preview.schema_changes
        or fresh.writable != preview.writable
    ):
        raise DataMoved("the data changed since the preview; nothing was changed")
    decision = fresh.decision
    tier = max(fresh.tier, preview.tier)
    if tier is Tier.DESTRUCTIVE:
        target = sorted(decision.tables_written)[0]
        if typed_confirmation != target:
            raise WriteRefused(
                f"this change is destructive: type the table name {target!r} to confirm"
            )
    backup: Path | None = None
    con = _open(db_path)
    try:
        schema, triggers = schema_of(con)
        try:
            current = gate.check(decision.sql, schema, dialect="sqlite")
        except gate.GateRejected as exc:
            raise DataMoved(f"the schema changed since the preview: {exc.reason}") from exc
        cascade = _cascade_children(con, current.tables_written)
        writable = (
            current.tables_written | cascade | (_trigger_targets(con, approved) & schema.tables)
        )
        if writable != preview.writable:
            raise DataMoved("the tables this change reaches changed since the preview")
        loggers = _install_loggers(con, writable & schema.tables)
        before_schema = snapshot_connection(con).schema
        policy = policy_for(
            current,
            tier,
            approved_triggers=approved,
            extra_writable=writable,
            extra_readable=foreign_key_neighbours(con, writable) | writable,
            logger_triggers=loggers,
            known_triggers=triggers,
        )
        authorizer = policy.authorizer()
        con.execute("begin immediate")
        try:
            if tier is Tier.DESTRUCTIVE:  # taken while this connection holds the write lock
                backup = _backup(db_path, backup_dir)
            rows_before = _exact_rows(con, writable)
            con.set_authorizer(authorizer)
            try:
                if _run_timed(con, current.sql, timeout_s):
                    raise WriteRefused(f"time limit of {timeout_s:g}s exceeded")
            except sqlite3.Error as exc:
                reason = authorizer.denied[0] if authorizer.denied else str(exc)
                raise WriteRefused(reason) from exc
            finally:
                con.set_authorizer(None)
            changes = _parse_log(con)
            schema_changes = _schema_changes(before_schema, snapshot_connection(con).schema)
            if current.schema_action == "alter_table":
                schema_changes = _as_rename(schema_changes)
            if (
                _signature(changes, exact) != _signature(preview.changes, exact)
                or schema_changes != preview.schema_changes
            ):
                raise DataMoved("the data changed since the preview; nothing was changed")
            rows_after = _exact_rows(con, writable)
            fingerprint = _fingerprint(con)
            con.execute("commit")
        except BaseException:
            if backup is not None:
                backup.unlink(missing_ok=True)  # nothing was changed; the backup is not needed
                backup = None
            raise
        finally:
            if con.in_transaction:
                con.execute("rollback")
    finally:
        con.close()
    if budget is not None:
        deleted = sum(1 for c in changes if c.op == "D")
        if deleted:
            budget.record(deleted)
    record = UndoRecord(
        db_path=db_path,
        changes=changes,
        schema_changed=bool(schema_changes),
        rows_before=rows_before,
        rows_after=rows_after,
        fingerprint_after=fingerprint,
        backup=backup,
    )
    return Applied(
        tier=tier, changes=changes, schema_changes=schema_changes, backup=backup, undo=record
    )


def _decode(exact: str) -> object:
    kind, _, hexed = exact.partition(":")
    raw = bytes.fromhex(hexed)
    if kind == "null":
        return None
    if kind == "integer":
        return int(raw.decode())
    if kind == "real":
        return float(raw.decode())
    if kind == "text":
        return raw.decode("utf-8")
    return raw


def _match(con: sqlite3.Connection, table: str) -> str:
    cols = _columns(con, table)
    return " and ".join(f"typeof({_q(c)}) || ':' || hex({_q(c)}) = ?" for c in cols)


def _values(values: tuple[str, ...] | None) -> tuple[str, ...]:
    if values is None:
        raise UndoRefused("the change record is incomplete; nothing was undone")
    return values


def _inverse(con: sqlite3.Connection, change: RowChange) -> None:
    t = _q(change.table)
    if change.op == "I":
        where = _match(con, change.table)
        con.execute(
            f"delete from main.{t} where rowid = "  # noqa: S608
            f"(select rowid from main.{t} where {where} limit 1)",
            _values(change.new_exact),
        )
    elif change.op == "D":
        cols = ", ".join(_q(c) for c in change.columns)
        marks = ", ".join("?" for _ in change.columns)
        con.execute(
            f"insert into main.{t} ({cols}) values ({marks})",  # noqa: S608
            [_decode(v) for v in _values(change.old_exact)],
        )
    else:
        sets = ", ".join(f"{_q(c)} = ?" for c in change.columns)
        where = _match(con, change.table)
        con.execute(
            f"update main.{t} set {sets} where rowid = "  # noqa: S608
            f"(select rowid from main.{t} where {where} limit 1)",
            [*(_decode(v) for v in _values(change.old_exact)), *_values(change.new_exact)],
        )


def undo(db_path: Path, record: UndoRecord) -> None:
    if record.schema_changed:
        _undo_from_backup(db_path, record)
        return
    con = _open(db_path)
    try:
        tables = frozenset(record.rows_after)
        if _exact_rows(con, tables) != record.rows_after:
            raise UndoRefused("the rows this change touched have changed since; nothing was undone")
        others_before = _exact_rows(con, frozenset(t.lower() for t in _table_names(con)) - tables)
        con.execute("begin immediate")
        try:
            con.execute("pragma defer_foreign_keys = on")
            for change in reversed(record.changes):
                _inverse(con, change)
            others_after = _exact_rows(con, frozenset(others_before))
            if _exact_rows(con, tables) != record.rows_before or others_after != others_before:
                raise UndoRefused(
                    "an exact undo is not possible (a trigger or a value would not be restored "
                    "exactly); nothing was undone. Restore the backup instead"
                )
            con.execute("commit")
        except sqlite3.Error as exc:
            raise UndoRefused(f"undo failed: {exc}; nothing was undone") from exc
        finally:
            if con.in_transaction:
                con.execute("rollback")
    finally:
        con.close()


def _undo_from_backup(db_path: Path, record: UndoRecord) -> None:
    """Restore the backup into the database in one transaction under an exclusive lock: the
    fingerprint is checked while the lock is held, and a busy database fails after 5 s
    instead of waiting forever (slice 2.5 review)."""
    if record.backup is None or not record.backup.exists():
        raise UndoRefused("this schema change has no backup to restore")
    con = sqlite3.connect(db_path, isolation_level=None, timeout=5.0)
    try:
        con.execute("pragma foreign_keys = off")
        con.execute("pragma trusted_schema = off")
        con.execute("attach database ? as nl2sql_backup", (str(record.backup.resolve()),))
        try:
            con.execute("begin exclusive")
        except sqlite3.OperationalError as exc:
            raise UndoRefused(f"the database is busy ({exc}); nothing was undone") from exc
        try:
            if _fingerprint(con) != record.fingerprint_after:
                raise UndoRefused("the database has changed since this change; nothing was undone")
            _replace_contents(con)
            con.execute("commit")
        finally:
            if con.in_transaction:
                con.execute("rollback")
    finally:
        con.close()


def _replace_contents(con: sqlite3.Connection) -> None:
    def objects(schema: str) -> list[tuple[str, str, str]]:
        rows = con.execute(
            f"select type, name, sql from {schema}.sqlite_master "  # noqa: S608
            "where name not like 'sqlite_%' and sql is not null"
        ).fetchall()
        return [(str(t), str(n), str(s)) for t, n, s in rows]

    order = {"trigger": 0, "view": 1, "index": 2, "table": 3}
    for kind, name, _ in sorted(objects("main"), key=lambda o: order[o[0]]):
        con.execute(f"drop {kind} if exists main.{_q(name)}")
    saved = objects("nl2sql_backup")
    for kind, name, sql in saved:
        if kind == "table":
            con.execute(sql)
            copy = f"insert into main.{_q(name)} select * from nl2sql_backup.{_q(name)}"  # noqa: S608
            con.execute(copy)
    for kind, _, sql in sorted(saved, key=lambda o: -order[o[0]]):
        if kind != "table":
            con.execute(sql)

    # Copying the rows rebuilt AUTOINCREMENT counters from the highest id left, so an id freed
    # by deleting the newest row could be handed out again; put back the saved counters
    # (phase 2 review).
    def has_sequence(schema: str) -> bool:
        found = con.execute(
            f"select 1 from {schema}.sqlite_master where name = 'sqlite_sequence'"  # noqa: S608
        ).fetchone()
        return found is not None

    if has_sequence("nl2sql_backup") and has_sequence("main"):
        con.execute("delete from main.sqlite_sequence")
        con.execute(
            "insert into main.sqlite_sequence (name, seq) "
            "select name, seq from nl2sql_backup.sqlite_sequence"
        )
