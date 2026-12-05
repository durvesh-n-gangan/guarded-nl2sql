"""MySQL schema-change preview, confirm and apply, backup (phase 2 slice 2.8b; PLAN.md §4.5b)."""

import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from nl2sql.executor.mysql_apply import MySQLDataMoved, apply_mysql, preview_schema_mysql
from nl2sql.executor.mysql_exec import MySQLRefused, dry_run_mysql
from nl2sql.executor.tiers import Tier

from .conftest import ENV, Connect

pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")
Build = Callable[[str], str]


def scalar(as_tier: Connect, db: str, sql: str) -> object:
    con = as_tier("read", db)
    with con.cursor() as cur:
        cur.execute(sql)
        return cur.fetchone()[0]


def test_a_drop_is_previewed_on_a_scratch_copy(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    assert preview.tier is Tier.DESTRUCTIVE
    assert preview.schema_changes == ("table audit_log dropped",)
    assert preview.rows_lost == {"audit_log": 3}
    assert scalar(as_tier, db, "select count(*) from audit_log") == 3  # the real table is untouched
    leftover = scalar(
        as_tier,
        db,
        "select count(*) from information_schema.schemata where schema_name like 'nl2sql_scratch_%'",
    )
    assert leftover == 0


def test_an_alter_and_an_index_are_previewed(env: dict[str, str], mysql_db: Build) -> None:
    db = mysql_db("shop")
    assert preview_schema_mysql(
        env, db, "alter table products add column origin varchar(40)"
    ).schema_changes == ("table products changed",)
    assert preview_schema_mysql(
        env, db, "create index by_city on customers (city)"
    ).schema_changes == ("index on customers created",)


def test_row_changes_are_sent_to_the_row_dry_run(env: dict[str, str], mysql_db: Build) -> None:
    with pytest.raises(MySQLRefused, match="row change"):
        preview_schema_mysql(env, mysql_db("shop"), "delete from orders where id = 11")


def test_a_previewed_update_is_applied(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    apply_mysql(
        env,
        db,
        dry_run_mysql(env, db, "update customers set city = 'York' where id = 5"),
        backup_dir=tmp_path,
    )
    assert scalar(as_tier, db, "select city from customers where id = 5") == "York"


def test_apply_refuses_if_the_data_moved(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = dry_run_mysql(env, db, "update customers set city = 'York' where city = 'Leeds'")
    con = as_tier("change", db)
    with con.cursor() as cur:
        cur.execute("update customers set city = 'Leeds' where id = 1")
    con.commit()
    with pytest.raises(MySQLDataMoved):
        apply_mysql(env, db, preview, backup_dir=tmp_path)
    assert scalar(as_tier, db, "select count(*) from customers where city = 'York'") == 0


def test_a_destructive_change_needs_the_typed_name_and_a_private_backup(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    with pytest.raises(MySQLRefused, match="type the table name"):
        apply_mysql(env, db, preview, backup_dir=tmp_path)
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    assert applied.backup is not None
    assert stat.S_IMODE(applied.backup.stat().st_mode) == 0o600
    text = applied.backup.read_text(encoding="utf-8")
    assert "CREATE TABLE `audit_log`" in text
    assert all(v not in text for k, v in env.items() if k.endswith("PASSWORD"))
    gone = scalar(
        as_tier,
        db,
        "select count(*) from information_schema.tables where table_schema = database() and table_name = 'audit_log'",
    )
    assert gone == 0


def test_a_destructive_row_change_needs_the_typed_name_and_a_backup(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    db = mysql_db("shop")
    preview = dry_run_mysql(env, db, "delete from order_items")
    assert preview.tier is Tier.DESTRUCTIVE
    with pytest.raises(MySQLRefused, match="type the table name"):
        apply_mysql(env, db, preview, backup_dir=tmp_path)
    applied = apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="order_items")
    assert applied.backup is not None
    assert scalar(as_tier, db, "select count(*) from order_items") == 0


def test_a_drop_is_refused_if_the_table_grew_since_the_preview(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    # Phase 2 review: the user confirmed "3 rows lost"; more rows must not go silently.
    db = mysql_db("shop")
    preview = preview_schema_mysql(env, db, "drop table audit_log")
    con = as_tier("add", db)
    with con.cursor() as cur:
        cur.execute("insert into audit_log (message, logged_at) values ('x', now())")
    con.commit()
    with pytest.raises(MySQLDataMoved):
        apply_mysql(env, db, preview, backup_dir=tmp_path, typed_confirmation="audit_log")
    assert scalar(as_tier, db, "select count(*) from audit_log") == 4


def test_an_id_computed_from_data_is_compared_exactly(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, tmp_path: Path
) -> None:
    # 2.8c review (MEDIUM, reproduced): only ids the server assigns may differ from the
    # preview; an id the statement computes must match exactly.
    db = mysql_db("shop")
    preview = dry_run_mysql(
        env,
        db,
        "insert into customers (id, name, joined) "
        "select 1000 + count(*), 'P', '2025-06-01' from orders",
    )
    con = as_tier("add", db)
    with con.cursor() as cur:
        cur.execute(
            "insert into orders (customer_id, order_date, status) values (1, '2025-06-02', 'paid')"
        )
    con.commit()
    with pytest.raises(MySQLDataMoved):
        apply_mysql(env, db, preview, backup_dir=tmp_path)


def test_a_trigger_writing_by_replace_or_join_is_seen(env: dict[str, str], mysql_db: Build) -> None:
    # 2.8c review: trigger targets were found by a regex that missed REPLACE and joins.
    from nl2sql.mysql_setup import connect

    db = mysql_db("shop")
    con = connect("admin", env, db)  # fixture setup on the test's own database copy
    try:
        with con.cursor() as cur:
            cur.execute("create table tags (name varchar(20) primary key, n int)")
            cur.execute(
                "create trigger customers_tag after insert on customers for each row "
                "replace into tags values (new.name, 1)"
            )
        con.commit()
    finally:
        con.close()
    preview = dry_run_mysql(
        env,
        db,
        "insert into customers (name, joined) values ('P', '2025-06-01')",
        approved_triggers=frozenset({"customers_tag"}),
    )
    assert "tags" in preview.writable
    assert sorted(c.table for c in preview.changes) == ["customers", "tags"]


def test_a_trigger_that_calls_a_procedure_is_refused(env: dict[str, str], mysql_db: Build) -> None:
    from nl2sql.mysql_setup import connect

    db = mysql_db("shop")
    con = connect("admin", env, db)
    try:
        with con.cursor() as cur:
            cur.execute("create procedure noop() begin end")
            cur.execute(
                "create trigger customers_call after insert on customers for each row call noop()"
            )
        con.commit()
    finally:
        con.close()
    with pytest.raises(MySQLRefused, match="cannot be followed"):
        dry_run_mysql(
            env,
            db,
            "insert into customers (name, joined) values ('P', '2025-06-01')",
            approved_triggers=frozenset({"customers_call"}),
        )


def _counter(as_tier: Connect, db: str, table: str) -> object:
    con = as_tier("read", db)
    with con.cursor() as cur:
        cur.execute("set session information_schema_stats_expiry = 0")
        cur.execute(
            "select auto_increment from information_schema.tables "
            "where table_schema = %s and table_name = %s",
            (db, table),
        )
        value = cur.fetchone()[0]
    con.commit()
    return value


def _tickets(as_tier: Connect, db: str) -> None:
    con = as_tier("admin", db)
    with con.cursor() as cur:
        cur.execute("create table tickets (id int auto_increment primary key, note varchar(20))")
        cur.execute("insert into tickets (note) values ('a'), ('b')")
    con.commit()


def test_a_row_dry_run_leaves_the_auto_increment_counter_as_it_was(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # Phase 2 review (LOW): InnoDB keeps the counter advanced after a rollback, so every
    # preview of an INSERT left a gap in the ids.
    db = mysql_db("shop")
    _tickets(as_tier, db)
    assert _counter(as_tier, db, "tickets") == 3
    preview = dry_run_mysql(env, db, "insert into tickets (note) values ('c')")
    assert _counter(as_tier, db, "tickets") == 3
    apply_mysql(env, db, preview, backup_dir=Path("/nonexistent"))
    assert scalar(as_tier, db, "select max(id) from tickets") == 3  # the id the preview showed


def test_the_counter_is_left_alone_if_another_session_inserted_meanwhile(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nl2sql.executor.mysql_exec as mysql_exec

    db = mysql_db("shop")
    _tickets(as_tier, db)
    real = mysql_exec._reset_counters

    def busy(*args: object, **kwargs: object) -> None:
        con = as_tier("admin", db)
        with con.cursor() as cur:
            cur.execute("insert into tickets (note) values ('other')")
        con.commit()
        real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(mysql_exec, "_reset_counters", busy)
    dry_run_mysql(env, db, "insert into tickets (note) values ('c')")
    # Another session took id 4 after the dry run used (and lost) 3: no reset, no reuse.
    assert scalar(as_tier, db, "select max(id) from tickets") == 4
    assert _counter(as_tier, db, "tickets") == 5


def test_the_scratch_copy_keeps_foreign_keys(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # Phase 2 review (LOW): CREATE TABLE LIKE copies no foreign keys, so a preview could
    # accept a change the real database refuses.
    db = mysql_db("shop")
    with pytest.raises(MySQLRefused, match="foreign key"):
        preview_schema_mysql(env, db, "drop table customers")
    assert scalar(as_tier, db, "select count(*) from customers") == 8
    leftover = scalar(
        as_tier,
        db,
        "select count(*) from information_schema.schemata where schema_name like 'nl2sql_scratch_%'",
    )
    assert leftover == 0
    preview = preview_schema_mysql(env, db, "drop table audit_log")  # no foreign keys involved
    assert preview.schema_changes == ("table audit_log dropped",)


def test_a_scratch_database_that_cannot_be_dropped_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from nl2sql.executor.mysql_apply import _drop_scratch

    class Broken:
        def cursor(self) -> "Broken":
            return self

        def __enter__(self) -> "Broken":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def execute(self, sql: str) -> None:
            raise RuntimeError("server gone away")

    with caplog.at_level("WARNING", logger="nl2sql.executor.mysql_apply"):
        _drop_scratch(Broken(), "nl2sql_scratch_abc123")
    assert "nl2sql_scratch_abc123" in caplog.text
    assert "server gone away" in caplog.text


def test_a_counter_that_cannot_be_set_back_is_logged_not_raised(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import pymysql  # type: ignore[import-untyped]

    import nl2sql.executor.mysql_exec as mysql_exec

    def refuse(*args: object, **kwargs: object) -> None:
        raise pymysql.err.OperationalError(1045, "access denied")

    monkeypatch.setattr(mysql_exec, "connect", refuse)
    with caplog.at_level("WARNING", logger="nl2sql.executor.mysql_exec"):
        mysql_exec._reset_counters(env, "nl2sql_x", {"tickets": 3}, {"tickets": 4})
        mysql_exec._reset_counters(env, "nl2sql_x", {"tickets": 3}, {"tickets": 3})  # unmoved
    assert caplog.text.count("not set back") == 1
    assert "tickets" in caplog.text


def test_a_failed_dry_run_also_sets_the_counter_back(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    db = mysql_db("shop")
    _tickets(as_tier, db)
    with pytest.raises(MySQLRefused, match="[Dd]uplicate"):
        # The first row takes id 3 from the counter, the second collides with id 1.
        dry_run_mysql(env, db, "insert into tickets (id, note) values (null, 'c'), (1, 'x')")
    assert _counter(as_tier, db, "tickets") == 3


def test_a_locked_table_does_not_hang_the_dry_run(
    env: dict[str, str], as_tier: Connect, mysql_db: Build, caplog: pytest.LogCaptureFixture
) -> None:
    import time

    db = mysql_db("shop")
    _tickets(as_tier, db)
    holder = as_tier("admin", db)
    holder.begin()
    with holder.cursor() as cur:
        cur.execute("select * from tickets where id = 1")  # holds the metadata lock
    start = time.monotonic()
    with caplog.at_level("WARNING", logger="nl2sql.executor.mysql_exec"):
        dry_run_mysql(env, db, "insert into tickets (note) values ('c')")
    holder.rollback()
    assert time.monotonic() - start < 15
    assert "not set back" in caplog.text


def test_foreign_key_rules_are_copied_to_the_scratch_copy(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # With ON DELETE CASCADE copied, dropping the parent's referenced column still fails on
    # the scratch copy as on the real database; a composite self-reference is copied too.
    db = mysql_db("shop")
    con = as_tier("admin", db)
    with con.cursor() as cur:
        cur.execute(
            "create table parts (a int, b int, pa int, pb int, primary key (a, b), "
            "foreign key (pa, pb) references parts (a, b) on delete cascade on update set null)"
        )
    con.commit()
    with pytest.raises(MySQLRefused, match="foreign key"):
        preview_schema_mysql(env, db, "alter table parts drop column a")


def test_stale_scratch_databases_are_swept_and_fresh_ones_kept(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # Phase 2 review (LOW): a hard kill during a preview left its scratch copy behind.
    import time

    from nl2sql.executor.mysql_apply import scratch_name, sweep_scratch

    mysql_db("shop")  # so the fixture's connections exist
    fresh = scratch_name()
    stale = f"nl2sql_scratch_{int(time.time()) - 7200}_0123456789ab"
    old_style = "nl2sql_scratch_abcdef012345"
    lookalike = "nl2sql_scratch_x"  # the scratch prefix, but not the full form: kept
    admin = as_tier("admin", "")
    with admin.cursor() as cur:
        for name in (fresh, stale, old_style, lookalike):
            cur.execute(f"create database `{name}`")
    try:
        dropped = sweep_scratch(env, older_than_s=3600)
        assert sorted(dropped) == sorted([stale, old_style])
        with admin.cursor() as cur:
            cur.execute(
                "select schema_name from information_schema.schemata "
                "where schema_name like 'nl2sql\\_scratch\\_%'"
            )
            left = {r[0] for r in cur.fetchall()}
        assert fresh in left
        assert lookalike in left
        assert stale not in left
        assert old_style not in left
    finally:
        with admin.cursor() as cur:
            for name in (fresh, stale, old_style, lookalike):
                cur.execute(f"drop database if exists `{name}`")


def test_the_admin_option_file_survives_hash_quote_and_backslash(
    env: dict[str, str], tmp_path: Path
) -> None:
    import subprocess

    from nl2sql.executor.mysql_apply import _admin_options

    tricky = {**env, "NL2SQL_MYSQL_ADMIN_PASSWORD": 'a#b"c\\d e;f'}
    with _admin_options(tricky) as opt:
        out = subprocess.run(  # noqa: S603 - fixed program
            ["/usr/local/mysql/bin/my_print_defaults", f"--defaults-file={opt}", "--show", "client"],
            capture_output=True, text=True, check=True,
        ).stdout  # fmt: skip
    assert '--password=a#b"c\\d e;f' in out.splitlines()
    with (
        pytest.raises(MySQLRefused, match="line breaks"),
        _admin_options({**env, "NL2SQL_MYSQL_ADMIN_PASSWORD": "a\nb"}),
    ):
        pass


def test_a_backup_that_times_out_is_refused_and_leaves_no_file(
    env: dict[str, str], mysql_db: Build, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from nl2sql.executor import mysql_apply

    def slow(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("mysqldump", 120)

    monkeypatch.setattr("nl2sql.executor.mysql_apply.subprocess.run", slow)
    folder = tmp_path / "backups"
    with pytest.raises(MySQLRefused, match="did not finish"):
        mysql_apply.backup_mysql(env, mysql_db("shop"), folder)
    assert list(folder.iterdir()) == []


def test_an_existing_backup_folder_keeps_its_permissions(
    env: dict[str, str], mysql_db: Build, tmp_path: Path
) -> None:
    from nl2sql.executor.mysql_apply import backup_mysql

    folder = tmp_path / "mine"
    folder.mkdir(mode=0o750)
    folder.chmod(0o750)
    backup = backup_mysql(env, mysql_db("shop"), folder)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o750
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    new = backup_mysql(env, mysql_db("shop"), tmp_path / "new" / "inner")
    assert stat.S_IMODE(new.parent.stat().st_mode) == 0o700


def test_a_table_with_generated_columns_can_be_previewed(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # Slice 2.8 review (LOW): `insert ... select *` cannot fill generated columns, so the
    # scratch copy failed with a raw MySQL error.
    db = mysql_db("shop")
    con = as_tier("admin", db)
    with con.cursor() as cur:
        cur.execute(
            "create table prices (id int primary key, net decimal(8,2), "
            "gross decimal(8,2) as (net * 1.2) stored, label varchar(20) as (concat('p', id)), "
            "added timestamp default current_timestamp)"
        )
        cur.execute("insert into prices (id, net) values (1, 10), (2, 20)")
    con.commit()
    preview = preview_schema_mysql(env, db, "alter table prices add column note varchar(10)")
    assert preview.schema_changes == ("table prices changed",)
    lost = preview_schema_mysql(env, db, "drop table prices")
    assert lost.rows_lost["prices"] == 2


def test_a_copy_that_outlives_its_time_budget_is_refused_and_cleaned_up(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    # Slice 2.8 review (LOW): the copy step had no time limit. Another session's row locks
    # make the copy wait; the preview gives up after its budget instead of hanging.
    import time

    db = mysql_db("shop")
    holder = as_tier("admin", db)
    holder.begin()
    with holder.cursor() as cur:
        cur.execute("select * from customers for update")
    start = time.monotonic()
    try:
        with pytest.raises(MySQLRefused, match="copying the tables"):
            preview_schema_mysql(env, db, "drop table audit_log", copy_timeout_s=1.0)
    finally:
        holder.rollback()
    assert time.monotonic() - start < 15
    leftover = scalar(
        as_tier,
        db,
        "select count(*) from information_schema.schemata where schema_name like 'nl2sql_scratch_%'",
    )
    assert leftover == 0


def test_odd_column_names_and_invisible_columns_are_copied(
    env: dict[str, str], as_tier: Connect, mysql_db: Build
) -> None:
    from nl2sql.executor.mysql_apply import _stored_columns

    db = mysql_db("shop")
    con = as_tier("admin", db)
    with con.cursor() as cur:
        cur.execute(
            "create table odd (id int primary key, `we``ird col` varchar(10), "
            "hidden int invisible, twice int as (id * 2))"
        )
        cur.execute("insert into odd (id, `we``ird col`, hidden) values (1, 'a', 7), (2, 'b', 8)")
        assert _stored_columns(cur, db, "odd") == ["id", "we`ird col", "hidden"]
    con.commit()
    # A NOT NULL change fails on the scratch copy if a copied value were NULL.
    preview = preview_schema_mysql(env, db, "alter table odd modify hidden int not null")
    assert preview.schema_changes == ("table odd changed",)
    assert preview_schema_mysql(env, db, "drop table odd").rows_lost["odd"] == 2


def test_a_backup_that_cannot_start_leaves_no_file(
    env: dict[str, str], mysql_db: Build, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Phase 2 orch-review replay (LOW): a failure before or while starting mysqldump left an
    # empty 0600 file behind (and its descriptor open), and a missing binary escaped as a
    # raw FileNotFoundError.
    from nl2sql.executor import mysql_apply

    db = mysql_db("shop")
    folder = tmp_path / "backups"
    with pytest.raises(MySQLRefused, match="line breaks"):
        mysql_apply.backup_mysql({**env, "NL2SQL_MYSQL_ADMIN_PASSWORD": "a\nb"}, db, folder)
    assert list(folder.iterdir()) == []
    monkeypatch.setattr(mysql_apply, "MYSQLDUMP", str(tmp_path / "no-such-mysqldump"))
    with pytest.raises(MySQLRefused, match="backup failed"):
        mysql_apply.backup_mysql(env, db, folder)
    assert list(folder.iterdir()) == []
