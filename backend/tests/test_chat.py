"""Checks the chat against stand-ins for Gemini and Pinecone. No API key is needed."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

from google.genai import types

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


def part(text=None, call=None):
    return types.Part(
        text=text,
        function_call=types.FunctionCall(name="search_filings", args=call) if call else None,
    )


def turn(*parts, finish="STOP"):
    """One streamed Gemini response, in a single chunk."""
    candidate = types.Candidate(
        content=types.Content(role="model", parts=list(parts)), finish_reason=finish
    )
    return [types.GenerateContentResponse(candidates=[candidate])]


def search_turn(**arguments):
    return turn(part(call={"ticker": None, "fiscal_year": None, **arguments}))


def answer_turn():
    return turn(part(text="$391,035 million [S1]"))


@pytest.fixture
def chat(monkeypatch, tmp_path):
    # The real module needs a Pinecone key, so swap it before importing chat.
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *args, **kwargs: [PASSAGE]
    db.indexed_questions = []
    db.index_question = lambda question_id, text: db.indexed_questions.append(
        (question_id, text)
    )
    db.similar = []
    db.find_similar_questions = lambda text, top_k=3: db.similar
    monkeypatch.setenv("CHAT_DB_PATH", str(tmp_path / "answers.sqlite3"))
    monkeypatch.delitem(sys.modules, "answer_store", raising=False)
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    monkeypatch.delitem(sys.modules, "chat", raising=False)
    monkeypatch.delenv("AI_BASE_URL", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    import chat

    # Importing chat loads .env, so real keys must be removed afterwards.
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "CHAT_PROVIDER"):
        monkeypatch.delenv(name, raising=False)

    yield chat
    sys.modules.pop("chat", None)
    sys.modules.pop("answer_store", None)


def ask(chat, monkeypatch, plan, pieces, finish_reason="stop"):
    """Asks a question. Returns the events and the requests sent to the AI."""
    requests = []

    def stream(**request):
        # Copied, because the contents list grows after this request.
        requests.append({**request, "contents": list(request["contents"])})
        return iter(turns.pop(0))

    client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream))
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(chat.genai, "Client", lambda **_: client)
    return ask(chat, "What were Apple's net sales?"), requests


def ask(chat, text):
    question = [{"role": "user", "content": text}]
    return list(chat.answer(question, ["AAPL_2024_10K.pdf"]))



def plan(**search):
    return json.dumps({"searches": [{"query": "total revenues", **search}]})


def test_answers_with_a_page_citation(chat, monkeypatch):
    events, requests = ask(
        chat, monkeypatch, plan(ticker="TSLA", fiscal_year=2024), ["$96,773 million [", "1]", "."]
    )
    assert events == [
        {"type": "status", "text": "Searching AAPL 2024: net sales"},
        {"type": "text", "text": "$391,035 million "},
        {
            "type": "citation",
            "label": "AAPL FY2024, pp. 25-26",
            "filename": "AAPL_2024_10K.pdf",
            "page": 25,
            "ticker": "AAPL",
            "fiscal_year": 2024,
        },
        {"type": "done"},
    ]
    response = requests[1]["contents"][-1].parts[0].function_response
    assert response.response["result"].startswith("[S1] AAPL FY2024, pp. 25-26")


def test_stops_searching_after_the_limit(chat, monkeypatch):
    turns = [search_turn(query="x") for _ in range(chat.MAX_SEARCH_ROUNDS)]
    events, requests = run(chat, monkeypatch, [*turns, answer_turn()])
    modes = [r["config"].tool_config.function_calling_config.mode for r in requests]
    assert modes == ["AUTO"] * chat.MAX_SEARCH_ROUNDS + ["NONE"]
    assert events[-1] == {"type": "done"}


def test_no_passages_is_reported_to_gemini(chat, monkeypatch):
    monkeypatch.setattr(chat.db, "search_filings", lambda *args, **kwargs: [])
    _, requests = run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    response = requests[1]["contents"][-1].parts[0].function_response
    assert response.response["result"].startswith("No passages found")


def test_failed_search_gives_a_readable_error(chat, monkeypatch):
    def search(*args):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(chat.db, "search_filings", search)
    events, _ = ask(chat, monkeypatch, plan(), ["ok"])
    assert events[-1]["type"] == "error"
    assert "secret detail" not in events[-1]["text"]


@pytest.mark.parametrize("reason", ["SAFETY", "MAX_TOKENS"])
def test_unfinished_answers_end_with_an_error(chat, monkeypatch, reason):
    events, _ = run(chat, monkeypatch, [turn(part(text="Par"), finish=reason)])
    assert events[-1]["type"] == "error"


def test_missing_key_is_reported(chat, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    events = list(chat.answer([{"role": "user", "content": "hi"}], [], "gemini"))
    assert "GEMINI_API_KEY" in events[0]["text"]
    events = list(chat.answer([{"role": "user", "content": "hi"}], [], "claude"))
    assert "ANTHROPIC_API_KEY" in events[0]["text"]


def test_a_repeated_question_is_answered_from_the_saved_answer(chat, monkeypatch):
    first, _ = run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    # No turns are left, so a call to Gemini would fail.
    client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=None))
    monkeypatch.setattr(chat.genai, "Client", lambda **_: client)

    again = ask(chat, "WHAT were apple's NET sales")
    assert again[0] == {"type": "text", "text": "$391,035 million"}
    assert again[1]["page"] == 25
    assert again[-1] == {"type": "done", "cached": True}
    assert [e["type"] for e in again] == ["text", "citation", "done"]

    import answer_store

    assert answer_store.most_asked() == ["What were Apple's net sales?"]
    with answer_store._connect() as connection:
        row = connection.execute("SELECT * FROM answers").fetchone()
    assert row["ask_count"] == 2
    assert (row["companies"], row["fiscal_years"]) == ("AAPL", "2024")


def test_answers_without_a_citation_are_not_saved(chat, monkeypatch):
    run(chat, monkeypatch, [turn(part(text="I don't know."))])
    import answer_store

    assert answer_store.most_asked() == []


def test_follow_up_questions_are_not_saved_or_replayed(chat, monkeypatch):
    run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    follow_up = [
        {"role": "user", "content": "What were Apple's net sales?"},
        {"role": "assistant", "content": "$391,035 million"},
        {"role": "user", "content": "And its profit?"},
    ]
    client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content_stream=lambda **_: iter(turn(part(text="No data.")))
        )
    )
    monkeypatch.setattr(chat.genai, "Client", lambda **_: client)
    events = list(chat.answer(follow_up, []))
    assert events[0] == {"type": "text", "text": "No data."}
    import answer_store

    assert answer_store.most_asked() == ["What were Apple's net sales?"]


def test_similar_wording_matches_but_not_a_different_year(chat, monkeypatch):
    run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    chat.db.similar = [(1, 0.95)]
    same = ask(chat, "Apple net sales")
    assert same[-1] == {"type": "done", "cached": True}

    # Close in meaning, but another year has another answer: ask Gemini instead.
    other_year = "What were Apple's net sales in 2023?"
    client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content_stream=lambda **_: iter(turn(part(text="Elsewhere.")))
        )
    )
    monkeypatch.setattr(chat.genai, "Client", lambda **_: client)
    assert ask(chat, other_year)[0] == {"type": "text", "text": "Elsewhere."}

    chat.db.similar = [(1, 0.5)]
    assert ask(chat, "Something else")[0]["text"] == "Elsewhere."


def test_saved_questions_go_to_the_similar_question_index(chat, monkeypatch):
    run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    assert chat.db.indexed_questions == [(1, "what were apples net sales")]


def test_a_broken_database_does_not_stop_answers(chat, monkeypatch):
    monkeypatch.setenv("CHAT_DB_PATH", "/proc/nope/answers.sqlite3")
    events, _ = run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    assert events[-1] == {"type": "done"}


def test_providers_are_listed_by_their_keys(chat, monkeypatch):
    assert chat.available_providers() == []
    monkeypatch.setenv("CLAUDE_API_KEY", "k")
    assert [p["id"] for p in chat.available_providers()] == ["claude"]
    assert chat.default_provider() == "claude"
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert [p["id"] for p in chat.available_providers()] == ["gemini", "claude"]
    assert chat.default_provider() == "gemini"
    monkeypatch.setenv("CHAT_PROVIDER", "claude")
    assert chat.default_provider() == "claude"
    monkeypatch.setenv("CHAT_PROVIDER", "nonsense")
    assert chat.default_provider() == "gemini"


class FakeClaudeStream:
    def __init__(self, texts, stop_reason, content):
        self.text_stream = iter(texts)
        self.message = SimpleNamespace(stop_reason=stop_reason, content=content)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get_final_message(self):
        return self.message


def run_claude(chat, monkeypatch, turns):
    requests = []

    def stream(**request):
        requests.append({**request, "messages": list(request["messages"])})
        return turns.pop(0)

    client = SimpleNamespace(messages=SimpleNamespace(stream=stream))
    monkeypatch.setenv("CLAUDE_API_KEY", "test")
    monkeypatch.setattr(chat.anthropic, "Anthropic", lambda **_: client)
    question = [{"role": "user", "content": "What were Apple's net sales?"}]
    return list(chat.answer(question, [], "claude")), requests


def test_claude_searches_then_answers_with_a_page_citation(chat, monkeypatch):
    call = SimpleNamespace(
        type="tool_use", id="t1", input={"query": "net sales", "ticker": "AAPL", "fiscal_year": 2024}
    )
    turns = [
        FakeClaudeStream([], "tool_use", [call]),
        FakeClaudeStream(["$391,035 mil", "lion [S", "1]"], "end_turn", []),
    ]
    events, requests = run_claude(chat, monkeypatch, turns)
    assert events == [
        {"type": "status", "text": "Searching AAPL 2024: net sales"},
        {"type": "text", "text": "$391,035 mil"},
        {"type": "text", "text": "lion "},
        {
            "type": "citation",
            "label": "AAPL FY2024, pp. 25-26",
            "filename": "AAPL_2024_10K.pdf",
            "page": 25,
            "ticker": "AAPL",
            "fiscal_year": 2024,
        },
        {"type": "done"},
    ]
    result = requests[1]["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "t1"
    assert result["content"].startswith("[S1] AAPL FY2024, pp. 25-26")


def test_claude_stops_searching_after_the_limit(chat, monkeypatch):
    call = SimpleNamespace(type="tool_use", id="t", input={"query": "x"})
    turns = [FakeClaudeStream([], "tool_use", [call]) for _ in range(chat.MAX_SEARCH_ROUNDS)]
    turns.append(FakeClaudeStream(["Done."], "end_turn", []))
    events, requests = run_claude(chat, monkeypatch, turns)
    choices = [r["tool_choice"]["type"] for r in requests]
    assert choices == ["auto"] * chat.MAX_SEARCH_ROUNDS + ["none"]
    assert events[-1] == {"type": "done"}


def test_an_unknown_provider_is_refused(chat):
    events = list(chat.answer([{"role": "user", "content": "hi"}], [], "other"))
    assert events == [{"type": "error", "text": "Unknown AI provider."}]
