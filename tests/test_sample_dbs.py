"""The three sample databases (phase 0 slice 0.3): built from one portable definition.

They host the hand-checked test set (PLAN.md §7), so the adversarial rows that make a
missing filter change the result are part of the contract. Counts are exact: the
hand-checked answers depend on them.
"""

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from nl2sql import sample_dbs
from nl2sql.sample_dbs import ColType, Column, Database, Dialect, ForeignKey, Table

NAMES = ("shop", "clinic", "makerspace")
Open = Callable[[str], sqlite3.Connection]


@pytest.fixture
def open_db(tmp_path: Path) -> Iterator[Open]:
    opened: list[sqlite3.Connection] = []

    def _open(name: str) -> sqlite3.Connection:
        path = sample_dbs.build_sqlite(name, tmp_path / f"{name}-{len(opened)}.db")
        con = sqlite3.connect(path)
        con.execute("pragma foreign_keys=on")
        opened.append(con)
        return con

    yield _open
    for con in opened:
        con.close()


def q(con: sqlite3.Connection, sql: str) -> list[tuple[object, ...]]:
    return con.execute(sql).fetchall()


def n(con: sqlite3.Connection, sql: str) -> int:
    value = con.execute(sql).fetchone()[0]
    assert isinstance(value, int)
    return value


def tables_of(con: sqlite3.Connection) -> list[str]:
    return [str(r[0]) for r in q(con, "select name from sqlite_master where type='table'")]


def test_exactly_three_databases_are_defined() -> None:
    assert tuple(sample_dbs.DATABASES) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_every_table_is_built_with_all_its_rows(open_db: Open, name: str) -> None:
    con = open_db(name)
    spec = sample_dbs.DATABASES[name]
    assert set(tables_of(con)) == {t.name for t in spec.tables}
    for table in spec.tables:
        assert n(con, f'select count(*) from "{table.name}"') == len(table.rows)  # noqa: S608
        assert len(table.rows) >= 3


@pytest.mark.parametrize("name", NAMES)
def test_foreign_keys_hold(open_db: Open, name: str) -> None:
    assert q(open_db(name), "pragma foreign_key_check") == []


@pytest.mark.parametrize("name", NAMES)
def test_build_is_deterministic(open_db: Open, name: str) -> None:
    assert list(open_db(name).iterdump()) == list(open_db(name).iterdump())


# --- building safely ---------------------------------------------------------------------


def test_build_refuses_to_overwrite_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "shop.db"
    path.write_bytes(b"not a database")
    with pytest.raises(FileExistsError):
        sample_dbs.build_sqlite("shop", path)
    assert path.read_bytes() == b"not a database"


def test_build_refuses_a_dangling_symlink(tmp_path: Path) -> None:
    link = tmp_path / "shop.db"
    link.symlink_to(tmp_path / "missing-target.db")
    with pytest.raises(FileExistsError):
        sample_dbs.build_sqlite("shop", link)
    assert not (tmp_path / "missing-target.db").exists()


def test_failed_build_leaves_no_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = Database(
        "broken",
        (Table("t", (Column("id", ColType.INT, not_null=True),), ("id",), ((1,),)),),
        triggers=((Dialect.SQLITE, "CREATE TRIGGER nonsense"),),
    )
    monkeypatch.setitem(sample_dbs.DATABASES, "broken", broken)
    with pytest.raises(sqlite3.OperationalError):
        sample_dbs.build_sqlite("broken", tmp_path / "broken.db")
    assert list(tmp_path.iterdir()) == []


def test_unknown_database_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        sample_dbs.build_sqlite("spider_concert", tmp_path / "x.db")


# --- the spec validates itself ---------------------------------------------------------------

