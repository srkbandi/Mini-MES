"""Database connection helpers."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = Path(__file__).resolve().parent.parent / "schema.sql"
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "mes.db"


def connect(path: str | Path = DEFAULT_DB) -> sqlite3.Connection:
    """Open the database with foreign keys on and rows as dicts."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA.read_text())
    conn.commit()


def now_iso(ts: datetime | None = None) -> str:
    return (ts or datetime.now()).isoformat(timespec="seconds")
