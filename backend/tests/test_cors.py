"""Checks which websites may call the backend, for web requests and WebSockets."""

import sys
from types import ModuleType

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

APP = "https://app.example.com"
EVIL = "https://evil.example.com"


@pytest.fixture
def cors(monkeypatch):
    monkeypatch.delitem(sys.modules, "cors", raising=False)
    import cors as module

    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("IS_LOCAL", "false")
    yield module
    sys.modules.pop("cors", None)


def test_in_the_cloud_nothing_is_allowed_until_it_is_set(cors):
    assert cors.allowed_origins() == []


def test_locally_the_vite_addresses_are_allowed_by_default(cors, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "true")
    origins = cors.allowed_origins()
    assert "http://localhost:5173" in origins and "http://127.0.0.1:5173" in origins
    assert "*" not in origins and all(o.startswith("http://") for o in origins)


def test_the_setting_replaces_the_defaults(cors, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "true")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", f" {APP}/ , https://www.example.com:8443,, ")
    assert cors.allowed_origins() == [APP, "https://www.example.com:8443"]


@pytest.mark.parametrize("bad", ["*", f"{APP},*", "app.example.com", f"{APP}/chat", "ftp://x.com", f"{APP}?x=1"])
def test_bad_settings_stop_the_app_with_a_clear_message(cors, monkeypatch, bad):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", bad)
    with pytest.raises(ValueError, match="CORS_ALLOWED_ORIGINS"):
        cors.allowed_origins()


def test_origin_allowed_for_websockets(cors, monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", APP)
    assert cors.origin_allowed(APP) and cors.origin_allowed(APP + "/")
    assert not cors.origin_allowed(EVIL)
    assert not cors.origin_allowed("null")
    # No Origin means it isn't a browser page; the sign-in token is its check.
    assert cors.origin_allowed(None) and cors.origin_allowed("")


def test_a_browser_in_the_cloud_with_no_setting_is_refused(cors):
    assert not cors.origin_allowed(APP)


def make_client(cors, monkeypatch):
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", APP)
    app = FastAPI()
    cors.add_cors(app)

    @app.get("/thing")
    def thing():
        return {"ok": True}

    @app.post("/thing")
    def post_thing():
        return {"ok": True}

    return TestClient(app)


def preflight(client, origin, method="POST", headers="authorization, content-type"):
    return client.options("/thing", headers={
        "Origin": origin, "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": headers})


def test_the_allowed_site_gets_through_and_nobody_else(cors, monkeypatch):
    client = make_client(cors, monkeypatch)
    ok = preflight(client, APP)
    assert ok.status_code == 200
    assert ok.headers["access-control-allow-origin"] == APP
    assert "access-control-allow-credentials" not in ok.headers
    assert set(ok.headers["access-control-allow-methods"].replace(" ", "").split(",")) == {"GET", "POST", "OPTIONS"}
    assert preflight(client, EVIL).status_code == 400
    assert "access-control-allow-origin" not in client.get("/thing", headers={"Origin": EVIL}).headers
    assert client.get("/thing", headers={"Origin": APP}).headers["access-control-allow-origin"] == APP


def test_other_methods_and_headers_are_not_allowed(cors, monkeypatch):
    client = make_client(cors, monkeypatch)
    assert preflight(client, APP, method="DELETE").status_code == 400
    assert preflight(client, APP, headers="x-custom").status_code == 400


# --- WebSocket handshakes -----------------------------------------------------

@pytest.fixture
def ws(monkeypatch):
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *a, **k: []
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    for name in ("ws_chat", "chat", "answer_store", "lambda_handlers", "cors", "auth"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import ws_chat

    monkeypatch.setenv("IS_LOCAL", "true")
    monkeypatch.setenv("AUTH_ISSUER", "")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", APP)
    yield ws_chat
    for name in ("ws_chat", "chat", "answer_store", "lambda_handlers", "cors", "auth"):
        sys.modules.pop(name, None)


def test_the_local_websocket_refuses_a_page_from_another_site(ws):
    app = FastAPI()
    app.websocket("/ws")(ws.serve_websocket)
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/ws", headers={"Origin": EVIL}):
            pass
    assert refused.value.code == 4403
    with client.websocket_connect("/ws", headers={"Origin": APP}) as socket:
        socket.send_json({"action": "ping"})
        assert socket.receive_json() == {"type": "pong"}
    with client.websocket_connect("/ws") as socket:  # no Origin: not a browser
        socket.send_json({"action": "ping"})
        assert socket.receive_json() == {"type": "pong"}


def test_the_gateway_authorizer_checks_the_origin(ws, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "true")  # sign-in off, so only the origin matters
    import lambda_handlers

    arn = "arn:aws:execute-api:us-east-1:123:abc/prod/$connect"

    def effect(headers):
        event = {"queryStringParameters": {}, "methodArn": arn, "headers": headers}
        return lambda_handlers.authorizer_handler(event)["policyDocument"]["Statement"][0]["Effect"]

    assert effect({"Origin": APP}) == "Allow"
    assert effect({"origin": APP}) == "Allow"  # header names may be any case
    assert effect({"Origin": EVIL}) == "Deny"
    assert effect({}) == "Allow"
    assert lambda_handlers.authorizer_handler({"methodArn": arn})["policyDocument"]["Statement"][0]["Effect"] == "Allow"
