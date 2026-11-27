"""Three small sample databases, defined once and built for SQLite and MySQL.

They host the hand-checked test set (PLAN.md §7) and are never used for training. Each one
carries rows chosen so that a missing filter or a wrong join changes the answer: NULLs,
duplicate names, values differing only in case, boundary dates, rows with no partner in a
join. All data is synthetic.

- shop: tea retailer; declared foreign keys and a trigger that writes an audit log.
- clinic: appointments; declared foreign keys including ON DELETE CASCADE.
- makerspace: tool bookings; NO declared foreign keys, so join paths must be inferred and
  confirmed (PLAN.md §4.1).

Portability rules (from the slice 0.3 review): foreign keys are table-level constraints
(MySQL ignores inline REFERENCES); text that takes part in a key or a case-only adversarial
value has an explicit length and a case-sensitive collation on MySQL; identifiers are quoted
per dialect; triggers are written per dialect. The MySQL DDL is executed in phase 0 slice 0.4.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Literal

Value = int | float | str | None
OnDelete = Literal["CASCADE", "SET NULL", "RESTRICT"]


class Dialect(Enum):
    SQLITE = "sqlite"
    MYSQL = "mysql"


class ColType(Enum):
    INT = "INT"
    TEXT = "TEXT"
    MONEY = "MONEY"  # two-decimal amount: REAL in SQLite, DECIMAL(10,2) in MySQL
    REAL = "REAL"
    DATE = "DATE"  # ISO 'YYYY-MM-DD'; TEXT in SQLite
    DATETIME = "DATETIME"  # ISO 'YYYY-MM-DD HH:MM:SS'; TEXT in SQLite


@dataclass(frozen=True)
class ForeignKey:
    table: str
    column: str = "id"
    on_delete: OnDelete | None = None


@dataclass(frozen=True)
class Column:
    name: str
    type: ColType
    not_null: bool = False
    unique: bool = False
    references: ForeignKey | None = None
    max_len: int = 100  # VARCHAR length on MySQL; TEXT columns only
    case_sensitive: bool = False  # binary collation on MySQL (SQLite compares case-sensitively)
    autoincrement: bool = False
    volatile: bool = False  # filled by the engine at run time (e.g. a timestamp): not compared


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    rows: tuple[tuple[Value, ...], ...]

    def __post_init__(self) -> None:
        names = [c.name for c in self.columns]
        missing = [k for k in self.primary_key if k not in names]
        if missing:
            raise ValueError(f"{self.name}: primary key column(s) {missing} not defined")
        for row in self.rows:
            if len(row) != len(self.columns):
                raise ValueError(
                    f"{self.name}: row {row!r} has {len(row)} values, expected {len(self.columns)}"
                )
            for col, value in zip(self.columns, row, strict=True):
                _check_value(self.name, col, value)


def _check_value(table: str, col: Column, value: Value) -> None:
    if value is None:
        if col.not_null:
            raise ValueError(f"{table}.{col.name}: NULL in a NOT NULL column")
        return
    if col.type is ColType.DATE:
        date.fromisoformat(str(value))
    elif col.type is ColType.DATETIME and len(str(value)) != 19:
        raise ValueError(f"{table}.{col.name}: {value!r} is not 'YYYY-MM-DD HH:MM:SS'")
    elif col.type is ColType.DATETIME:
        datetime.fromisoformat(str(value))
    elif col.type is ColType.TEXT and len(str(value)) > col.max_len:
        raise ValueError(f"{table}.{col.name}: {value!r} longer than {col.max_len}")


@dataclass(frozen=True)
class Database:
    name: str
    tables: tuple[Table, ...]
    triggers: tuple[tuple[Dialect, str], ...] = ()

    def __post_init__(self) -> None:
        seen: dict[str, Table] = {}
        for table in self.tables:
            for col in table.columns:
                ref = col.references
                if ref is None:
                    continue
                target = seen.get(ref.table)
                if target is None:
                    raise ValueError(f"{table.name}.{col.name}: {ref.table} must be defined first")
                if ref.column not in [c.name for c in target.columns]:
                    raise ValueError(f"{table.name}.{col.name}: {ref.table}.{ref.column} missing")
            seen[table.name] = table

    def triggers_for(self, dialect: Dialect) -> list[str]:
        return [sql for d, sql in self.triggers if d is dialect]


# --- DDL ----------------------------------------------------------------------------------


def quote(name: str, dialect: Dialect) -> str:
    if dialect is Dialect.MYSQL:
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def _type_sql(col: Column, dialect: Dialect) -> str:
    if dialect is Dialect.SQLITE:
        return {
            ColType.INT: "INTEGER",
            ColType.TEXT: "TEXT",
            ColType.MONEY: "REAL",
            ColType.REAL: "REAL",
            ColType.DATE: "TEXT",
            ColType.DATETIME: "TEXT",
        }[col.type]
    if col.type is ColType.TEXT:
        collation = "utf8mb4_bin" if col.case_sensitive else "utf8mb4_0900_ai_ci"
        return f"VARCHAR({col.max_len}) CHARACTER SET utf8mb4 COLLATE {collation}"
    return {
        ColType.INT: "INT",
        ColType.MONEY: "DECIMAL(10,2)",
        ColType.REAL: "DOUBLE",
        ColType.DATE: "DATE",
        ColType.DATETIME: "DATETIME",
    }[col.type]


def ddl(db: Database, dialect: Dialect) -> list[str]:
    """CREATE TABLE statements in dependency order, then the dialect's triggers."""
    statements: list[str] = []
    for table in db.tables:
        parts: list[str] = []
        int_pk = next(
            (c for c in table.columns if (c.name,) == table.primary_key and c.type is ColType.INT),
            None,
        )
        # SQLite: a single INTEGER PRIMARY KEY column is the rowid alias and assigns ids itself,
        # so it is declared inline. Everything else gets a table-level PRIMARY KEY.
        inline_pk = dialect is Dialect.SQLITE and int_pk is not None
        for col in table.columns:
            sql = f"{quote(col.name, dialect)} {_type_sql(col, dialect)}"
            if inline_pk and col is int_pk:
                sql += " PRIMARY KEY"
            if col.not_null:
                sql += " NOT NULL"
            if dialect is Dialect.MYSQL and (col.autoincrement or col is int_pk):
                # A single INTEGER primary key assigns ids on SQLite (rowid alias); MySQL needs
                # AUTO_INCREMENT for an INSERT without an id to work the same (slice 0.4).
                sql += " AUTO_INCREMENT"
            if col.unique:
                sql += " UNIQUE"
            parts.append(sql)
        if not inline_pk:
            keys = ", ".join(quote(c, dialect) for c in table.primary_key)
            parts.append(f"PRIMARY KEY ({keys})")
        for col in table.columns:
            ref = col.references
            if ref is None:
                continue
            fk = (
                f"FOREIGN KEY ({quote(col.name, dialect)}) "
                f"REFERENCES {quote(ref.table, dialect)} ({quote(ref.column, dialect)})"
            )
            if ref.on_delete:
                fk += f" ON DELETE {ref.on_delete}"
            parts.append(fk)
        suffix = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4" if dialect is Dialect.MYSQL else ""
        body = ",\n  ".join(parts)
        statements.append(f"CREATE TABLE {quote(table.name, dialect)} (\n  {body}\n){suffix}")
    statements.extend(db.triggers_for(dialect))
    return statements


