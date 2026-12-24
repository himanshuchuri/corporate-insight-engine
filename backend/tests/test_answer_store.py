"""Checks the saved answers on SQLite, and on PostgreSQL when TEST_DATABASE_URL is set.

    TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/test pytest tests/test_answer_store.py

The PostgreSQL run empties the `answers` table first, so use a throwaway database.
"""

import os
import sys
from types import ModuleType

import pytest

CITES = [{"type": "citation", "label": "AAPL FY2024, p. 25", "filename": "a.pdf", "page": 25, "ticker": "AAPL", "fiscal_year": 2024}]
BACKENDS = ["sqlite", "postgres"]


@pytest.fixture(params=BACKENDS)
def store(request, monkeypatch, tmp_path):
    url = os.getenv("TEST_DATABASE_URL")
    if request.param == "postgres" and not url:
        pytest.skip("Set TEST_DATABASE_URL to run the PostgreSQL checks")

    db = ModuleType("pineconde_vector_db")
    db.indexed = []
    db.index_question = lambda question_id, text: db.indexed.append((question_id, text))
    db.similar = []
    db.find_similar_questions = lambda text, top_k=3: db.similar
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    monkeypatch.delitem(sys.modules, "answer_store", raising=False)
    import answer_store

    answer_store.db = db
    monkeypatch.delenv("DATABASE_URL", raising=False)
    if request.param == "postgres":
        monkeypatch.setenv("DATABASE_URL", url)
        with answer_store._connect() as connection:
            connection.execute("TRUNCATE answers RESTART IDENTITY")
            connection.commit()
    else:
        monkeypatch.setenv("CHAT_DB_PATH", str(tmp_path / "answers.sqlite3"))
    yield answer_store
    sys.modules.pop("answer_store", None)


def count_of(store, question):
    with store._connect() as connection:
        row = connection.execute(
            "SELECT ask_count FROM answers WHERE normalized_question = ?",
            (store.normalize(question),),
        ).fetchone()
    return row["ask_count"]


def test_exact_match_ignores_capitals_and_punctuation_and_counts(store):
    store.save("What were Apple's net sales?", "$391,035 million", CITES)
    found = store.find("WHAT were apples NET sales")
    assert found == {"answer": "$391,035 million", "citations": CITES}
    assert count_of(store, "what were apples net sales") == 2
    assert store.find("something else") is None


def test_saving_again_replaces_the_answer_and_keeps_the_count(store):
    store.save("Apple sales?", "old", CITES)
    store.find("apple sales")
    store.save("apple sales", "new", CITES)
    assert store.find("Apple sales")["answer"] == "new"
    assert count_of(store, "apple sales") == 3


def test_company_year_and_date_are_stored(store):
    store.save("Apple sales?", "x", CITES)
    with store._connect() as connection:
        row = connection.execute("SELECT * FROM answers").fetchone()
    assert (row["companies"], row["fiscal_years"]) == ("AAPL", "2024")
    assert row["created_at"]


def test_most_asked_orders_by_count(store):
    store.save("First question", "a", CITES)
    store.save("Second question", "b", CITES)
    store.find("second question")
    store.find("second question")
    assert store.most_asked(5) == ["Second question", "First question"]
    assert store.most_asked(1) == ["Second question"]


def test_similar_match_needs_a_close_score_and_the_same_numbers(store):
    store.save("What was Apple's revenue in 2024?", "ans", CITES)
    stored = "what was apples revenue in 2024"
    store.db.similar = [(1, 0.7, stored)]
    assert store.find("Apple revenue 2024")["answer"] == "ans"
    store.db.similar = [(1, 0.7, stored)]
    assert store.find("Apple revenue 2023") is None
    store.db.similar = [(1, 0.3, stored)]
    assert store.find("Apple earnings") is None


@pytest.mark.parametrize(
    "saved, asked, reused",
    [
        ("What was Apple's revenue in 2024?", "apples total sales, fiscal 2024", True),
        ("What was AAPL revenue in 2024?", "aapl revenue FY2024", True),
        ("Compare Apple and Tesla revenue", "Tesla revenue compared to Apple's", True),
        ("What was Apple's revenue in 2024?", "What was Tesla's revenue in 2024?", False),
        ("What was Apple's revenue in 2024?", "Compare Apple and Tesla revenue in 2024", False),
        ("Compare Apple and Tesla revenue in 2024", "Apple revenue 2024", False),
        ("What was Apple's revenue in 2024?", "What was the revenue in 2024?", False),
        ("What was ON revenue in 2024?", "What was IT revenue in 2024?", False),
        ("What was Macy's revenue in 2024?", "What was Target's revenue in 2024?", False),
    ],
)
def test_similar_match_needs_the_same_companies(store, saved, asked, reused):
    store.save(saved, "ans", CITES)
    store.db.similar = [(1, 0.99, store.normalize(saved))]
    assert (store.find(asked) is not None) == reused


def test_a_different_company_does_not_hide_a_later_match(store):
    store.save("Tesla revenue in 2024", "tesla", CITES)
    store.save("Apple revenue in 2024", "apple", CITES)
    store.db.similar = [(1, 0.9, "tesla revenue in 2024"), (2, 0.8, "apple revenue in 2024")]
    assert store.find("What was Apple's revenue in 2024?")["answer"] == "apple"


def test_an_id_that_now_belongs_to_another_question_is_ignored(store):
    store.save("What was Apple's revenue in 2024?", "ans", CITES)
    # Pinecone remembers id 1 under different text, as after a move to a new database.
    store.db.similar = [(1, 0.9, "what was teslas revenue in 2024")]
    assert store.find("Tesla revenue 2024") is None


def test_saved_questions_go_to_the_similar_question_index(store):
    store.save("What was Apple's revenue in 2024?", "ans", CITES)
    assert store.db.indexed == [(1, "what was apples revenue in 2024")]
