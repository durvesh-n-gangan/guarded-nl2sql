"""Fixtures for tests against the project's private MySQL instance (scripts/mysql_local.sh).

Every test in this folder is skipped when the instance is not running or not set up, so the
rest of the suite never depends on MySQL. Each test gets fresh copies of the sample databases
named ``nl2sql_t_<name>_<pid>``, dropped afterwards.
"""

import os
from collections.abc import Callable, Iterator

import pymysql  # type: ignore[import-untyped]
import pytest

from nl2sql.mysql_setup import build_mysql, connect, drop_mysql, load_env

Connect = Callable[..., pymysql.connections.Connection]


def _available() -> dict[str, str] | None:
    env = load_env()
    if "NL2SQL_MYSQL_ADMIN_PASSWORD" not in env:
        return None
    try:
        connect("admin", env).close()
    except pymysql.err.Error:
        return None
    return env


ENV = _available()
pytestmark = pytest.mark.skipif(ENV is None, reason="private MySQL instance not running")


@pytest.fixture
def env() -> dict[str, str]:
    # pytestmark above applies to no test (pytest ignores it in a conftest), so every fixture
    # that needs the instance comes through here and skips when it is missing.
    if ENV is None:
        pytest.skip("private MySQL instance not running")
    return ENV


@pytest.fixture
def mysql_db(env: dict[str, str]) -> Iterator[Callable[[str], str]]:
    built: list[str] = []

    def _build(name: str) -> str:
        database = build_mysql(name, env, f"nl2sql_t_{name}_{os.getpid()}_{len(built)}")
        built.append(database)
        return database

    yield _build
    for database in built:
        drop_mysql(database, env)


@pytest.fixture
def as_tier(env: dict[str, str], mysql_db: Callable[[str], str]) -> Iterator[Connect]:
    # Depends on mysql_db so its connections close before the databases are dropped: an open
    # transaction holds a metadata lock that makes DROP DATABASE wait.
    opened: list[pymysql.connections.Connection] = []

    def _connect(account: str, database: str, **kwargs: object) -> pymysql.connections.Connection:
        con = connect(account, env, database, **kwargs)
        opened.append(con)
        return con

    yield _connect
    for con in opened:
        con.close()
