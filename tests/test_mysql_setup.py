"""MySQL setup helpers that need no server: .env handling and database-name checks."""

import stat
from pathlib import Path

import pytest

from nl2sql import mysql_setup


def test_ensure_env_generates_private_settings_once(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    first = mysql_setup.ensure_env(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for name in ("ROOT", "ADMIN", "READ", "ADD", "CHANGE", "DDL"):
        assert len(first[f"NL2SQL_MYSQL_{name}_PASSWORD"]) >= 24
    assert first["NL2SQL_MYSQL_SOCKET"].endswith("mysql.sock")
    assert len({v for k, v in first.items() if k.endswith("PASSWORD")}) == 6  # all different
    assert mysql_setup.ensure_env(path) == first  # reused, never regenerated


def test_ensure_env_keeps_existing_lines_and_adds_only_what_is_missing(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# mine\nOTHER=1\nNL2SQL_MYSQL_READ_PASSWORD=kept\n", encoding="utf-8")
    env = mysql_setup.ensure_env(path)
    assert env["OTHER"] == "1"
    assert env["NL2SQL_MYSQL_READ_PASSWORD"] == "kept"
    assert mysql_setup.load_env(path)["NL2SQL_MYSQL_READ_PASSWORD"] == "kept"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_load_env_of_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert mysql_setup.load_env(tmp_path / "nope") == {}


@pytest.mark.parametrize(
    "name",
    [
        "shop; drop database mysql",
        "mysql",
        "nl2sql_x`y",
        "other_db",
        "nl2sql_",
        "nl2sql_scratch_ab",
    ],
)
def test_only_plain_project_database_names_are_built_or_dropped(name: str) -> None:
    with pytest.raises(ValueError, match="nl2sql_"):
        mysql_setup.build_mysql("shop", {}, name)
    with pytest.raises(ValueError, match="nl2sql_"):
        mysql_setup.drop_mysql(name, {})


def test_tier_accounts_have_no_global_or_grant_privileges() -> None:
    for account in mysql_setup.TIER_ACCOUNTS.values():
        assert "ALL PRIVILEGES" not in account.privileges
        assert not {"FILE", "SUPER", "PROCESS", "GRANT OPTION"} & set(account.privileges)
        assert not {"CREATE ROUTINE", "CREATE VIEW", "EVENT", "TRIGGER"} & set(account.privileges)
        assert "CREATE TEMPORARY TABLES" not in account.privileges
    assert mysql_setup.TIER_ACCOUNTS["read"].privileges == ("SELECT",)
