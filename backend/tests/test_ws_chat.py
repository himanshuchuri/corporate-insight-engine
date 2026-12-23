"""Checks the WebSocket chat: protocol, runner, local server and AWS handlers.
No AI, AWS or Pinecone access is needed."""

import json
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ws_protocol import ConnectionGone, batch_events, validate_chat

GOOD = {"requestId": "r1", "messages": [{"role": "user", "content": "What were net sales?"}]}


def texts(*pieces):
    return [{"type": "text", "text": piece} for piece in pieces]


# --- protocol -------------------------------------------------------------

def test_first_text_is_sent_at_once_and_quick_text_is_joined():
    out = list(batch_events([*texts("a", "b", "c"), {"type": "done"}]))
    assert out == [
        {"type": "text", "text": "a"},
        {"type": "text", "text": "bc"},
        {"type": "done"},
    ]


def test_pending_text_goes_out_before_other_events():
    out = list(batch_events([*texts("a", "b"), {"type": "status", "text": "s"}, *texts("c")]))
    assert [e["type"] for e in out] == ["text", "text", "status", "text"]
    assert "".join(e["text"] for e in out if e["type"] == "text") == "abc"


def test_long_text_is_split_below_the_frame_limit():
    out = list(batch_events(texts("x" * 40_000)))
    assert [len(e["text"]) for e in out] == [16_000, 16_000, 8_000]


def test_slow_text_is_not_held_back(monkeypatch):
    clock = iter([1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0])
    monkeypatch.setattr("ws_protocol.time.monotonic", lambda: next(clock))
    out = list(batch_events(texts("a", "b", "c")))
    assert [e["text"] for e in out] == ["a", "b", "c"]


def test_validate_chat():
    request_id, request = validate_chat({**GOOD, "provider": "claude"})
    assert request_id == "r1" and request.provider == "claude"
    for bad in [{}, {**GOOD, "requestId": ""}, {**GOOD, "requestId": "x" * 101},
                {"requestId": "r", "messages": []}, {**GOOD, "provider": "nope"},
                {"requestId": "r", "messages": [{"role": "assistant", "content": "hi"}]}]:
        with pytest.raises(ValueError):
            validate_chat(bad)


# --- runner, local server and handlers ------------------------------------

