"""Smoke tests for the project scaffold (phase 0, slice 0.1)."""

import re
import sqlite3
from collections.abc import Callable

import nl2sql

# PEP 440 release segment with optional pre/post/dev parts, enough for our own versions.
_VERSION_RE = re.compile(r"^\d+(\.\d+)*((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?$")


def test_package_imports() -> None:
    assert nl2sql.__name__ == "nl2sql"


def test_version_is_pep440() -> None:
    assert _VERSION_RE.match(nl2sql.__version__)


def test_sqlite_version_at_least_spike_version(
    record_property: Callable[[str, object], None],
) -> None:
    # The safety design (PLAN.md §4.5) was tested on SQLite 3.53.1. If the interpreter
    # changes and brings an older SQLite, this fails on purpose.
    record_property("sqlite_version", sqlite3.sqlite_version)
    assert sqlite3.sqlite_version_info >= (3, 53)
