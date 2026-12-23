"""Checks the chat against stand-ins for Gemini and Pinecone. No API key is needed."""

import json
import sys
from types import ModuleType, SimpleNamespace

from google.genai import types

import pytest

from fiscal import hit_fiscal_year

PASSAGE = {
    "chunk_text": "Total net sales were $391,035 million.",
    "ticker": "AAPL",
    "filing_year": 2024.0,
    "fiscal_year": 2024.0,
    "page_start": 25.0,
    "page_end": 26.0,
    "source_file": "AAPL_2024_10K.pdf",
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
    import chat

    # Importing chat loads .env, so real keys must be removed afterwards.
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "BEDROCK_MODEL", "CHAT_PROVIDER", "IS_LOCAL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)

    yield chat
    sys.modules.pop("chat", None)
    sys.modules.pop("answer_store", None)


def run(chat, monkeypatch, turns):
    """Answers a question with the given turns. Returns the events and requests."""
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
    def search(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(chat.db, "search_filings", search)
    events, _ = run(chat, monkeypatch, [search_turn(query="x")])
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
    chat.db.similar = [(1, 0.95, "what were apples net sales")]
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

    chat.db.similar = [(1, 0.5, "what were apples net sales")]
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


def bedrock_text(*pieces, stop="end_turn"):
    events = [
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": piece}}}
        for piece in pieces
    ]
    return {"stream": [*events, {"messageStop": {"stopReason": stop}}]}


def bedrock_search(query, tool_id="t1", **filters):
    arguments = json.dumps({"query": query, "ticker": None, "fiscal_year": None, **filters})
    half = len(arguments) // 2
    return {
        "stream": [
            {"contentBlockStart": {"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": tool_id, "name": "search_filings"}}}},
            {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": arguments[:half]}}}},
            {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"toolUse": {"input": arguments[half:]}}}},
            {"messageStop": {"stopReason": "tool_use"}},
        ]
    }


def run_bedrock(chat, monkeypatch, turns):
    requests = []

    def converse_stream(**request):
        requests.append({**request, "messages": list(request["messages"])})
        turn = turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn

    client = SimpleNamespace(converse_stream=converse_stream)
    monkeypatch.setenv("BEDROCK_MODEL", "us.test-model")
    monkeypatch.setattr(chat.boto3, "client", lambda *args, **kwargs: client)
    question = [{"role": "user", "content": "What were Apple's net sales?"}]
    return list(chat.answer(question, [], "bedrock")), requests


def test_bedrock_searches_then_answers_with_a_page_citation(chat, monkeypatch):
    turns = [
        bedrock_search("net sales", ticker="AAPL", fiscal_year=2024),
        bedrock_text("$391,035 mil", "lion [S", "1]"),
    ]
    events, requests = run_bedrock(chat, monkeypatch, turns)
    assert [e["type"] for e in events] == ["status", "text", "text", "citation", "done"]
    assert events[0]["text"] == "Searching AAPL 2024: net sales"
    assert events[3]["page"] == 25 and events[3]["ticker"] == "AAPL"
    assert requests[0]["modelId"] == "us.test-model"
    assistant = requests[1]["messages"][1]["content"][0]["toolUse"]
    assert assistant["input"]["query"] == "net sales"
    result = requests[1]["messages"][2]["content"][0]["toolResult"]
    assert result["toolUseId"] == "t1"
    assert result["content"][0]["text"].startswith("[S1] AAPL FY2024")


def test_bedrock_asks_for_an_answer_on_the_last_round(chat, monkeypatch):
    turns = [bedrock_search("x") for _ in range(chat.MAX_SEARCH_ROUNDS)]
    turns.append(bedrock_text("Done."))
    events, requests = run_bedrock(chat, monkeypatch, turns)
    assert events[-1] == {"type": "done"}
    last_user = requests[-1]["messages"][-1]["content"]
    assert last_user[-1] == {"text": chat.OUT_OF_SEARCHES}
    assert not any("text" in block for block in requests[0]["messages"][-1]["content"][1:])


def test_bedrock_that_keeps_searching_ends_with_an_error(chat, monkeypatch):
    turns = [bedrock_search("x") for _ in range(chat.MAX_SEARCH_ROUNDS + 1)]
    events, _ = run_bedrock(chat, monkeypatch, turns)
    assert events[-1]["type"] == "error"


@pytest.mark.parametrize(
    "code, expected",
    [
        ("AccessDeniedException", "Enable the model"),
        ("ThrottlingException", "Too many requests"),
        ("ValidationException", "BEDROCK_MODEL"),
    ],
)
def test_bedrock_errors_are_readable(chat, monkeypatch, code, expected):
    error = chat.aws_errors.ClientError({"Error": {"Code": code, "Message": "secret"}}, "ConverseStream")
    events, _ = run_bedrock(chat, monkeypatch, [error])
    assert expected in events[-1]["text"]
    assert "secret" not in events[-1]["text"]


@pytest.mark.parametrize("reason", ["max_tokens", "content_filtered"])
def test_bedrock_unfinished_answers_end_with_an_error(chat, monkeypatch, reason):
    events, _ = run_bedrock(chat, monkeypatch, [bedrock_text("Par", stop=reason)])
    assert events[-1]["type"] == "error"


def test_bedrock_is_listed_when_its_model_is_set(chat, monkeypatch):
    assert "bedrock" not in [p["id"] for p in chat.available_providers()]
    monkeypatch.setenv("BEDROCK_MODEL", "us.test-model")
    assert chat.available_providers() == [
        {"id": "bedrock", "label": "Bedrock", "model": "us.test-model"}
    ]


