import json
import os
from datetime import datetime, timezone
import boto3
from fastapi import APIRouter, Depends, Header, HTTPException, WebSocket
from fastapi.responses import StreamingResponse
import answer_store
import auth
import jobs
from chat import answer, available_providers, default_provider
from schemas.chat_request import ChatRequestModel
from ws_chat import serve_websocket
from schemas.download_request import RequestDownloadModel
from sec_api_download10k import IS_LOCAL, base_path, config
from config.settings import settings

# Use APIRouter for modularity
router = APIRouter(tags=["Download"])


def require_user(authorization: str | None = Header(None)) -> dict:
    """Refuses the request unless it carries a valid sign-in token (see auth.py)."""
    try:
        return auth.verify_token(auth.bearer_token(authorization))
    except auth.AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def _format_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _public_host() -> str:
    """
    Returns a host value that is safe to expose in URLs.
    Some browsers (e.g. Safari) block 0.0.0.0, so we map it to localhost.
    """
    host = getattr(settings, "HOST", "localhost")
    if host in ("0.0.0.0", "::"):
        return "localhost"
    return host

@router.post("/download/10k", status_code=202, dependencies=[Depends(require_user)])
async def request_10k_download(request: RequestDownloadModel):
    """
    Starts a download job for a ticker (or comma-separated tickers) and a fiscal
    year, and returns its id at once. Check progress with GET /v1/jobs/{job_id}.
    Needs a sign-in token whenever sign-in is on.
    """
    job_id, created = jobs.create_job(request.ticker_symbol, request.year, request.force)
    if created:
        jobs.start_job(job_id)
    return {"job_id": job_id, "status": "queued"}

@router.get("/jobs/{job_id}", dependencies=[Depends(require_user)])
async def get_download_job(job_id: str):
    """
    The state of a download job: queued, running, succeeded, partial (some tickers
    failed) or failed, with a message and the tickers that worked or failed.
    """
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="No such download job.")
    return job

# Needs sign-in too, because the list holds a link to each PDF. The chat calls this
# function directly (not over HTTP), so it is not affected by the check.
@router.get("/view/10k", dependencies=[Depends(require_user)])
async def list_10k_filings():
    """
    Endpoint to list all available 10‑K filing files.
    Uses the same IS_LOCAL flag as the download API to decide
    whether to read from local storage or S3.
    """
    if IS_LOCAL:
        local_dir = os.path.join(base_path, "shared", "10K")
        if not os.path.exists(local_dir):
            return {"status": "success", "files": []}

        base_url = f"http://{_public_host()}:{settings.PORT}/static/10k"
        files = []

        for name in sorted(os.listdir(local_dir)):
            if not name.lower().endswith(".pdf"):
                continue
            file_path = os.path.join(local_dir, name)
            try:
                stat = os.stat(file_path)
                size_bytes = stat.st_size
                downloaded_at = datetime.fromtimestamp(
                    stat.st_mtime, tz=timezone.utc
                )
            except OSError:
                size_bytes = None
                downloaded_at = None

            files.append(
                {
                    "filename": name,
                    "url": f"{base_url}/{name}",
                    "size_bytes": size_bytes,
                    "downloaded_at": _format_iso(downloaded_at),
                }
            )

        return {"status": "success", "files": files}

    if config is None:
        raise HTTPException(
            status_code=500,
            detail="Configuration not loaded; cannot locate S3 bucket.",
        )

    s3_bucket = getattr(config, "S3_BUCKET", None)
    region = getattr(config, "AWS_REGION", None)

    if not s3_bucket:
        raise HTTPException(
            status_code=500,
            detail="S3 bucket name is not configured.",
        )

    try:
        s3_client = boto3.client("s3", region_name=region)
        response = s3_client.list_objects_v2(
            Bucket=s3_bucket,
            Prefix="Downloads/10K/",
        )
    except Exception as exc:  # pragma: no cover - external dependency
        raise HTTPException(
            status_code=500,
            detail="Error listing 10‑K filings from S3.",
        ) from exc

    contents = response.get("Contents") or []
    files = []

    for obj in contents:
        key = obj.get("Key")
        if not key or key.endswith("/"):
            continue

        filename = os.path.basename(key)
        size_bytes = obj.get("Size")
        downloaded_at = obj.get("LastModified")
        try:
            presigned_url = s3_client.generate_presigned_url(
                "get_object",
                Params={"Bucket": s3_bucket, "Key": key},
                ExpiresIn=3600,
            )
        except Exception as exc:  # pragma: no cover - external dependency
            continue

        files.append(
            {
                "filename": filename,
                "url": presigned_url,
                "size_bytes": size_bytes,
                "downloaded_at": _format_iso(downloaded_at),
            }
        )

    return {"status": "success", "files": files}

@router.post("/chat")
async def chat(request: ChatRequestModel, user: dict = Depends(require_user)):
    """
    Endpoint to answer a question about the filings.
    Streams one JSON object per line; see chat.answer for the event types.
    Needs a sign-in token whenever sign-in is on (the same rule as the WebSocket).
    """
    filings = await list_10k_filings()
    events = answer(
        [message.model_dump() for message in request.messages],
        [file["filename"] for file in filings["files"]],
        request.provider,
    )
    return StreamingResponse(
        (json.dumps(event) + "\n" for event in events),
        media_type="application/x-ndjson",
    )

@router.websocket("/ws/chat")
async def chat_websocket(websocket: WebSocket):
    """
    The same chat over a WebSocket (see ws_protocol.py). In the cloud, API Gateway
    and the Lambda handlers do this job instead.
    """
    await serve_websocket(websocket)

@router.get("/chat/providers")
def chat_providers():
    """The AI providers that have a key in .env, and the one used by default."""
    return {"providers": available_providers(), "default": default_provider()}

@router.get("/chat/popular")
def popular_questions():
    """The five questions asked most often, for the buttons on the chat screen."""
    try:
        return {"questions": answer_store.most_asked(5)}
    except Exception:
        # The buttons are optional, so a broken database must not break the page.
        return {"questions": []}

@router.get("/health")
async def health_check():
    """
    Health check endpoint to verify that the API is running.
    """
    return {"status": "ok", "service": "corporate-insight-engine-backend"}
