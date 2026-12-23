"""The WebSocket chat protocol, shared by the local server and the AWS handlers.

Browser to server (JSON):
    {"action": "chat", "requestId": "...", "messages": [...], "provider": "gemini"}
    {"action": "cancel", "requestId": "..."}
    {"action": "ping"}

Server to browser (JSON): the same events as POST /v1/chat ("status", "text",
"citation", then "done" or "error"), each with the "requestId" they answer, or
{"type": "pong"}.

This module imports no AI or database code, so the route Lambda can load it fast.
"""

import time
from collections.abc import Iterable, Iterator

from pydantic import ValidationError

from schemas.chat_request import ChatRequestModel

BATCH_SECONDS = 0.075
# API Gateway frames are limited to 32 KB, so long text is sent in smaller pieces.
MAX_TEXT = 16_000
MAX_REQUEST_ID = 100


class ConnectionGone(Exception):
    """The browser is no longer connected, so the answer can stop."""


def validate_chat(body: dict) -> tuple[str, ChatRequestModel]:
    """Returns (request id, request). Raises ValueError with a message for the user."""
    request_id = str(body.get("requestId") or "")
    if not request_id or len(request_id) > MAX_REQUEST_ID:
        raise ValueError("The question is missing its request id.")
    try:
        request = ChatRequestModel(
            messages=body.get("messages"), provider=body.get("provider")
        )
    except ValidationError as exc:
        raise ValueError("The question couldn't be read. Try asking again.") from exc
    return request_id, request


def _split_text(text: str) -> Iterator[dict]:
    for start in range(0, len(text), MAX_TEXT):
        yield {"type": "text", "text": text[start : start + MAX_TEXT]}


def batch_events(events: Iterable[dict]) -> Iterator[dict]:
    """
    Joins runs of "text" events that arrive within BATCH_SECONDS, so a message is
    not sent for every few words. The first text goes out at once, and pending text
    is sent before any other event.
    """
    pending = ""
    last_sent = 0.0
    for event in events:
        if event["type"] == "text":
            pending += event["text"]
            if time.monotonic() - last_sent >= BATCH_SECONDS or len(pending) >= MAX_TEXT:
                yield from _split_text(pending)
                pending, last_sent = "", time.monotonic()
            continue
        if pending:
            yield from _split_text(pending)
            pending = ""
        yield event
    if pending:
        yield from _split_text(pending)
