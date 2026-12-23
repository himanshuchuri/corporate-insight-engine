"""AWS Lambda handlers for the WebSocket chat.

    browser ─▶ API Gateway WebSocket ─▶ route_handler ─▶ SQS ─▶ worker_handler
                                                                  │
    browser ◀────────── API Gateway @connections ◀────────────────┘

route_handler must answer within API Gateway's 29 seconds, so it only checks the
message and queues it. worker_handler can run for up to the Lambda limit (15
minutes), runs the chat and pushes each event back to the browser.

download_worker_handler runs the download jobs that the API queues (see jobs.py).

authorizer_handler decides who may connect (see auth.py: AUTH_ISSUER, AUTH_CLIENT_ID).

Environment: CHAT_QUEUE_URL (route), WS_MANAGEMENT_ENDPOINT (optional, see below).
"""

import json
import logging
import os

import boto3

import auth
from cors import origin_allowed
from ws_protocol import ConnectionGone, validate_chat

logger = logging.getLogger(__name__)

OK = {"statusCode": 200}


def _management_endpoint(context: dict) -> str:
    """
    The address used to send messages back. It must be the API's own execute-api
    address, even when browsers connect through a custom domain.
    """
    override = os.getenv("WS_MANAGEMENT_ENDPOINT")
    if override:
        return override
    region = os.getenv("AWS_REGION", "us-east-1")
    return f"https://{context['apiId']}.execute-api.{region}.amazonaws.com/{context['stage']}"


def _post(endpoint: str, connection_id: str, event: dict) -> None:
    client = boto3.client("apigatewaymanagementapi", endpoint_url=endpoint)
    try:
        client.post_to_connection(
            ConnectionId=connection_id, Data=json.dumps(event).encode()
        )
    except client.exceptions.GoneException as exc:
        raise ConnectionGone from exc


def authorizer_handler(event, _context=None):
    """
    API Gateway calls this before opening a WebSocket (the $connect route). The
    browser's sign-in token arrives as ?token=... and its website in the Origin
    header, which must be in CORS_ALLOWED_ORIGINS. Returns an IAM policy that
    allows or denies the connection. API Gateway caches the answer per token.
    """
    token = (event.get("queryStringParameters") or {}).get("token")
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    try:
        if not origin_allowed(headers.get("origin")):
            raise auth.AuthError("This website is not allowed to connect.")
        claims = auth.verify_token(token)
        effect, user = "Allow", claims.get("sub") or "local"
    except auth.AuthError as exc:
        logger.info("Refused a connection: %s", exc)
        effect, user = "Deny", "unknown"
    return {
        "principalId": user,
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [
                {"Action": "execute-api:Invoke", "Effect": effect, "Resource": event["methodArn"]}
            ],
        },
    }


def route_handler(event, _context=None):
    """Handles $connect, $disconnect and every message the browser sends."""
    request = event["requestContext"]
    if request.get("routeKey") in ("$connect", "$disconnect"):
        return OK

    connection_id = request["connectionId"]
    endpoint = _management_endpoint(request)
    try:
        body = json.loads(event.get("body") or "{}")
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        _post(endpoint, connection_id, {"type": "error", "text": "Messages must be JSON objects."})
        return OK

    action = body.get("action")
    try:
        if action == "ping":
            _post(endpoint, connection_id, {"type": "pong"})
        elif action == "chat":
            request_id, chat_request = validate_chat(body)
            boto3.client("sqs").send_message(
                QueueUrl=os.environ["CHAT_QUEUE_URL"],
                MessageBody=json.dumps(
                    {
                        "connectionId": connection_id,
                        "endpoint": endpoint,
                        "requestId": request_id,
                        "user": (request.get("authorizer") or {}).get("principalId"),
                        "messages": [m.model_dump() for m in chat_request.messages],
                        "provider": chat_request.provider,
                    }
                ),
            )
        elif action == "cancel":
            # Nothing is shared with a running worker. The browser ignores the
            # answer, and the worker stops when it finds the connection closed.
            pass
        else:
            _post(endpoint, connection_id, {"type": "error", "text": "Unknown action."})
    except ValueError as exc:
        _post(endpoint, connection_id, {"requestId": body.get("requestId"), "type": "error", "text": str(exc)})
    except ConnectionGone:
        pass
    except Exception:
        logger.exception("Couldn't queue the question")
        _post(endpoint, connection_id, {"requestId": body.get("requestId"), "type": "error", "text": "The service is busy. Please try again."})
    return OK


def worker_handler(event, _context=None):
    """Runs the questions queued by route_handler, one SQS record at a time."""
    from ws_chat import run_chat  # heavy imports, so only the worker pays for them

    for record in event["Records"]:
        job = json.loads(record["body"])
        request_id, request = validate_chat(job)
        logger.info("Answering request %s for user %s", request_id, job.get("user"))

        def send(message: dict, job=job) -> None:
            _post(job["endpoint"], job["connectionId"], message)

        run_chat(request_id, request, send)
    # Failures are reported to the browser, so SQS must not retry (and pay twice).
    return {"batchItemFailures": []}


def download_worker_handler(event, _context=None):
    """Runs the download jobs queued by POST /v1/download/10k."""
    from jobs import run_job  # heavy imports, so only this worker pays for them

    for record in event["Records"]:
        run_job(json.loads(record["body"])["jobId"])
    # run_job records its own failures, so SQS must not retry (and download twice).
    return {"batchItemFailures": []}
