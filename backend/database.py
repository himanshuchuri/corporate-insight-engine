"""One connection helper for SQLite (local) and PostgreSQL (cloud, DATABASE_URL).

Used by the saved answers (answer_store.py) and the download jobs (jobs.py).
Queries are written once with `?` placeholders and rows are read by column name.
"""

import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

DEFAULT_DB_PATH = Path(__file__).parent / "data" / "answers.sqlite3"

# Tables already created by this process, so each call doesn't repeat the DDL.
_ready: set[str] = set()


def database_url() -> str | None:
    return os.getenv("DATABASE_URL") or None


class Connection:
    """
    One connection that runs the same SQL on both databases. `?` placeholders
    are changed to `%s` for PostgreSQL.
    """

    def __init__(self, sqlite_schema: str, postgres_schema: str):
        url = database_url()
        self.postgres = url is not None
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row

            self.raw = psycopg.connect(url, row_factory=dict_row, connect_timeout=5)
            key, schema = url, postgres_schema
        else:
            path = Path(os.getenv("CHAT_DB_PATH") or DEFAULT_DB_PATH)
            path.parent.mkdir(parents=True, exist_ok=True)
            self.raw = sqlite3.connect(path)
            self.raw.row_factory = sqlite3.Row
            key, schema = str(path), sqlite_schema
        ready_key = f"{key}|{schema}"
        if ready_key not in _ready:
            self.execute(schema)
            self.commit()
            _ready.add(ready_key)

    def execute(self, sql: str, params: tuple = ()):
        if self.postgres:
            sql = sql.replace("?", "%s")
        return self.raw.execute(sql, params)

    def commit(self) -> None:
        self.raw.commit()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type:
            self.raw.rollback()
        self.raw.close()
        return False


def connect(sqlite_schema: str, postgres_schema: str) -> Connection:
    return Connection(sqlite_schema, postgres_schema)
