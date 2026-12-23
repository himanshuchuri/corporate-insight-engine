"""
Copies saved answers from the local SQLite file into PostgreSQL, keeping their ids
so the similar-question index in Pinecone still points at the right rows.

    DATABASE_URL=postgresql://user:pass@host:5432/db python -m scripts.migrate_answers
    python -m scripts.migrate_answers --sqlite path/to/answers.sqlite3

Run from the backend/ directory. Safe to run twice: rows that already exist are
left alone.
"""
import argparse
import os
import sqlite3
import sys

import psycopg

import answer_store

COLUMNS = (
    "id, normalized_question, question, answer, citations, companies, "
    "fiscal_years, created_at, last_asked_at, ask_count"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sqlite", default=os.getenv("CHAT_DB_PATH") or answer_store.DEFAULT_DB_PATH)
    args = parser.parse_args()

    url = os.getenv("DATABASE_URL")
    if not url:
        print("Set DATABASE_URL to the PostgreSQL address first.", file=sys.stderr)
        return 1
    if not os.path.exists(args.sqlite):
        print(f"No SQLite file at {args.sqlite}.", file=sys.stderr)
        return 1

    source = sqlite3.connect(args.sqlite)
    rows = source.execute(f"SELECT {COLUMNS} FROM answers ORDER BY id").fetchall()
    source.close()

    with answer_store._connect() as target:  # creates the table if needed
        before = target.execute("SELECT COUNT(*) AS n FROM answers").fetchone()["n"]
        for row in rows:
            target.execute(
                f"INSERT INTO answers ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT DO NOTHING",
                row,
            )
        # New rows must get ids above the copied ones.
        target.execute(
            "SELECT setval(pg_get_serial_sequence('answers', 'id'), "
            "(SELECT COALESCE(MAX(id), 1) FROM answers))"
        )
        target.commit()
        after = target.execute("SELECT COUNT(*) AS n FROM answers").fetchone()["n"]
    print(f"Read {len(rows)} answers. Rows in PostgreSQL: {before} -> {after}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
