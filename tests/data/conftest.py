"""Fixtures for the phase 3 data pipeline: a tiny Spider-style database built by the test
itself (fixed SQL written here, never model output)."""

import json
import sqlite3
from pathlib import Path

import pytest

SINGER_DDL = [
    "create table stadium (stadium_id integer primary key, name text, capacity integer)",
    "create table singer (singer_id integer primary key, name text, country text, age integer)",
    "create table concert (concert_id integer primary key, concert_name text, year text, "
    "stadium_id integer references stadium(stadium_id))",
    "create table singer_in_concert (concert_id integer references concert(concert_id), "
    "singer_id integer references singer(singer_id), primary key (concert_id, singer_id))",
]
SINGER_ROWS = [
    "insert into stadium values (1, 'Hampden', 52000), (2, 'Balmoor', 4000)",
    "insert into singer values (1, 'Joe Sharp', 'Netherlands', 52), (2, 'Timbaland', 'United "
    "States', 32), (3, 'Justin Brown', 'France', 29), (4, 'Rose White', 'France', 41)",
    "insert into concert values (1, 'Auditions', '2014', 1), (2, 'Super bootcamp', '2015', 2)",
    "insert into singer_in_concert values (1, 2), (1, 3), (2, 4)",
]


def build(path: Path, statements: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    try:
        for statement in statements:
            con.execute(statement)
        con.commit()
    finally:
        con.close()
    return path


@pytest.fixture
def singer_db(tmp_path: Path) -> Path:
    return build(tmp_path / "concert_singer.sqlite", SINGER_DDL + SINGER_ROWS)


@pytest.fixture
def spider_dir(tmp_path: Path) -> Path:
    """A miniature copy of the Spider layout: database/<db>/<db>.sqlite plus question files."""
    root = tmp_path / "spider_data"
    build(root / "database" / "concert_singer" / "concert_singer.sqlite", SINGER_DDL + SINGER_ROWS)
    questions = [
        ("How many singers do we have?", "SELECT count(*) FROM singer"),
        (
            "Show names of singers from France.",
            'SELECT name FROM singer WHERE country  =  "France"',
        ),
        ("Which singers are from Spain?", "SELECT name FROM singer WHERE country = 'Spain'"),
        ("List stadium names and capacity.", "SELECT name ,  capacity FROM stadium"),
        ("Bad query", "SELECT nonsense FROM nowhere"),
        ("Delete singers", "DELETE FROM singer"),
    ]
    rows = [{"db_id": "concert_singer", "question": q, "query": s} for q, s in questions]
    (root / "train_spider.json").write_text(json.dumps(rows), encoding="utf-8")
    (root / "train_others.json").write_text("[]", encoding="utf-8")
    return root
