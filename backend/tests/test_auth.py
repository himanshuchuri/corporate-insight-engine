"""Checks sign-in tokens with a key made for the test. No network access is needed."""

import sys
import time
from types import ModuleType

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_pool"
CLIENT = "app-client-id"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
GOOD = {"requestId": "r1", "messages": [{"role": "user", "content": "hi"}]}


def make_token(claims=None, key=KEY, algorithm="RS256"):
    now = int(time.time())
    body = {"iss": ISSUER, "sub": "user-1", "aud": CLIENT, "exp": now + 3600, "iat": now}
    body.update(claims or {})
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm=algorithm)


@pytest.fixture
def auth(monkeypatch):
    monkeypatch.delitem(sys.modules, "auth", raising=False)
    import auth as module

    for name in ("AUTH_ISSUER", "AUTH_CLIENT_ID", "AUTH_JWKS_URL", "IS_LOCAL"):
        monkeypatch.delenv(name, raising=False)
    # The key server is replaced by the test key.
    monkeypatch.setattr(module, "_signing_key", lambda token: KEY.public_key())
    yield module
    sys.modules.pop("auth", None)


def configure(monkeypatch, local="false"):
    monkeypatch.setenv("AUTH_ISSUER", ISSUER)
    monkeypatch.setenv("AUTH_CLIENT_ID", CLIENT)
    monkeypatch.setenv("IS_LOCAL", local)


def test_an_id_token_is_accepted(auth, monkeypatch):
    configure(monkeypatch)
    assert auth.verify_token(make_token())["sub"] == "user-1"


def test_an_access_token_is_accepted(auth, monkeypatch):
    configure(monkeypatch)
    claims = auth.verify_token(make_token({"aud": None, "client_id": CLIENT, "token_use": "access"}))
    assert claims["sub"] == "user-1"


@pytest.mark.parametrize(
    "token, message",
    [
        (None, "Please sign in."),
        ("", "Please sign in."),
        ("not-a-token", "isn't valid"),
        (make_token({"exp": int(time.time()) - 10}), "expired"),
        (make_token({"iss": "https://evil.example"}), "isn't valid"),
        (make_token({"aud": "another-app"}), "this app"),
        (make_token({"aud": None, "client_id": None}), "this app"),
        (make_token(key=OTHER_KEY), "isn't valid"),
        (make_token({"exp": None}), "isn't valid"),
    ],
)
def test_bad_tokens_are_refused(auth, monkeypatch, token, message):
    configure(monkeypatch)
    with pytest.raises(auth.AuthError, match=message):
        auth.verify_token(token)


def test_a_token_with_no_signature_is_refused(auth, monkeypatch):
    configure(monkeypatch)
    unsigned = jwt.encode({"iss": ISSUER, "sub": "x", "aud": CLIENT, "exp": int(time.time()) + 60}, None, algorithm="none")
    with pytest.raises(auth.AuthError):
        auth.verify_token(unsigned)


def test_a_shared_secret_token_is_refused(auth, monkeypatch):
    # An attacker signs with the public key as an HMAC secret. Only RS256 is allowed.
    configure(monkeypatch)
    forged = jwt.encode({"iss": ISSUER, "sub": "x", "aud": CLIENT, "exp": int(time.time()) + 60}, "secret" * 8, algorithm="HS256")
    with pytest.raises(auth.AuthError):
        auth.verify_token(forged)


def test_an_unreachable_key_server_gives_a_retry_message(auth, monkeypatch):
    configure(monkeypatch)

    def broken(token):
        raise OSError("no network")

    monkeypatch.setattr(auth, "_signing_key", broken)
    with pytest.raises(auth.AuthError, match="try again"):
        auth.verify_token(make_token())


def test_local_development_without_sign_in_is_open(auth, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "true")
    assert auth.auth_required() is False
    assert auth.verify_token(None) == {}


def test_the_cloud_without_sign_in_settings_refuses_everyone(auth, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "false")
    assert auth.auth_required() is True
    with pytest.raises(auth.AuthError, match="not set up"):
        auth.verify_token(make_token())


def test_sign_in_can_be_switched_on_locally(auth, monkeypatch):
    configure(monkeypatch, local="true")
    with pytest.raises(auth.AuthError):
        auth.verify_token(None)
    assert auth.verify_token(make_token())["sub"] == "user-1"


def test_bearer_token_header(auth):
    assert auth.bearer_token("Bearer abc") == "abc"
    assert auth.bearer_token("bearer  abc ") == "abc"
    assert auth.bearer_token("Basic abc") is None
    assert auth.bearer_token("Bearer ") is None
    assert auth.bearer_token(None) is None


# --- where the check is used ------------------------------------------------

