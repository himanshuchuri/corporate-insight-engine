"""Checks the chat against stand-ins for the AI and Pinecone. No API key is needed."""

import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Named by filing year, so its stored fiscal year is one too high.
TESLA = {
    "chunk_text": "TSLA 10-K, fiscal year 2024, 7: MD&A\nTotal revenues were $96,773 million.",
    "ticker": "TSLA",
    "fiscal_year": 2024.0,
    "period_end": "2023-12-31",
    "section_title": "MD&A",
    "page_start": 39.0,
    "page_end": 40.0,
    "chunk_index": 7.0,
    "source_file": "TSLA_2024_10K.pdf",
}
CITATION = {
    "type": "citation",
    "label": "TSLA FY2023, pp. 39-40",
    "filename": "TSLA_2024_10K.pdf",
    "page": 39,
}


@pytest.fixture
def chat(monkeypatch):
    # The real module connects to Pinecone on import, so swap it out first.
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *args: [TESLA]
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    monkeypatch.delitem(sys.modules, "chat", raising=False)
    monkeypatch.delenv("AI_BASE_URL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    import chat

    yield chat
    sys.modules.pop("chat", None)


def ask(chat, monkeypatch, plan, pieces, finish_reason="stop"):
    """Asks a question. Returns the events and the requests sent to the AI."""
    requests = []

    def create(**request):
        requests.append(request)
        if not request.get("stream"):
            message = SimpleNamespace(content=plan)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])
        reasons = [None] * (len(pieces) - 1) + [finish_reason]
        return [
            SimpleNamespace(
                choices=[
                    SimpleNamespace(delta=SimpleNamespace(content=p), finish_reason=r)
                ]
            )
            for p, r in zip(pieces, reasons)
        ]

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setattr(chat.openai, "OpenAI", lambda **_: client)
    question = [{"role": "user", "content": "What was Tesla's revenue?"}]
    return list(chat.answer(question, ["TSLA_2024_10K.pdf"])), requests


def plan(**search):
    return json.dumps({"searches": [{"query": "total revenues", **search}]})


def test_answers_with_a_page_citation(chat, monkeypatch):
    events, requests = ask(
        chat, monkeypatch, plan(ticker="TSLA", fiscal_year=2024), ["$96,773 million [", "1]", "."]
    )
    assert events == [
        {"type": "status", "text": "Searching TSLA 2024: total revenues"},
        {"type": "text", "text": "$96,773 million"},
        CITATION,
        {"type": "text", "text": "."},
        {"type": "done"},
    ]
    assert "TSLA 2024" in requests[0]["messages"][0]["content"]


def test_the_ai_sees_the_real_year_and_not_the_file_name_year(chat, monkeypatch):
    _, requests = ask(chat, monkeypatch, plan(), ["ok"])
    prompt = requests[1]["messages"][-1]["content"]
    assert "[1] TSLA 10-K, fiscal year ended 2023-12-31, MD&A\nTotal revenues" in prompt
    assert "fiscal year 2024" not in prompt


@pytest.mark.parametrize("size", [1, 2, 3, 100])
def test_marks_survive_any_split(chat, size):
    text = "Up 5% [1, 2] and [see note] [9].\n- Next [2][1]"
    pieces = [text[i : i + size] for i in range(0, len(text), size)]
    events = list(chat._to_events(pieces, [TESLA, TESLA]))
    joined = "".join("#" if e["type"] == "citation" else e["text"] for e in events)
    assert joined == "Up 5%## and [see note].\n- Next##"


def test_searches_other_years_when_a_year_has_no_passages(chat, monkeypatch):
    calls = []

    def search(query, ticker=None, fiscal_year=None):
        calls.append((ticker, fiscal_year))
        return [] if fiscal_year else [TESLA]

    monkeypatch.setattr(chat.db, "search_filings", search)
    ask(chat, monkeypatch, plan(ticker="tsla", fiscal_year=2022), ["ok"])
    assert calls == [("TSLA", 2022), ("TSLA", None)]


def test_unusable_plan_searches_for_the_question(chat, monkeypatch):
    events, _ = ask(chat, monkeypatch, "Sure! Here are", ["ok"])
    assert events[0]["text"] == "Searching all filings: What was Tesla's revenue?"
    assert events[-1] == {"type": "done"}


def test_failed_search_gives_a_readable_error(chat, monkeypatch):
    def search(*args):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(chat.db, "search_filings", search)
    events, _ = ask(chat, monkeypatch, plan(), ["ok"])
    assert events[-1]["type"] == "error"
    assert "secret detail" not in events[-1]["text"]


@pytest.mark.parametrize("reason", ["length", "content_filter", None])
def test_unfinished_answers_end_with_an_error(chat, monkeypatch, reason):
    events, _ = ask(chat, monkeypatch, plan(), ["Part"], reason)
    assert events[-1]["type"] == "error"


def test_missing_key_is_explained(chat, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    question = [{"role": "user", "content": "Hi"}]
    events = list(chat.answer(question, []))
    assert events == [
        {
            "type": "error",
            "text": "Add GEMINI_API_KEY to your .env file, then restart the backend.",
        }
    ]


def test_search_returns_every_field_the_chat_uses(monkeypatch):
    import pinecone

    client = SimpleNamespace(has_index=lambda name: True, Index=lambda name: None)
    monkeypatch.setenv("PINECONE_API_KEY", "test")
    monkeypatch.setattr(pinecone, "Pinecone", lambda *args, **kwargs: client)
    monkeypatch.delitem(sys.modules, "pineconde_vector_db", raising=False)
    import pineconde_vector_db as db

    monkeypatch.delitem(sys.modules, "pineconde_vector_db")
    assert set(TESLA) <= set(db.SEARCH_FIELDS)