@pytest.fixture
def ws(monkeypatch):
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *a, **k: []
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    for name in ("ws_chat", "chat", "answer_store", "lambda_handlers"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import ws_chat

    # Importing loads .env, so set sign-in explicitly: off, as in local development.
    monkeypatch.setenv("IS_LOCAL", "true")
    monkeypatch.delenv("AUTH_ISSUER", raising=False)
    monkeypatch.setattr(ws_chat, "list_filing_filenames", lambda: ["AAPL_2024_10K.pdf"])
    yield ws_chat
    for name in ("ws_chat", "chat", "answer_store", "lambda_handlers"):
        sys.modules.pop(name, None)


def fake_answer(events, seen=None):
    def answer(messages, filenames, provider=None):
        if seen is not None:
            seen.append((messages, filenames, provider))
        yield from events

    return answer


def request_of(ws):
    return validate_chat({**GOOD, "provider": "gemini"})[1]


def test_run_chat_tags_events_with_the_request_id(ws, monkeypatch):
    seen = []
    events = [{"type": "status", "text": "s"}, *texts("hi"), {"type": "done"}]
    monkeypatch.setattr(ws.chat, "answer", fake_answer(events, seen))
    sent = []
    ws.run_chat("r1", request_of(ws), sent.append)
    assert [e["type"] for e in sent] == ["status", "text", "done"]
    assert all(e["requestId"] == "r1" for e in sent)
    assert seen == [([{"role": "user", "content": "What were net sales?"}], ["AAPL_2024_10K.pdf"], "gemini")]


def test_run_chat_stops_when_the_browser_leaves(ws, monkeypatch):
    closed = []

    def answer(*_):
        try:
            for i in range(100):
                yield {"type": "status", "text": str(i)}
        finally:
            closed.append(True)

    monkeypatch.setattr(ws.chat, "answer", answer)
    sent = []

    def send(event):
        sent.append(event)
        if len(sent) == 2:
            raise ConnectionGone

    ws.run_chat("r1", request_of(ws), send)
    assert len(sent) == 2 and closed == [True]


def test_run_chat_stops_when_cancelled(ws, monkeypatch):
    monkeypatch.setattr(ws.chat, "answer", fake_answer([{"type": "status", "text": str(i)} for i in range(10)]))
    sent = []
    ws.run_chat("r1", request_of(ws), sent.append, cancelled=lambda: len(sent) >= 3)
    assert len(sent) == 3


def test_run_chat_reports_an_unexpected_failure(ws, monkeypatch):
    def answer(*_):
        raise RuntimeError("secret detail")
        yield

    monkeypatch.setattr(ws.chat, "answer", answer)
    sent = []
    ws.run_chat("r1", request_of(ws), sent.append)
    assert sent[-1]["type"] == "error" and "secret" not in sent[-1]["text"]


@pytest.fixture
def client(ws, monkeypatch):
    app = FastAPI()
    app.websocket("/ws")(ws.serve_websocket)
    monkeypatch.setattr(ws.chat, "answer", fake_answer([{"type": "status", "text": "s"}, *texts("hello"), {"type": "done"}]))
    return TestClient(app)


def test_local_server_answers_over_a_websocket(client):
    with client.websocket_connect("/ws") as socket:
        socket.send_json({"action": "ping"})
        assert socket.receive_json() == {"type": "pong"}
        socket.send_json({"action": "chat", **GOOD})
        got = [socket.receive_json() for _ in range(3)]
    assert [e["type"] for e in got] == ["status", "text", "done"]
    assert all(e["requestId"] == "r1" for e in got)


def test_local_server_rejects_bad_requests(client):
    with client.websocket_connect("/ws") as socket:
        socket.send_json({"action": "chat", "requestId": "r2", "messages": []})
        error = socket.receive_json()
        assert error["type"] == "error" and error["requestId"] == "r2"
        socket.send_json({"action": "nope"})
        assert socket.receive_json()["text"] == "Unknown action."
        socket.send_text("not json")
        assert socket.receive_json()["type"] == "error"
        socket.send_json({"action": "ping"})
        assert socket.receive_json() == {"type": "pong"}


def test_local_server_cancel_stops_the_answer(ws, monkeypatch):
    def answer(*_):
        for i in range(1000):
            time.sleep(0.01)
            yield {"type": "status", "text": str(i)}

    monkeypatch.setattr(ws.chat, "answer", answer)
    app = FastAPI()
    app.websocket("/ws")(ws.serve_websocket)
    with TestClient(app).websocket_connect("/ws") as socket:
        socket.send_json({"action": "chat", **GOOD})
        socket.receive_json()
        socket.send_json({"action": "cancel", "requestId": "r1"})
        socket.send_json({"action": "ping"})
        received = 0
        while socket.receive_json().get("type") != "pong":
            received += 1
        assert received < 50


# --- AWS handlers ----------------------------------------------------------

class Gone(Exception):
    pass


def aws(monkeypatch, gone=False):
    sent, queued = [], []

    class Management:
        exceptions = SimpleNamespace(GoneException=Gone)

        def post_to_connection(self, ConnectionId, Data):
            if gone:
                raise Gone()
            sent.append((ConnectionId, json.loads(Data)))

    class Sqs:
        def send_message(self, QueueUrl, MessageBody):
            queued.append((QueueUrl, json.loads(MessageBody)))

    def client(name, **kwargs):
        if name == "sqs":
            return Sqs()
        assert name == "apigatewaymanagementapi"
        sent.append(("endpoint", kwargs["endpoint_url"]))
        return Management()

    import lambda_handlers

    monkeypatch.setattr(lambda_handlers.boto3, "client", client)
    monkeypatch.setenv("CHAT_QUEUE_URL", "https://sqs/queue")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.delenv("WS_MANAGEMENT_ENDPOINT", raising=False)
    return lambda_handlers, sent, queued


def route(body, key="chat"):
    return {"requestContext": {"routeKey": key, "connectionId": "c1", "apiId": "abc", "stage": "prod"},
            "body": json.dumps(body) if not isinstance(body, str) else body}


def test_route_handler_queues_a_question(ws, monkeypatch):
    handlers, sent, queued = aws(monkeypatch)
    assert handlers.route_handler(route({"action": "chat", **GOOD, "provider": "claude"})) == {"statusCode": 200}
    queue_url, job = queued[0]
    assert queue_url == "https://sqs/queue"
    assert job["connectionId"] == "c1" and job["requestId"] == "r1" and job["provider"] == "claude"
    assert job["endpoint"] == "https://abc.execute-api.eu-west-1.amazonaws.com/prod"
    assert job["messages"] == GOOD["messages"]


def test_route_handler_uses_the_endpoint_override(ws, monkeypatch):
    handlers, _, queued = aws(monkeypatch)
    monkeypatch.setenv("WS_MANAGEMENT_ENDPOINT", "https://custom/prod")
    handlers.route_handler(route({"action": "chat", **GOOD}))
    assert queued[0][1]["endpoint"] == "https://custom/prod"


def test_route_handler_answers_bad_input_without_queuing(ws, monkeypatch):
    handlers, sent, queued = aws(monkeypatch)
    handlers.route_handler(route({"action": "chat", "requestId": "r9", "messages": []}))
    handlers.route_handler(route("not json"))
    handlers.route_handler(route({"action": "ping"}))
    handlers.route_handler(route({"action": "nope"}))
    messages = [m for c, m in sent if c == "c1"]
    assert queued == []
    assert messages[0]["type"] == "error" and messages[0]["requestId"] == "r9"
    assert messages[1]["type"] == "error"
    assert messages[2] == {"type": "pong"}
    assert messages[3]["text"] == "Unknown action."


def test_route_handler_ignores_connect_disconnect_and_cancel(ws, monkeypatch):
    handlers, sent, queued = aws(monkeypatch)
    for key, body in [("$connect", ""), ("$disconnect", ""), ("cancel", {"action": "cancel", "requestId": "r1"})]:
        assert handlers.route_handler(route(body, key)) == {"statusCode": 200}
    assert sent == [] and queued == []


def test_route_handler_tells_the_browser_when_the_queue_fails(ws, monkeypatch):
    handlers, sent, _ = aws(monkeypatch)
    monkeypatch.delenv("CHAT_QUEUE_URL")
    handlers.route_handler(route({"action": "chat", **GOOD}))
    assert [m for c, m in sent if c == "c1"][0]["type"] == "error"


def test_worker_runs_each_question_and_posts_the_events(ws, monkeypatch):
    handlers, sent, _ = aws(monkeypatch)
    monkeypatch.setattr(ws.chat, "answer", fake_answer([*texts("hi"), {"type": "done"}]))
    job = {"connectionId": "c1", "endpoint": "https://abc/prod", **GOOD}
    result = handlers.worker_handler({"Records": [{"body": json.dumps(job)}]})
    assert result == {"batchItemFailures": []}
    assert ("endpoint", "https://abc/prod") in sent
    assert [m["type"] for c, m in sent if c == "c1"] == ["text", "done"]


def test_worker_stops_quietly_when_the_browser_is_gone(ws, monkeypatch):
    handlers, sent, _ = aws(monkeypatch, gone=True)
    monkeypatch.setattr(ws.chat, "answer", fake_answer([*texts("hi"), {"type": "done"}]))
    job = {"connectionId": "c1", "endpoint": "https://abc/prod", **GOOD}
    assert handlers.worker_handler({"Records": [{"body": json.dumps(job)}]}) == {"batchItemFailures": []}
