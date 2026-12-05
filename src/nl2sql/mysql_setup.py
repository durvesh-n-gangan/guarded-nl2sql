"""Set up the project's private MySQL instance (PLAN.md §4.5b; see scripts/mysql_local.sh).

- Test passwords are generated once into ``.env`` (gitignored, mode 0600) and reused.
- root gets a password; one account per risk tier gets only that tier's privileges on the
  project's databases (names starting ``nl2sql_``), and no global privilege at all (no FILE,
  PROCESS or SUPER):

  =========  =============================================================
  tier       account and privileges
  =========  =============================================================
  read       nl2sql_read: SELECT
  add        nl2sql_add: SELECT, INSERT
  change     nl2sql_change: SELECT, UPDATE, DELETE
  ddl        nl2sql_ddl: SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER,
             INDEX, REFERENCES (destructive tier; used only after typed confirmation)
  admin      nl2sql_admin: ALL on nl2sql_* databases (builds fixtures; never runs
             generated SQL)
  =========  =============================================================

- The three sample databases are built as ``nl2sql_shop``, ``nl2sql_clinic`` and
  ``nl2sql_makerspace`` from the same spec as the SQLite copies.

Run: ``scripts/mysql_local.sh start`` then ``uv run python -m nl2sql.mysql_setup``.
"""

from __future__ import annotations

import os
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

import pymysql  # type: ignore[import-untyped]

from nl2sql import sample_dbs
from nl2sql.sample_dbs import Dialect

REPO = Path(__file__).resolve().parents[2]
ENV_PATH = REPO / ".env"
DEFAULT_SOCKET = str(Path.home() / ".local/share/nl2sql/mysql/mysql.sock")
DB_PREFIX = "nl2sql_"


@dataclass(frozen=True)
class Account:
    user: str
    privileges: tuple[str, ...]


TIER_ACCOUNTS: dict[str, Account] = {
    "read": Account("nl2sql_read", ("SELECT",)),
    "add": Account("nl2sql_add", ("SELECT", "INSERT")),
    "change": Account("nl2sql_change", ("SELECT", "UPDATE", "DELETE")),
    "ddl": Account(
        "nl2sql_ddl",
        ("SELECT", "INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "INDEX", "REFERENCES"),
    ),
}
ADMIN = Account("nl2sql_admin", ("ALL PRIVILEGES",))


def _key(account: str) -> str:
    return f"NL2SQL_MYSQL_{account.upper()}_PASSWORD"


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


def ensure_env(path: Path = ENV_PATH) -> dict[str, str]:
    """Load ``.env``, adding any missing MySQL settings with fresh random test passwords."""
    env = load_env(path)
    wanted = {"NL2SQL_MYSQL_SOCKET": DEFAULT_SOCKET}
    for name in ("root", "admin", *TIER_ACCOUNTS):
        wanted[_key(name)] = secrets.token_urlsafe(24)
    missing = {k: v for k, v in wanted.items() if k not in env}
    if missing:
        lines = [f"{k}={v}" for k, v in {**env, **missing}.items()]
        header = "# Local test settings for the private MySQL instance. Never commit this file.\n"
        _write_private(path, header + "\n".join(lines) + "\n")
        env.update(missing)
    return env


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically; the file is never readable by others."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def connect(
    account: str, env: dict[str, str], database: str | None = None, **kwargs: object
) -> pymysql.connections.Connection:
    """Connect over the local socket as ``root``, ``admin`` or a tier name. Multi-statement
    input stays off (PyMySQL's default client flags)."""
    user = {"root": "root", "admin": ADMIN.user}.get(account) or TIER_ACCOUNTS[account].user
    return pymysql.connect(
        unix_socket=env.get("NL2SQL_MYSQL_SOCKET", DEFAULT_SOCKET),
        user=user,
        password=env[_key(account)],
        database=database,
        charset="utf8mb4",
        autocommit=False,
        **kwargs,
    )