def insert_sql(table: Table, dialect: Dialect) -> str:
    cols = ", ".join(quote(c.name, dialect) for c in table.columns)
    mark = "?" if dialect is Dialect.SQLITE else "%s"
    marks = ", ".join(mark for _ in table.columns)
    return f"INSERT INTO {quote(table.name, dialect)} ({cols}) VALUES ({marks})"  # noqa: S608


# --- build ----------------------------------------------------------------------------------


def build_sqlite(name: str, path: Path) -> Path:
    """Create the named sample database at `path`.

    Refuses to overwrite anything already at `path` (including a dangling symlink). The file
    is built under a temporary name in the same folder and renamed into place, so a failed
    build leaves nothing behind.
    """
    db = spec(name)
    if os.path.lexists(path):
        raise FileExistsError(path)
    tmp = path.with_name(f".{path.name}.building")
    if os.path.lexists(tmp):
        tmp.unlink()
    try:
        con = sqlite3.connect(tmp)
        try:
            con.execute("pragma foreign_keys=on")
            with con:
                for statement in ddl(db, Dialect.SQLITE):
                    con.execute(statement)
                for table in db.tables:
                    con.executemany(insert_sql(table, Dialect.SQLITE), table.rows)
        finally:
            con.close()
        if os.path.lexists(path):  # appeared while building
            raise FileExistsError(path)
        tmp.rename(path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    return path


# --- definitions ---------------------------------------------------------------------------

_INT, _TXT, _MONEY, _REAL, _DATE, _DTIME = (
    ColType.INT,
    ColType.TEXT,
    ColType.MONEY,
    ColType.REAL,
    ColType.DATE,
    ColType.DATETIME,
)


def _id(autoincrement: bool = False) -> Column:
    return Column("id", _INT, not_null=True, autoincrement=autoincrement)


SHOP = Database(
    name="shop",
    tables=(
        Table(
            "customers",
            (
                _id(),
                Column("name", _TXT, not_null=True),
                Column("email", _TXT, unique=True, max_len=120),
                Column("city", _TXT),
                Column("joined", _DATE, not_null=True),
            ),
            ("id",),
            (
                (1, "Asha Rao", "asha@example.com", "Pune", "2023-01-15"),
                (2, "Sam Lee", "sam.lee@example.com", "Leeds", "2023-03-02"),
                (3, "Sam Lee", None, "Bristol", "2023-06-30"),  # same name, different person
                (4, "Mina Park", "mina@example.com", None, "2023-12-31"),
                (5, "Omar Haddad", None, None, "2024-02-29"),
                (6, "Lena Vogel", "lena@example.com", "Leeds", "2024-07-01"),
                (7, "Kofi Mensah", "kofi@example.com", "Accra", "2025-01-01"),  # no orders
                (8, "Ines Duarte", "ines@example.com", "Porto", "2024-11-20"),
            ),
        ),
        Table(
            "products",
            (
                _id(),
                Column("name", _TXT, not_null=True, unique=True, case_sensitive=True),
                Column("category", _TXT),
                Column("price", _MONEY, not_null=True),
                Column("stock", _INT, not_null=True),
            ),
            ("id",),
            (
                (1, "Green Sencha", "green", 12.5, 40),
                (2, "Assam Breakfast", "black", 9.0, 0),
                (3, "Darjeeling First Flush", "black", 24.0, 12),
                (4, "Jasmine Pearls", "green", 18.75, 7),
                (5, "Rooibos", "herbal", 8.0, 55),
                (6, "Sample Sachet", None, 0.0, 300),  # free, and no category
                (7, "Oolong Milk", "oolong", 15.0, 3),
                (8, "Chamomile", "herbal", 7.5, 21),
                (9, "Earl Grey", "black", 10.0, 18),  # never ordered
            ),
        ),
        Table(
            "orders",
            (
                _id(),
                Column("customer_id", _INT, not_null=True, references=ForeignKey("customers")),
                Column("order_date", _DATE, not_null=True),
                Column("status", _TXT, not_null=True, max_len=20, case_sensitive=True),
            ),
            ("id",),
            (
                (1, 1, "2024-01-05", "paid"),
                (2, 2, "2024-02-29", "paid"),
                (3, 3, "2024-03-01", "refunded"),
                (4, 1, "2024-06-15", "Paid"),  # differs only in case
                (5, 4, "2024-12-31", "paid"),
                (6, 5, "2025-01-01", "cancelled"),
                (7, 6, "2025-01-01", "paid"),
                (8, 2, "2025-02-14", "refunded"),
                (9, 8, "2025-03-31", "paid"),
                (10, 6, "2025-04-01", "PAID"),  # differs only in case
                (11, 3, "2025-04-30", "paid"),  # no items
                (12, 1, "2025-05-05", "cancelled"),
            ),
        ),
        Table(
            "order_items",
            (
                Column("order_id", _INT, not_null=True, references=ForeignKey("orders")),
                Column("product_id", _INT, not_null=True, references=ForeignKey("products")),
                Column("qty", _INT, not_null=True),
                Column("unit_price", _MONEY, not_null=True),
            ),
            ("order_id", "product_id"),
            (
                # unit_price is the price on the order date, consistent with audit_log.
                (1, 1, 2, 11.0),
                (1, 5, 1, 8.0),
                (2, 3, 1, 24.0),
                (3, 2, 3, 8.5),
                (4, 1, 1, 11.0),
                (4, 6, 5, 0.0),
                (5, 4, 2, 18.75),
                (6, 7, 1, 15.0),
                (7, 8, 4, 7.5),
                (7, 1, 1, 12.5),
                (8, 3, 2, 24.0),
                (9, 5, 6, 8.0),
                (10, 2, 2, 9.0),
                (12, 4, 1, 18.75),
            ),
        ),
        Table(
            "audit_log",
            (
                _id(autoincrement=True),
                Column("message", _TXT, not_null=True, max_len=200),
                Column("logged_at", _DTIME, not_null=True, volatile=True),
            ),
            ("id",),
            (
                (1, "price of 1 changed from 11.00 to 12.50", "2024-06-20 09:00:00"),
                (2, "price of 2 changed from 8.50 to 9.00", "2024-09-01 17:30:00"),
                (3, "price of 7 changed from 14.00 to 15.00", "2025-01-01 00:00:00"),
            ),
        ),
    ),
    triggers=(
        (
            Dialect.SQLITE,
            "CREATE TRIGGER products_price_audit AFTER UPDATE OF price ON products "
            "WHEN OLD.price IS NOT NEW.price BEGIN "
            "INSERT INTO audit_log(message, logged_at) VALUES ("
            "'price of ' || NEW.id || ' changed from ' || printf('%.2f', OLD.price) "
            "|| ' to ' || printf('%.2f', NEW.price), datetime('now')); END",
        ),
        (
            Dialect.MYSQL,
            "CREATE TRIGGER products_price_audit AFTER UPDATE ON products FOR EACH ROW "
            "BEGIN IF NOT (OLD.price <=> NEW.price) THEN "
            "INSERT INTO audit_log(message, logged_at) VALUES (CONCAT('price of ', NEW.id, "
            "' changed from ', OLD.price, ' to ', NEW.price), UTC_TIMESTAMP()); "
            "END IF; END",
        ),
    ),
)

CLINIC = Database(
    name="clinic",
    tables=(
        Table(
            "doctors",
            (
                _id(),
                Column("name", _TXT, not_null=True),
                Column("specialty", _TXT, not_null=True),
            ),
            ("id",),
            (
                (1, "Dr. Ana Silva", "general"),
                (2, "Dr. Raj Patel", "cardiology"),
                (3, "Dr. Eva Novak", "dermatology"),
                (4, "Dr. Tom Hughes", "general"),  # no appointments
            ),
        ),
        Table(
            "patients",
            (
                _id(),
                Column("name", _TXT, not_null=True),
                Column("birth_date", _DATE, not_null=True),
                Column("sex", _TXT, max_len=1),
            ),
            ("id",),
            (
                (1, "Priya Nair", "1985-07-12", "F"),
                (2, "John Okafor", "1972-11-30", "M"),
                (3, "Mei Chen", "2000-02-29", "F"),  # leap-day birthday
                (4, "Alex Morgan", "1999-12-31", None),
                (5, "Luis Garcia", "2010-01-01", "M"),
                (6, "Sara Ahmed", "1990-05-05", None),
                (7, "Priya Nair", "1993-03-08", "F"),  # same name, different patient
            ),
        ),
        Table(
            "appointments",
            (
                _id(),
                Column("patient_id", _INT, not_null=True, references=ForeignKey("patients")),
                Column("doctor_id", _INT, not_null=True, references=ForeignKey("doctors")),
                Column("starts_at", _DTIME, not_null=True),
                Column("status", _TXT, not_null=True, max_len=20),
            ),
            ("id",),
            (
                (1, 1, 1, "2025-01-06 09:00:00", "done"),
                (2, 2, 2, "2025-01-06 10:30:00", "done"),
                (3, 3, 3, "2025-01-31 23:30:00", "no_show"),
                (4, 4, 1, "2025-02-01 00:00:00", "done"),  # exactly midnight
                (5, 1, 2, "2025-02-28 16:00:00", "done"),
                (6, 5, 1, "2025-03-01 08:15:00", "booked"),
                (7, 6, 3, "2025-03-01 08:15:00", "booked"),
                (8, 7, 2, "2024-12-31 23:59:59", "done"),
                (9, 2, 2, "2025-03-15 11:00:00", "no_show"),
            ),
        ),
        Table(
            "prescriptions",
            (
                _id(),
                Column(
                    "appointment_id",
                    _INT,
                    not_null=True,
                    references=ForeignKey("appointments", on_delete="CASCADE"),
                ),
                Column("drug", _TXT, not_null=True),
                Column("dose_mg", _REAL),
            ),
            ("id",),
            (
                (1, 1, "amoxicillin", 500.0),
                (2, 2, "atorvastatin", 20.0),
                (3, 2, "aspirin", 75.0),
                (4, 4, "amoxicillin", 250.0),
                (5, 5, "atorvastatin", 40.0),
                (6, 8, "aspirin", None),  # dose not recorded
            ),
        ),
    ),
)

MAKERSPACE = Database(
    name="makerspace",
    tables=(
        Table(
            "members",
            (
                _id(),
                Column("name", _TXT, not_null=True),
                Column("plan", _TXT, not_null=True, max_len=20),
                Column("joined", _DATE, not_null=True),
            ),
            ("id",),
            (
                (1, "Noor Ali", "monthly", "2024-01-10"),
                (2, "Ben Carter", "annual", "2023-09-01"),
                (3, "Yuki Tanaka", "monthly", "2024-02-29"),
                (4, "Femi Ade", "student", "2024-10-15"),
                (5, "Clara Bose", "annual", "2025-01-01"),  # no bookings
                (6, "Ben Carter", "student", "2025-02-10"),  # same name, different member
            ),
        ),
        Table(
            "tools",
            (
                _id(),
                Column("name", _TXT, not_null=True),
                Column("room", _TXT, max_len=10),
                Column("needs_training", _INT, not_null=True),
            ),
            ("id",),
            (
                (1, "Laser cutter", "B1", 1),
                (2, "3D printer", "A2", 0),
                (3, "Table saw", "W1", 1),
                (4, "Soldering station", "A2", 0),
                (5, "CNC router", "W1", 1),  # never booked
                (6, "Sewing machine", None, 0),  # room not assigned
            ),
        ),
        Table(
            "bookings",
            (
                _id(),
                Column("member_id", _INT, not_null=True),  # implied key to members.id
                Column("tool_id", _INT, not_null=True),  # implied key to tools.id
                Column("day", _DATE, not_null=True),
                Column("hours", _REAL),
            ),
            ("id",),
            (
                (1, 1, 1, "2025-01-03", 2.0),
                (2, 1, 2, "2025-01-03", 1.5),
                (3, 2, 3, "2025-01-31", 3.0),
                (4, 3, 2, "2025-02-01", None),  # hours not recorded
                (5, 4, 1, "2025-02-28", 1.0),  # laser cutter without training
                (6, 2, 4, "2025-03-01", 0.5),
                (7, 3, 3, "2025-03-01", 2.5),
                (8, 6, 6, "2025-03-02", 1.0),
            ),
        ),
        Table(
            "trainings",
            (
                Column("member_id", _INT, not_null=True),
                Column("tool_id", _INT, not_null=True),
                Column("passed_on", _DATE, not_null=True),
            ),
            ("member_id", "tool_id"),
            (
                (1, 1, "2024-01-20"),
                (2, 3, "2023-09-15"),
                (3, 3, "2024-03-10"),
                (2, 1, "2024-12-31"),
            ),
        ),
    ),
)

DATABASES: dict[str, Database] = {db.name: db for db in (SHOP, CLINIC, MAKERSPACE)}


def spec(name: str) -> Database:
    """The named sample database: a development database (`DATABASES`) or a sealed test-set
    database (`nl2sql.sealed_dbs`, slice 4.11). Raises KeyError for any other name."""
    if name in DATABASES:
        return DATABASES[name]
    from nl2sql.sealed_dbs import SEALED_DATABASES  # sealed_dbs imports this module

    return SEALED_DATABASES[name]


def volatile_columns(db_name: str | None = None) -> frozenset[tuple[str, str]]:
    """(table, column) pairs whose values the engine sets at run time, in the named sample
    database, development or sealed (or in any development database when no name is given)."""
    dbs = [spec(db_name)] if db_name is not None else list(DATABASES.values())
    return frozenset(
        (t.name, c.name) for db in dbs for t in db.tables for c in t.columns if c.volatile
    )
