"""Checks the download jobs on SQLite, and on PostgreSQL when TEST_DATABASE_URL is set
(the tables are emptied first, so use a throwaway database)."""

import json
import os
import sys
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKENDS = ["sqlite", "postgres"]


class FakeDownloader:
    """Stands in for sec_api_download10k.save_10k."""

    result = {"status": "succeeded", "message": "AAPL ready.", "successes": ["AAPL"], "failures": []}
    error = None
    calls = []

    def __init__(self, ticker, year):
        FakeDownloader.calls.append((ticker, year))

    def process_filings(self, force=False):
        FakeDownloader.calls.append(("force", force))
        if FakeDownloader.error:
            raise FakeDownloader.error
        return FakeDownloader.result


class InlinePool:
    """Runs submitted work at once, in the calling thread."""

    def submit(self, fn, *args):
        future = Future()
        future.set_result(fn(*args))
        return future


@pytest.fixture(params=BACKENDS)
def jobs(request, monkeypatch, tmp_path):
    url = os.getenv("TEST_DATABASE_URL")
    if request.param == "postgres" and not url:
        pytest.skip("Set TEST_DATABASE_URL to run the PostgreSQL checks")

    sec = ModuleType("sec_api_download10k")
    sec.save_10k = FakeDownloader
    sec.IS_LOCAL = True
    sec.base_path = str(tmp_path)
    sec.config = None
    monkeypatch.setitem(sys.modules, "sec_api_download10k", sec)
    db = ModuleType("pineconde_vector_db")
    db.search_filings = lambda *a, **k: []
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    for name in ("jobs", "chat", "ws_chat", "answer_store", "lambda_handlers", "api.v1.router"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import jobs as module

    FakeDownloader.result = {"status": "succeeded", "message": "AAPL ready.", "successes": ["AAPL"], "failures": []}
    FakeDownloader.error = None
    FakeDownloader.calls = []
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DOWNLOAD_QUEUE_URL", raising=False)
    # Sign-in off, as in local development (an empty value stops .env filling it in).
    monkeypatch.setenv("IS_LOCAL", "true")
    monkeypatch.setenv("AUTH_ISSUER", "")
    if request.param == "postgres":
        monkeypatch.setenv("DATABASE_URL", url)
        with module._connect() as connection:
            connection.execute("TRUNCATE download_jobs")
            connection.commit()
    else:
        monkeypatch.setenv("CHAT_DB_PATH", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setattr(module, "_local_pool", InlinePool())
    yield module
    for name in ("jobs", "chat", "ws_chat", "answer_store", "lambda_handlers", "api.v1.router"):
        sys.modules.pop(name, None)


def test_a_new_job_is_queued(jobs):
    job_id, created = jobs.create_job(" aapl ", 2024, False)
    job = jobs.get_job(job_id)
    assert created and job["status"] == "queued"
    assert (job["ticker_symbol"], job["year"]) == ("AAPL", 2024)
    assert jobs.get_job("missing") is None


def test_the_same_request_while_active_returns_the_same_job(jobs):
    first, _ = jobs.create_job("AAPL", 2024, False)
    again, created = jobs.create_job("aapl", 2024, False)
    assert again == first and not created
    assert jobs.create_job("AAPL", 2023, False)[0] != first
    assert jobs.create_job("AAPL", 2024, True)[0] != first


def test_a_finished_job_does_not_block_a_new_request(jobs):
    first, _ = jobs.create_job("AAPL", 2024, False)
    jobs.start_job(first)
    assert jobs.get_job(first)["status"] == "succeeded"
    second, created = jobs.create_job("AAPL", 2024, False)
    assert created and second != first


def test_running_a_job_records_the_result(jobs):
    job_id, _ = jobs.create_job("AAPL", 2024, True)
    jobs.start_job(job_id)
    job = jobs.get_job(job_id)
    assert job["status"] == "succeeded" and job["message"] == "AAPL ready."
    assert job["successes"] == ["AAPL"] and job["finished_at"]
    assert FakeDownloader.calls == [("AAPL", 2024), ("force", True)]


def test_some_tickers_failing_is_reported_as_partial(jobs):
    FakeDownloader.result = {"status": "partial", "message": "AAPL ready.\nXXXX: no filing", "successes": ["AAPL"],
                             "failures": [{"ticker": "XXXX", "message": "No 10-K filing found"}]}
    job_id, _ = jobs.create_job("AAPL,XXXX", 2024, False)
    jobs.start_job(job_id)
    job = jobs.get_job(job_id)
    assert job["status"] == "partial" and job["failures"][0]["ticker"] == "XXXX"


def test_a_crash_is_recorded_without_the_details(jobs):
    FakeDownloader.error = RuntimeError("secret detail")
    job_id, _ = jobs.create_job("AAPL", 2024, False)
    jobs.start_job(job_id)
    job = jobs.get_job(job_id)
    assert job["status"] == "failed" and "secret" not in job["message"]


def test_a_job_that_was_already_taken_is_not_run_twice(jobs):
    job_id, _ = jobs.create_job("AAPL", 2024, False)
    jobs.run_job(job_id)
    FakeDownloader.calls.clear()
    jobs.run_job(job_id)
    jobs.run_job("missing")
    assert FakeDownloader.calls == []


def test_a_job_stuck_running_is_reported_as_failed(jobs):
    job_id, _ = jobs.create_job("AAPL", 2024, False)
    long_ago = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(timespec="seconds")
    with jobs._connect() as connection:
        connection.execute(
            "UPDATE download_jobs SET status = 'running', started_at = ?, created_at = ? WHERE id = ?",
            (long_ago, long_ago, job_id),
        )
        connection.commit()
    job = jobs.get_job(job_id)
    assert job["status"] == "failed" and "stopped" in job["message"]
    # And it no longer blocks the same request.
    assert jobs.create_job("AAPL", 2024, False)[1]


def fake_sqs(monkeypatch, jobs, fail=False):
    sent = []

    def client(name):
        assert name == "sqs"

        def send_message(QueueUrl, MessageBody):
            if fail:
                raise RuntimeError("down")
            sent.append((QueueUrl, json.loads(MessageBody)))

        return SimpleNamespace(send_message=send_message)

    boto3 = ModuleType("boto3")
    boto3.client = client
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setenv("DOWNLOAD_QUEUE_URL", "https://sqs/downloads")
    return sent


def test_in_the_cloud_the_job_goes_to_the_queue_not_a_thread(jobs, monkeypatch):
    sent = fake_sqs(monkeypatch, jobs)
    job_id, _ = jobs.create_job("AAPL", 2024, False)
    jobs.start_job(job_id)
    assert sent == [("https://sqs/downloads", {"jobId": job_id})]
    assert jobs.get_job(job_id)["status"] == "queued" and FakeDownloader.calls == []


def test_a_queue_failure_fails_the_job(jobs, monkeypatch):
    fake_sqs(monkeypatch, jobs, fail=True)
    job_id, _ = jobs.create_job("AAPL", 2024, False)
    jobs.start_job(job_id)
    assert jobs.get_job(job_id)["status"] == "failed"


def test_the_worker_handler_runs_queued_jobs(jobs):
    import lambda_handlers

    job_id, _ = jobs.create_job("AAPL", 2024, False)
    event = {"Records": [{"body": json.dumps({"jobId": job_id})}]}
    assert lambda_handlers.download_worker_handler(event) == {"batchItemFailures": []}
    assert jobs.get_job(job_id)["status"] == "succeeded"


def test_the_endpoints_create_and_report_a_job(jobs):
    from api.v1.router import router

    app = FastAPI()
    app.include_router(router, prefix="/v1")
    client = TestClient(app)
    response = client.post("/v1/download/10k", json={"ticker_symbol": "aapl", "year": 2024})
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    status = client.get(f"/v1/jobs/{job_id}").json()
    assert status["status"] == "succeeded" and status["message"] == "AAPL ready."
    assert client.get("/v1/jobs/nope").status_code == 404
    assert client.post("/v1/download/10k", json={"ticker_symbol": "AAPL"}).status_code == 422