@pytest.fixture
def app_modules(monkeypatch, auth):
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *a, **k: []
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    sec = ModuleType("sec_api_download10k")
    sec.IS_LOCAL, sec.base_path, sec.config = True, "/nonexistent", None
    monkeypatch.setitem(sys.modules, "sec_api_download10k", sec)
    for name in ("ws_chat", "chat", "answer_store", "lambda_handlers", "api.v1.router"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield
    for name in ("ws_chat", "chat", "answer_store", "lambda_handlers", "api.v1.router"):
        sys.modules.pop(name, None)


def ws_client(monkeypatch):
    import ws_chat

    monkeypatch.setattr(ws_chat.chat, "answer", lambda *a: iter([{"type": "done"}]))
    monkeypatch.setattr(ws_chat, "list_filing_filenames", lambda: [])
    app = FastAPI()
    app.websocket("/ws")(ws_chat.serve_websocket)
    return TestClient(app)


def test_the_local_websocket_needs_a_valid_token(app_modules, monkeypatch):
    configure(monkeypatch, local="true")
    client = ws_client(monkeypatch)
    for url in ["/ws", "/ws?token=junk", f"/ws?token={make_token({'exp': 1})}"]:
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect(url):
                pass
        assert refused.value.code == 4401
    with client.websocket_connect(f"/ws?token={make_token()}") as socket:
        socket.send_json({"action": "chat", **GOOD})
        assert socket.receive_json()["type"] == "done"


def test_the_local_websocket_is_open_without_sign_in_settings(app_modules, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "true")
    client = ws_client(monkeypatch)
    with client.websocket_connect("/ws") as socket:
        socket.send_json({"action": "ping"})
        assert socket.receive_json() == {"type": "pong"}


def test_the_http_chat_needs_a_valid_token(app_modules, monkeypatch):
    configure(monkeypatch, local="true")
    from api.v1.router import router

    import chat

    monkeypatch.setattr(chat, "answer", lambda *a: iter([{"type": "done"}]))
    import api.v1.router as router_module

    monkeypatch.setattr(router_module, "answer", lambda *a: iter([{"type": "done"}]))

    async def no_files():
        return {"files": []}

    monkeypatch.setattr(router_module, "list_10k_filings", no_files)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    body = {"messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/v1/chat", json=body).status_code == 401
    assert client.post("/v1/chat", json=body, headers={"Authorization": "Bearer junk"}).status_code == 401
    ok = client.post("/v1/chat", json=body, headers={"Authorization": f"Bearer {make_token()}"})
    assert ok.status_code == 200 and '"done"' in ok.text


def test_the_gateway_authorizer_allows_and_denies(app_modules, monkeypatch):
    configure(monkeypatch)
    import lambda_handlers

    arn = "arn:aws:execute-api:us-east-1:123:abc/prod/$connect"
    allowed = lambda_handlers.authorizer_handler({"queryStringParameters": {"token": make_token()}, "methodArn": arn})
    statement = allowed["policyDocument"]["Statement"][0]
    assert allowed["principalId"] == "user-1"
    assert (statement["Effect"], statement["Action"], statement["Resource"]) == ("Allow", "execute-api:Invoke", arn)
    for event in [{"queryStringParameters": {"token": "junk"}}, {"queryStringParameters": None}, {}]:
        denied = lambda_handlers.authorizer_handler({**event, "methodArn": arn})
        assert denied["policyDocument"]["Statement"][0]["Effect"] == "Deny"


def test_downloads_jobs_and_the_filing_list_need_a_valid_token(app_modules, monkeypatch):
    configure(monkeypatch, local="true")
    from api.v1.router import router

    import jobs

    monkeypatch.setattr(jobs, "create_job", lambda *a: ("job1", True))
    monkeypatch.setattr(jobs, "start_job", lambda job_id: None)
    monkeypatch.setattr(jobs, "get_job", lambda job_id: {"job_id": job_id, "status": "queued"})
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    payload = {"ticker_symbol": "AAPL", "year": 2024}
    requests = [
        lambda h: client.post("/v1/download/10k", json=payload, headers=h),
        lambda h: client.get("/v1/jobs/job1", headers=h),
        lambda h: client.get("/v1/view/10k", headers=h),
    ]
    for send in requests:
        assert send({}).status_code == 401
        assert send({"Authorization": "Bearer junk"}).status_code == 401
        assert send({"Authorization": f"Bearer {make_token({'exp': 1})}"}).status_code == 401
    good = {"Authorization": f"Bearer {make_token()}"}
    assert requests[0](good).status_code == 202
    assert requests[1](good).json()["status"] == "queued"
    assert requests[2](good).status_code == 200
    # The chat and its buttons are separate: the buttons stay open.
    assert client.get("/v1/chat/providers").status_code == 200


def test_those_endpoints_are_open_locally_without_sign_in_settings(app_modules, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "true")
    monkeypatch.setenv("AUTH_ISSUER", "")
    from api.v1.router import router

    import jobs

    monkeypatch.setattr(jobs, "create_job", lambda *a: ("job1", True))
    monkeypatch.setattr(jobs, "start_job", lambda job_id: None)
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    assert client.post("/v1/download/10k", json={"ticker_symbol": "AAPL", "year": 2024}).status_code == 202
    assert client.get("/v1/view/10k").status_code == 200


def test_in_the_cloud_without_sign_in_settings_they_refuse_everyone(app_modules, monkeypatch):
    monkeypatch.setenv("IS_LOCAL", "false")
    monkeypatch.setenv("AUTH_ISSUER", "")
    from api.v1.router import router

    app = FastAPI()
    app.include_router(router, prefix="/v1")
    response = TestClient(app).get("/v1/view/10k", headers={"Authorization": f"Bearer {make_token()}"})
    assert response.status_code == 401
