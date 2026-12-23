"""Download jobs: fetching, saving and indexing a 10-K can take minutes, longer
than API Gateway (29 seconds) will wait for a reply. So the request only creates
a job and returns its id, the work runs elsewhere, and the browser asks for the
job's status until it finishes.

Where the work runs:
- DOWNLOAD_QUEUE_URL set (cloud): the job id goes onto an SQS queue, and
  lambda_handlers.download_worker_handler runs it.
- Not set (local): a background thread in the server runs it.

Job states: queued -> running -> succeeded | partial (some tickers failed) | failed.
"""

import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import database

logger = logging.getLogger(__name__)

# A Lambda stops after 15 minutes, so a job "running" for longer has died.
STALE_AFTER = timedelta(minutes=20)
ACTIVE = ("queued", "running")

_SQLITE_SCHEMA = """CREATE TABLE IF NOT EXISTS download_jobs (
    id TEXT PRIMARY KEY,
    ticker_symbol TEXT NOT NULL,
    year INTEGER NOT NULL,
    forced INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    successes TEXT NOT NULL DEFAULT '[]',
    failures TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
)"""
_POSTGRES_SCHEMA = _SQLITE_SCHEMA  # plain SQL that both accept

_local_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="download-job")


def _connect() -> database.Connection:
    return database.connect(_SQLITE_SCHEMA, _POSTGRES_SCHEMA)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _to_job(row) -> dict:
    job = {
        "job_id": row["id"],
        "ticker_symbol": row["ticker_symbol"],
        "year": row["year"],
        "status": row["status"],
        "message": row["message"],
        "successes": json.loads(row["successes"]),
        "failures": json.loads(row["failures"]),
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
    }
    started = row["started_at"] or row["created_at"]
    if row["status"] in ACTIVE and _now() - datetime.fromisoformat(started) > STALE_AFTER:
        job["status"] = "failed"
        job["message"] = "The download stopped before it finished. Please try again."
    return job


def get_job(job_id: str) -> dict | None:
    with _connect() as connection:
        row = connection.execute(
            "SELECT * FROM download_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    return _to_job(row) if row else None


def create_job(ticker_symbol: str, year: int, force: bool) -> tuple[str, bool]:
    """
    Returns (job id, created). If the same request is already waiting or running,
    its id is returned instead, so a double click doesn't pay for two downloads.
    """
    ticker_symbol = ticker_symbol.strip().upper()
    with _connect() as connection:
        rows = connection.execute(
            "SELECT * FROM download_jobs WHERE ticker_symbol = ? AND year = ? "
            "AND forced = ? AND status IN ('queued', 'running') ORDER BY created_at DESC",
            (ticker_symbol, year, int(force)),
        ).fetchall()
        for row in rows:
            if _to_job(row)["status"] in ACTIVE:
                return row["id"], False
        job_id = uuid.uuid4().hex
        connection.execute(
            "INSERT INTO download_jobs (id, ticker_symbol, year, forced, status, created_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?)",
            (job_id, ticker_symbol, year, int(force), _iso(_now())),
        )
        connection.commit()
    return job_id, True


def _update(job_id: str, **fields) -> None:
    columns = ", ".join(f"{name} = ?" for name in fields)
    with _connect() as connection:
        connection.execute(
            f"UPDATE download_jobs SET {columns} WHERE id = ?",
            (*fields.values(), job_id),
        )
        connection.commit()


def run_job(job_id: str) -> None:
    """Does the work for a job and records how it went. Never raises."""
    try:
        with _connect() as connection:
            row = connection.execute(
                "SELECT * FROM download_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        if row is None or row["status"] != "queued":
            # Unknown, or already taken (the queue can deliver a message twice).
            return
        _update(job_id, status="running", started_at=_iso(_now()))

        from sec_api_download10k import save_10k  # heavy, so only when needed

        result = save_10k(
            ticker=row["ticker_symbol"], year=row["year"]
        ).process_filings(force=bool(row["forced"]))
        _update(
            job_id,
            status=result["status"],
            message=result["message"],
            successes=json.dumps(result["successes"]),
            failures=json.dumps(result["failures"]),
            finished_at=_iso(_now()),
        )
    except Exception:
        logger.exception("Download job %s failed", job_id)
        try:
            _update(
                job_id,
                status="failed",
                message="Something went wrong while downloading. See the backend log.",
                finished_at=_iso(_now()),
            )
        except Exception:
            logger.exception("Couldn't record the failure of job %s", job_id)


def start_job(job_id: str) -> None:
    """Hands a new job to the queue (cloud) or a background thread (local)."""
    queue_url = os.getenv("DOWNLOAD_QUEUE_URL")
    if queue_url:
        import boto3

        try:
            boto3.client("sqs").send_message(
                QueueUrl=queue_url, MessageBody=json.dumps({"jobId": job_id})
            )
        except Exception:
            logger.exception("Couldn't queue download job %s", job_id)
            _update(
                job_id,
                status="failed",
                message="The download service is busy. Please try again.",
                finished_at=_iso(_now()),
            )
    else:
        _local_pool.submit(run_job, job_id)