_ACCESS_DENIED = 1045


def _root(env: dict[str, str]) -> pymysql.connections.Connection:
    try:
        return connect("root", env)
    except pymysql.err.OperationalError as exc:
        if exc.args[0] != _ACCESS_DENIED:
            raise  # server down or another problem: never fall back to an empty password
    # First run only: the instance was initialised with an empty root password.
    con = pymysql.connect(unix_socket=env["NL2SQL_MYSQL_SOCKET"], user="root", password="")
    with con.cursor() as cur:
        cur.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (env[_key("root")],))
    con.commit()
    return con


def setup_accounts(env: dict[str, str]) -> None:
    con = _root(env)
    try:
        with con.cursor() as cur:
            for name, account in (("admin", ADMIN), *TIER_ACCOUNTS.items()):
                cur.execute(
                    f"CREATE USER IF NOT EXISTS '{account.user}'@'localhost' IDENTIFIED BY %s",
                    (env[_key(name)],),
                )
                # PASSWORD REQUIRE CURRENT: without it any account may change its own
                # password with no privilege at all (found by the MySQL attack suite, slice
                # 2.8c: with the gate bypassed, the read account changed its password).
                cur.execute(
                    f"ALTER USER '{account.user}'@'localhost' IDENTIFIED BY %s "
                    "WITH MAX_USER_CONNECTIONS 20 PASSWORD REQUIRE CURRENT",
                    (env[_key(name)],),
                )
                cur.execute(
                    f"REVOKE ALL PRIVILEGES, GRANT OPTION FROM '{account.user}'@'localhost'"
                )
                privileges = ", ".join(account.privileges)
                cur.execute(f"GRANT {privileges} ON `nl2sql\\_%`.* TO '{account.user}'@'localhost'")
        con.commit()
    finally:
        con.close()


def _check_name(database: str) -> None:
    # ASCII only: str.isalnum() accepts other scripts' letters (security review, 4.11)
    if not re.fullmatch(re.escape(DB_PREFIX) + r"[a-z0-9_]+", database):
        raise ValueError(
            f"only project databases ({DB_PREFIX}<letters, digits, _>) can be built or dropped"
        )
    if database.startswith(f"{DB_PREFIX}scratch_"):  # reserved: the startup sweep drops these
        raise ValueError(f"{DB_PREFIX}scratch_* names are reserved for preview copies")


def build_mysql(name: str, env: dict[str, str], database: str | None = None) -> str:
    """(Re)create the named sample database on MySQL as ``database`` (default nl2sql_<name>)."""
    target = database or f"{DB_PREFIX}{name}"
    _check_name(target)
    spec = sample_dbs.spec(name)
    con = connect("admin", env)
    try:
        with con.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{target}`")
            cur.execute(f"CREATE DATABASE `{target}` CHARACTER SET utf8mb4")
            cur.execute(f"USE `{target}`")
            for statement in sample_dbs.ddl(spec, Dialect.MYSQL):
                cur.execute(statement)
            for table in spec.tables:
                cur.executemany(sample_dbs.insert_sql(table, Dialect.MYSQL), table.rows)
        con.commit()
    finally:
        con.close()
    return target


def drop_mysql(database: str, env: dict[str, str]) -> None:
    _check_name(database)
    con = connect("admin", env)
    try:
        with con.cursor() as cur:
            cur.execute("SET SESSION lock_wait_timeout = 10")  # fail, never hang, on a held lock
            cur.execute(f"DROP DATABASE IF EXISTS `{database}`")
        con.commit()
    finally:
        con.close()


def main() -> int:  # pragma: no cover - one-off setup command
    env = ensure_env()
    setup_accounts(env)
    for name in sample_dbs.DATABASES:
        print(f"built {build_mysql(name, env)}")
    print(f"accounts: {ADMIN.user}, " + ", ".join(a.user for a in TIER_ACCOUNTS.values()))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