def test_bedrock_is_off_when_running_locally(chat, monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL", "us.test-model")
    monkeypatch.setenv("IS_LOCAL", "true")
    assert chat.available_providers() == []
    events = list(chat.answer([{"role": "user", "content": "hi"}], [], "bedrock"))
    assert events == [{"type": "error", "text": "Bedrock is only available when IS_LOCAL is false."}]
    monkeypatch.setenv("IS_LOCAL", "false")
    assert [p["id"] for p in chat.available_providers()] == ["bedrock"]


TESLA = {
    "chunk_text": "TSLA 10-K, fiscal year 2024, 7: MD&A\nTotal revenues were $96,773 million.",
    "ticker": "TSLA",
    "fiscal_year": 2024.0,  # saved under the filing year, so one too high
    "filing_year": 2024.0,
    "period_end": "2023-12-31",
    "page_start": 39.0,
    "page_end": 40.0,
    "source_file": "TSLA_2024_10K.pdf",
}


def test_the_year_shown_comes_from_the_period_end_not_the_stored_year(chat, monkeypatch):
    monkeypatch.setattr(chat.db, "search_filings", lambda *a, **k: [TESLA])
    events, requests = run(chat, monkeypatch, [search_turn(query="revenue"), answer_turn()])
    citation = next(e for e in events if e["type"] == "citation")
    assert citation["label"] == "TSLA FY2023, pp. 39-40"
    assert citation["fiscal_year"] == 2023
    # The AI is shown the same label, so its answer states the right year.
    sent = requests[1]["contents"][-1].parts[0].function_response.response["result"]
    assert sent.startswith("[S1] TSLA FY2023, pp. 39-40")


@pytest.mark.parametrize(
    "period_end, expected",
    [(None, 2024), ("", 2024), ("not a date", 2024), ("2025-01-03", 2024), ("2024-09-28", 2024)],
)
def test_the_stored_year_is_used_when_there_is_no_usable_period_end(chat, period_end, expected):
    hit = {**TESLA, "period_end": period_end}
    assert hit_fiscal_year(hit) == expected


def test_a_passage_with_no_fiscal_year_still_shows_the_filing_year(chat, monkeypatch):
    hit = {k: v for k, v in TESLA.items() if k not in ("fiscal_year", "period_end")}
    monkeypatch.setattr(chat.db, "search_filings", lambda *a, **k: [hit])
    events, _ = run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    assert next(e for e in events if e["type"] == "citation")["label"] == "TSLA filed 2024, pp. 39-40"


def test_gemini_failures_get_friendly_messages(chat, monkeypatch):
    def failing(code, status):
        # The SDK raises ClientError for 4xx answers and ServerError for 5xx.
        kind = chat.errors.ClientError if code < 500 else chat.errors.ServerError
        error = kind(code, {"error": {"code": code, "message": "details", "status": status}})

        def stream(**_):
            raise error

        client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream))
        monkeypatch.setattr(chat.genai, "Client", lambda **_: client)
        monkeypatch.setenv("GEMINI_API_KEY", "test")
        return list(chat.answer([{"role": "user", "content": f"q{code}"}], [], "gemini"))[-1]["text"]

    assert "free limit was reached" in failing(429, "RESOURCE_EXHAUSTED")
    assert "busy" in failing(503, "UNAVAILABLE")
    assert "details" in failing(418, "TEAPOT")


# --- amendments are labelled as such ---------------------------------------------

AMENDMENT = {
    **TESLA,
    "chunk_text": "TSLA 10-K/A (Amendment No. 1), fiscal year 2024, 11: Executive Compensation",
    "fiscal_year": 2025.0, "period_end": "2024-12-31",
    "form_type": "10-K/A", "amendment_no": 1.0,
    "source_file": "TSLA_2024_10KA1.pdf", "page_start": 5.0, "page_end": 5.0,
}


def test_a_passage_from_an_amendment_is_labelled_and_links_to_the_amendment(chat, monkeypatch):
    monkeypatch.setattr(chat.db, "search_filings", lambda *a, **k: [AMENDMENT, TESLA])
    events, requests = run(chat, monkeypatch, [search_turn(query="ceo pay"), answer_turn()])
    citation = next(e for e in events if e["type"] == "citation")
    assert citation["label"] == "TSLA FY2024 10-K/A No. 1, p. 5"
    assert citation["filename"] == "TSLA_2024_10KA1.pdf"
    sent = requests[1]["contents"][-1].parts[0].function_response.response["result"]
    assert "[S1] TSLA FY2024 10-K/A No. 1, p. 5" in sent
    assert "[S2] TSLA FY2023, pp. 39-40" in sent  # the original carries no amendment label


def test_an_amendment_with_no_number_is_still_labelled(chat, monkeypatch):
    hit = {k: v for k, v in AMENDMENT.items() if k != "amendment_no"}
    monkeypatch.setattr(chat.db, "search_filings", lambda *a, **k: [hit])
    events, _ = run(chat, monkeypatch, [search_turn(query="x"), answer_turn()])
    assert next(e for e in events if e["type"] == "citation")["label"] == "TSLA FY2024 10-K/A, p. 5"


def test_the_prompt_tells_the_ai_how_to_treat_an_amendment(chat):
    prompt = chat.SYSTEM_PROMPT
    assert "labelled 10-K/A" in prompt
    assert "show both" in prompt
