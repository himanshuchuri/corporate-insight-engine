"""Runs one chat question and sends its events to a browser over a WebSocket.

`run_chat` does the work and is used by both transports: the local WebSocket
server (`serve_websocket`) and the AWS worker (see lambda_handlers.py).
"""

import asyncio
import logging
import os
import threading
from collections.abc import Callable

from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocket, WebSocketDisconnect

import auth
import chat
from cors import origin_allowed
from schemas.chat_request import ChatRequestModel
from ws_protocol import ConnectionGone, batch_events, validate_chat

logger = logging.getLogger(__name__)

MAX_CHATS_PER_CONNECTION = 4
S3_PREFIX = "Downloads/10K/"


def list_filing_filenames() -> list[str]:
    """Names of the saved filings, which the AI is told about. [] if unavailable."""
    try:
        from sec_api_download10k import IS_LOCAL, base_path, config

        if IS_LOCAL:
            folder = os.path.join(base_path, "shared", "10K")
            if not os.path.isdir(folder):
                return []
            return sorted(n for n in os.listdir(folder) if n.lower().endswith(".pdf"))

        import boto3

        bucket = os.getenv("S3_BUCKET") or getattr(config, "S3_BUCKET", None)
        region = os.getenv("AWS_REGION") or getattr(config, "AWS_REGION", None)
        if not bucket:
            return []
        pages = boto3.client("s3", region_name=region).get_paginator("list_objects_v2")
        names = []
        for page in pages.paginate(Bucket=bucket, Prefix=S3_PREFIX):
            for item in page.get("Contents", []):
                if not item["Key"].endswith("/"):
                    names.append(os.path.basename(item["Key"]))
        return sorted(names)
    except Exception:
        logger.exception("Couldn't list the saved filings")
        return []


def run_chat(
    request_id: str,
    request: ChatRequestModel,
    send: Callable[[dict], None],
    cancelled: Callable[[], bool] = lambda: False,
    filenames: list[str] | None = None,
) -> None:
    """
    Answers one question and calls send(event) for each piece. `send` raises
    ConnectionGone when the browser has left. A cancelled or departed browser stops
    the answer early.
    """
    if filenames is None:
        filenames = list_filing_filenames()
    events = chat.answer(
        [m.model_dump() for m in request.messages], filenames, request.provider
    )
    batched = batch_events(events)
    try:
        for event in batched:
            if cancelled():
                return
            send({"requestId": request_id, **event})
    except ConnectionGone:
        logger.info("Browser left during request %s", request_id)
    except Exception:
        logger.exception("Chat failed")
        try:
            send({"requestId": request_id, "type": "error", "text": "Something went wrong. See the backend log."})
        except ConnectionGone:
            pass
    finally:
        batched.close()
        events.close()


async def serve_websocket(websocket: WebSocket) -> None:
    """
    The local WebSocket chat. API Gateway plays this role in the cloud. When sign-in
    is on, the browser adds its token to the address (?token=...), because a
    browser can't set headers on a WebSocket. A page from a site that is not in
    CORS_ALLOWED_ORIGINS, or a missing or bad token, is refused before the
    connection opens.
    """
    if not origin_allowed(websocket.headers.get("origin")):
        logger.info("Refused a WebSocket from %s", websocket.headers.get("origin"))
        await websocket.close(code=4403)
        return
    try:
        claims = auth.verify_token(websocket.query_params.get("token"))
    except auth.AuthError as exc:
        logger.info("Refused a WebSocket connection: %s", exc)
        await websocket.close(code=4401)
        return
    if claims:
        logger.info("WebSocket connection from user %s", claims.get("sub"))
    await websocket.accept()
    loop = asyncio.get_running_loop()
    cancels: dict[str, threading.Event] = {}
    tasks: set[asyncio.Task] = set()

    def send(event: dict) -> None:
        # Called from a worker thread, so hand the message to the event loop.
        try:
            asyncio.run_coroutine_threadsafe(websocket.send_json(event), loop).result(30)
        except Exception as exc:
            raise ConnectionGone from exc

    async def answer(request_id: str, request: ChatRequestModel) -> None:
        stop = cancels[request_id]
        try:
            await run_in_threadpool(run_chat, request_id, request, send, stop.is_set)
        finally:
            cancels.pop(request_id, None)

    try:
        while True:
            try:
                body = await websocket.receive_json()
                if not isinstance(body, dict):
                    raise ValueError
            except WebSocketDisconnect:
                break
            except ValueError:
                await websocket.send_json({"type": "error", "text": "Messages must be JSON objects."})
                continue

            action = body.get("action")
            if action == "ping":
                await websocket.send_json({"type": "pong"})
            elif action == "cancel":
                stop = cancels.get(str(body.get("requestId")))
                if stop:
                    stop.set()
            elif action == "chat":
                try:
                    request_id, request = validate_chat(body)
                except ValueError as exc:
                    await websocket.send_json(
                        {"requestId": body.get("requestId"), "type": "error", "text": str(exc)}
                    )
                    continue
                if request_id in cancels or len(cancels) >= MAX_CHATS_PER_CONNECTION:
                    await websocket.send_json(
                        {"requestId": request_id, "type": "error", "text": "Too many questions at once. Wait for an answer to finish."}
                    )
                    continue
                cancels[request_id] = threading.Event()
                task = asyncio.create_task(answer(request_id, request))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            else:
                await websocket.send_json({"type": "error", "text": "Unknown action."})
    finally:
        # A closed browser stops every answer still being written.
        for stop in cancels.values():
            stop.set()
        for task in list(tasks):
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
