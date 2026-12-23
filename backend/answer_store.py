"""Remembers good answers in a SQLite file, so a repeated question costs nothing.

A question is matched in two steps: first by its exact words (ignoring capitals
and punctuation), then by meaning through a separate Pinecone namespace, so
"Apple revenue 2024" can find "What was Apple's revenue in 2024?".
"""

import json
import logging
import os
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

import pineconde_vector_db as db

logger = logging.getLogger(__name__)
load_dotenv()

DEFAULT_DB_PATH = Path(__file__).parent / "data" / "answers.sqlite3"
SIMILAR_MIN_SCORE = float(os.getenv("SIMILAR_QUESTION_MIN_SCORE", "0.6"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    normalized_question TEXT NOT NULL UNIQUE,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    citations TEXT NOT NULL,
    companies TEXT NOT NULL,
    fiscal_years TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_asked_at TEXT NOT NULL,
    ask_count INTEGER NOT NULL DEFAULT 1
)
"""


def normalize(question: str) -> str:
    """Lower case, no punctuation, single spaces: "Apple's Sales?" -> "apples sales"."""
    text = unicodedata.normalize("NFKC", question).lower()
    text = re.sub(r"[^\w\s]", "", text)
    return " ".join(text.split())


def _numbers(normalized: str) -> set[str]:
    return set(re.findall(r"\d+", normalized))


def _connect() -> sqlite3.Connection:
    path = Path(os.getenv("CHAT_DB_PATH") or DEFAULT_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute(_SCHEMA)
    return connection


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _to_result(row: sqlite3.Row) -> dict:
    return {
        "answer": row["answer"],
        "citations": json.loads(row["citations"]),
    }


def _bump(connection: sqlite3.Connection, row_id: int) -> None:
    connection.execute(
        "UPDATE answers SET ask_count = ask_count + 1, last_asked_at = ? WHERE id = ?",
        (_now(), row_id),
    )
    connection.commit()


def find(question: str) -> dict | None:
    """
    Returns {"answer", "citations"} for a question asked before and counts it as
    asked again. Returns None when nothing matches.
    """
    normalized = normalize(question)
    if not normalized:
        return None
    with _connect() as connection:
        row = connection.execute(
            "SELECT * FROM answers WHERE normalized_question = ?", (normalized,)
        ).fetchone()
        if row is None:
            row = _find_similar(connection, normalized)
        if row is None:
            return None
        _bump(connection, row["id"])
        return _to_result(row)


def _find_similar(connection: sqlite3.Connection, normalized: str) -> sqlite3.Row | None:
    try:
        matches = db.find_similar_questions(normalized, top_k=3)
    except Exception:
        logger.exception("Similar-question search failed")
        return None
    for question_id, score in matches:
        if score < SIMILAR_MIN_SCORE:
            continue
        row = connection.execute(
            "SELECT * FROM answers WHERE id = ?", (question_id,)
        ).fetchone()
        # "Apple revenue 2023" is close in meaning to "Apple revenue 2024" but has
        # a different answer, so every number has to match.
        if row and _numbers(row["normalized_question"]) == _numbers(normalized):
            return row
    return None


def save(question: str, answer: str, citations: list[dict]) -> None:
    """Stores a good answer with its page links, companies and fiscal years."""
    normalized = normalize(question)
    companies = sorted({c["ticker"] for c in citations if c.get("ticker")})
    years = sorted({str(c["fiscal_year"]) for c in citations if c.get("fiscal_year")})
    now = _now()
    with _connect() as connection:
        row = connection.execute(
            "SELECT id FROM answers WHERE normalized_question = ?", (normalized,)
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE answers SET answer = ?, citations = ?, companies = ?, "
                "fiscal_years = ?, last_asked_at = ? WHERE id = ?",
                (answer, json.dumps(citations), ",".join(companies), ",".join(years), now, row["id"]),
            )
            row_id = row["id"]
        else:
            row_id = connection.execute(
                "INSERT INTO answers (normalized_question, question, answer, citations, "
                "companies, fiscal_years, created_at, last_asked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (normalized, question.strip(), answer, json.dumps(citations),
                 ",".join(companies), ",".join(years), now, now),
            ).lastrowid
        connection.commit()
    try:
        db.index_question(row_id, normalized)
    except Exception:
        logger.exception("Couldn't add the question to the similar-question index")


def most_asked(limit: int = 5) -> list[str]:
    """The questions asked most often, most asked first."""
    with _connect() as connection:
        rows = connection.execute(
            "SELECT question FROM answers ORDER BY ask_count DESC, last_asked_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [row["question"] for row in rows]