_ID = Column("id", ColType.INT, not_null=True)


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: Table("t", (_ID,), ("id",), ((1, 2),)), "expected 1"),
        (lambda: Table("t", (_ID,), ("nope",), ()), "primary key"),
        (lambda: Table("t", (_ID,), ("id",), ((None,),)), "NULL in a NOT NULL"),
        (
            lambda: Table("t", (_ID, Column("d", ColType.DATE)), ("id",), ((1, "2025-02-30"),)),
            "day is out of range",
        ),
        (
            lambda: Table("t", (_ID, Column("d", ColType.DATETIME)), ("id",), ((1, "2025-01-01"),)),
            "YYYY-MM-DD HH:MM:SS",
        ),
        (
            lambda: Table(
                "t", (_ID, Column("s", ColType.TEXT, max_len=3)), ("id",), ((1, "abcd"),)
            ),
            "longer than 3",
        ),
        (
            lambda: Database(
                "x",
                (
                    Table(
                        "child",
                        (_ID, Column("pid", ColType.INT, references=ForeignKey("parent"))),
                        ("id",),
                        (),
                    ),
                ),
            ),
            "must be defined first",
        ),
        (
            lambda: Database(
                "x",
                (
                    Table("parent", (_ID,), ("id",), ()),
                    Table(
                        "child",
                        (_ID, Column("pid", ColType.INT, references=ForeignKey("parent", "nope"))),
                        ("id",),
                        (),
                    ),
                ),
            ),
            "parent.nope missing",
        ),
    ],
)
def test_invalid_definitions_are_rejected(make: Callable[[], object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make()


# --- declared structure ------------------------------------------------------------------------


def test_shop_and_clinic_declare_foreign_keys(open_db: Open) -> None:
    for name in ("shop", "clinic"):
        con = open_db(name)
        fks = [fk for t in tables_of(con) for fk in q(con, f"pragma foreign_key_list('{t}')")]
        assert fks, name


def test_makerspace_declares_no_foreign_keys_but_the_implied_keys_hold(open_db: Open) -> None:
    con = open_db("makerspace")
    assert all(q(con, f"pragma foreign_key_list('{t}')") == [] for t in tables_of(con))
    assert (
        n(con, "select count(*) from bookings where member_id not in (select id from members)") == 0
    )
    assert n(con, "select count(*) from bookings where tool_id not in (select id from tools)") == 0


def test_shop_price_trigger_logs_real_changes_and_skips_no_op_updates(open_db: Open) -> None:
    con = open_db("shop")
    con.execute("update products set price = price where id = 1")
    assert n(con, "select count(*) from audit_log") == 3
    con.execute("update products set price = 13.5 where id = 1")
    assert n(con, "select count(*) from audit_log") == 4
    last = q(con, "select id, message from audit_log order by id desc limit 1")
    assert last == [(4, "price of 1 changed from 12.50 to 13.50")]


def test_clinic_deleting_an_appointment_cascades_to_prescriptions(open_db: Open) -> None:
    con = open_db("clinic")
    con.execute("delete from appointments where id = 2")
    assert n(con, "select count(*) from prescriptions where appointment_id = 2") == 0
    assert n(con, "select count(*) from prescriptions") == 4


# --- adversarial rows (PLAN.md §7: nulls, duplicates, boundary dates) --------------------------


def test_shop_adversarial_rows(open_db: Open) -> None:
    con = open_db("shop")
    assert n(con, "select count(*) - count(distinct name) from customers") == 1
    assert n(con, "select count(*) from customers where email is null") == 2
    assert n(con, "select count(*) from customers where city is null") == 2
    assert {r[0] for r in q(con, "select distinct status from orders")} == {
        "paid",
        "Paid",
        "PAID",
        "refunded",
        "cancelled",
    }
    assert n(con, "select count(*) from orders where status = 'paid'") == 6
    assert n(con, "select count(*) from orders where lower(status) = 'paid'") == 8
    dates = {r[0] for r in q(con, "select order_date from orders")}
    assert {"2024-02-29", "2024-12-31", "2025-01-01"} <= dates
    assert q(con, "select id from customers where id not in (select customer_id from orders)") == [
        (7,)
    ]
    assert q(con, "select id from orders where id not in (select order_id from order_items)") == [
        (11,)
    ]
    assert q(
        con, "select id from products where id not in (select product_id from order_items)"
    ) == [(9,)]
    assert n(con, "select count(*) from products where price = 0") == 1
    assert n(con, "select count(*) from products where category is null") == 1


def test_shop_order_prices_agree_with_the_audit_log(open_db: Open) -> None:
    con = open_db("shop")
    # Green Sencha cost 11.00 until 2024-06-20, then 12.50.
    assert q(
        con,
        "select o.order_date, i.unit_price from order_items i join orders o on o.id = i.order_id "
        "where i.product_id = 1 order by o.order_date",
    ) == [("2024-01-05", 11.0), ("2024-06-15", 11.0), ("2025-01-01", 12.5)]


def test_clinic_adversarial_rows(open_db: Open) -> None:
    con = open_db("clinic")
    assert n(con, "select count(*) from patients where birth_date = '2000-02-29'") == 1
    assert n(con, "select count(*) from patients where sex is null") == 2
    assert n(con, "select count(*) - count(distinct name) from patients") == 1
    assert n(con, "select count(*) from appointments where starts_at like '% 00:00:00'") == 1
    assert q(
        con, "select id from doctors where id not in (select doctor_id from appointments)"
    ) == [(4,)]
    assert {r[0] for r in q(con, "select distinct status from appointments")} == {
        "done",
        "no_show",
        "booked",
    }
    assert n(con, "select count(*) from prescriptions where dose_mg is null") == 1


def test_makerspace_adversarial_rows(open_db: Open) -> None:
    con = open_db("makerspace")
    assert n(con, "select count(*) from bookings where hours is null") == 1
    assert n(con, "select count(*) - count(distinct name) from members") == 1
    assert n(con, "select count(*) from tools where room is null") == 1
    assert q(con, "select id from members where id not in (select member_id from bookings)") == [
        (5,)
    ]
    assert q(con, "select id from tools where id not in (select tool_id from bookings)") == [(5,)]
    untrained = q(
        con,
        "select b.id from bookings b join tools t on t.id = b.tool_id "
        "where t.needs_training = 1 and not exists ("
        "  select 1 from trainings tr where tr.member_id = b.member_id and tr.tool_id = b.tool_id)",
    )
    assert untrained == [(5,)]


# --- MySQL DDL (text only here; executed against the server in slice 0.4) ------------------------


def mysql(name: str) -> str:
    return "\n".join(sample_dbs.ddl(sample_dbs.DATABASES[name], Dialect.MYSQL))


def test_mysql_ddl_uses_table_level_foreign_keys_and_backticks() -> None:
    shop = mysql("shop")
    assert "FOREIGN KEY (`customer_id`) REFERENCES `customers` (`id`)" in shop
    assert "REFERENCES" not in shop.split("FOREIGN KEY")[0]  # none inline
    assert '"' not in shop.split("CREATE TRIGGER")[0]
    assert "ON DELETE CASCADE" in mysql("clinic")
    assert "FOREIGN KEY" not in mysql("makerspace")


def test_mysql_ddl_keeps_case_only_values_distinct_and_sizes_keyed_text() -> None:
    shop = mysql("shop")
    assert "`status` VARCHAR(20) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL" in shop
    assert "`name` VARCHAR(100) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL UNIQUE" in shop
    assert "`email` VARCHAR(120) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci UNIQUE" in shop
    assert "`price` DECIMAL(10,2) NOT NULL" in shop
    assert "`id` INT NOT NULL AUTO_INCREMENT" in shop
    assert "PRIMARY KEY (`order_id`, `product_id`)" in shop
    assert "`id` INT NOT NULL AUTO_INCREMENT" in mysql("makerspace")  # every single int key
    assert "ENGINE=InnoDB" in shop


def test_each_dialect_gets_only_its_own_trigger() -> None:
    sqlite_ddl = "\n".join(sample_dbs.ddl(sample_dbs.DATABASES["shop"], Dialect.SQLITE))
    assert "printf('%.2f'" in sqlite_ddl
    assert "UTC_TIMESTAMP" not in sqlite_ddl
    assert "UTC_TIMESTAMP()" in mysql("shop")
    assert "printf" not in mysql("shop")


def test_insert_placeholders_follow_the_driver() -> None:
    table = sample_dbs.DATABASES["clinic"].tables[0]
    assert sample_dbs.insert_sql(table, Dialect.SQLITE).endswith("VALUES (?, ?, ?)")
    assert sample_dbs.insert_sql(table, Dialect.MYSQL).endswith("VALUES (%s, %s, %s)")
