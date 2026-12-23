"""Checks the chat against stand-ins for Claude and Pinecone. No API key is needed."""

import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

PASSAGE = {
    "chunk_text": "Total net sales were $391,035 million.",
    "ticker": "AAPL",
    "filing_year": 2024.0,
    "fiscal_year": 2024.0,
    "page_start": 25.0,
    "page_end": 26.0,
    "source_file": "AAPL_2024_10K.pdf",
}


class FakeStream:
    def __init__(self, events, stop_reason, content):
        self.events = events
        self.message = SimpleNamespace(stop_reason=stop_reason, content=content)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def __iter__(self):
        return iter(self.events)

    def get_final_message(self):
        return self.message


def search_turn(**arguments):
    block = SimpleNamespace(
        type="tool_use",
        id="tool_1",
        input={"ticker": None, "fiscal_year": None, **arguments},
    )
    return FakeStream([], "tool_use", [block])


def answer_turn():
    source = SimpleNamespace(
        source="AAPL_2024_10K.pdf#page=25", title="AAPL FY2024, pp. 25-26"
    )
    events = [
        SimpleNamespace(type="text", text="$391,035 million"),
        SimpleNamespace(type="citation", citation=source),
    ]
    return FakeStream(events, "end_turn", [])


@pytest.fixture
def chat(monkeypatch):
    # The real module needs a Pinecone key, so swap it before importing chat.
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *args, **kwargs: [PASSAGE]
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    monkeypatch.delitem(sys.modules, "chat", raising=False)
    import chat

    yield chat
    sys.modules.pop("chat", None)


def run(chat, monkeypatch, turns):
    """Answers a question with the given turns. Returns the events and requests."""
    requests = []

    def stream(**request):
        # Copied, because the message list grows after this request.
        requests.append({**request, "messages": list(request["messages"])})
        return turns.pop(0)

    client = SimpleNamespace(api_key="test", messages=SimpleNamespace(stream=stream))
    monkeypatch.setattr(chat.anthropic, "Anthropic", lambda: client)
    question = [{"role": "user", "content": "What were Apple's net sales?"}]
    return list(chat.answer(question, ["AAPL_2024_10K.pdf"])), requests


def test_searches_then_answers_with_a_page_citation(chat, monkeypatch):
    searches = []

    def search(query, **filters):
        searches.append((query, filters))
        return [PASSAGE]

    monkeypatch.setattr(chat.db, "search_filings", search)
    turns = [search_turn(query="net sales", ticker="AAPL", fiscal_year=2024), answer_turn()]
    events, requests = run(chat, monkeypatch, turns)

    assert searches == [("net sales", {"ticker": "AAPL", "fiscal_year": 2024, "top_k": 8})]
    assert events == [
        {"type": "status", "text": "Searching AAPL 2024: net sales"},
        {"type": "text", "text": "$391,035 million"},
        {
            "type": "citation",
            "label": "AAPL FY2024, pp. 25-26",
            "filename": "AAPL_2024_10K.pdf",
            "page": 25,
        },
        {"type": "done"},
    ]
    tool_result = requests[1]["messages"][-1]["content"][0]
    assert tool_result["tool_use_id"] == "tool_1"
    assert tool_result["content"][0]["source"] == "AAPL_2024_10K.pdf#page=25"
    assert tool_result["content"][0]["title"] == "AAPL FY2024, pp. 25-26"
    json.dumps(tool_result)


def test_stops_searching_after_the_limit(chat, monkeypatch):
    turns = [search_turn(query="x") for _ in range(chat.MAX_SEARCH_ROUNDS)]
    events, requests = run(chat, monkeypatch, [*turns, answer_turn()])
    choices = [request["tool_choice"]["type"] for request in requests]
    assert choices == ["auto"] * chat.MAX_SEARCH_ROUNDS + ["none"]
    assert events[-1] == {"type": "done"}


def test_no_passages_is_reported_to_claude(chat, monkeypatch):
    monkeypatch.setattr(chat.db, "search_filings", lambda *args, **kwargs: [])
    _, requests = run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    result = requests[1]["messages"][-1]["content"][0]["content"]
    assert result[0]["text"].startswith("No passages found")


def test_failed_search_gives_a_readable_error(chat, monkeypatch):
    def search(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(chat.db, "search_filings", search)
    events, _ = run(chat, monkeypatch, [search_turn(query="x")])
    assert events[-1]["type"] == "error"
    assert "secret detail" not in events[-1]["text"]


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "something_new"])
def test_unfinished_answers_end_with_an_error(chat, monkeypatch, reason):
    events, _ = run(chat, monkeypatch, [FakeStream([], reason, [])])
    assert [event["type"] for event in events] == ["error"]
