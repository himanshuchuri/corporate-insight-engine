"""Checks how the downloader reports a mix of successes and failures. No SEC or
Pinecone access is needed."""

import sys
from types import ModuleType

import pytest


@pytest.fixture
def sec(monkeypatch):
    db = ModuleType("pineconde_vector_db")
    db.index_10k_pdf_bytes = lambda *a, **k: None
    db.is_filing_indexed = lambda *a, **k: False
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", db)
    monkeypatch.setenv("SEC_API_KEY", "test")
    monkeypatch.delitem(sys.modules, "sec_api_download10k", raising=False)
    import sec_api_download10k

    monkeypatch.setattr(sec_api_download10k, "API_KEY", "test")
    yield sec_api_download10k
    sys.modules.pop("sec_api_download10k", None)


def downloader(sec, monkeypatch, ticker, year, failing=()):
    obj = sec.save_10k(ticker=ticker, year=year)
    monkeypatch.setattr(
        obj, "_process_ticker",
        lambda t, y, local, force: (t, t not in failing, f"{t} no filing" if t in failing else f"{t} ok"),
    )
    return obj


def test_all_tickers_working_is_succeeded(sec, monkeypatch):
    result = downloader(sec, monkeypatch, "AAPL,MSFT", 2024).process_filings()
    assert result["status"] == "succeeded"
    assert sorted(result["successes"]) == ["AAPL", "MSFT"] and result["failures"] == []
    assert "is ready" in result["message"]


def test_some_tickers_failing_is_partial(sec, monkeypatch):
    result = downloader(sec, monkeypatch, "AAPL,XXXX", 2024, failing=("XXXX",)).process_filings()
    assert result["status"] == "partial"
    assert result["failures"] == [{"ticker": "XXXX", "message": "XXXX no filing"}]
    assert "XXXX: XXXX no filing" in result["message"]


def test_every_ticker_failing_is_failed(sec, monkeypatch):
    result = downloader(sec, monkeypatch, "XXXX", 2024, failing=("XXXX",)).process_filings()
    assert result["status"] == "failed" and result["successes"] == []


@pytest.mark.parametrize("ticker, year", [(None, 2024), ("AAPL", "abc")])
def test_invalid_input_is_failed(sec, monkeypatch, ticker, year):
    result = sec.save_10k(ticker=ticker, year=year).process_filings()
    assert result["status"] == "failed" and result["message"].startswith("Error: invalid")


def test_the_old_handler_still_returns_a_status_and_message(sec, monkeypatch):
    code, message = downloader(sec, monkeypatch, "AAPL", 2024).file_handler_10k()
    assert (code, "AAPL" in message) == (200, True)
    assert sec.save_10k(ticker="AAPL", year="abc").file_handler_10k()[0] == 404


# --- choosing the filing: an amendment is never the year's report -------------

def _filing(form, filed, period="2024-12-31", url=None):
    return {
        "formType": form, "filedAt": f"{filed}T00:00:00-04:00", "periodOfReport": period,
        "linkToFilingDetails": url or f"https://sec.example/{form}-{filed}",
    }


def _pick(sec, monkeypatch, filings):
    obj = sec.save_10k(ticker="TSLA", year=2024)
    asked = []
    monkeypatch.setattr(obj.queryApi, "get_filings", lambda query: asked.append(query) or {"filings": filings})
    return obj.generate_filings_url("TSLA"), asked[0]


def test_an_amendment_filed_later_does_not_replace_the_original(sec, monkeypatch):
    found, query = _pick(sec, monkeypatch, [
        _filing("10-K/A", "2025-04-30", url="amendment"),
        _filing("10-K", "2025-01-30", url="original"),
    ])
    assert found["url"] == "original"
    assert found["fiscal_year"] == 2024
    assert int(query["size"]) > 1


def test_only_amendments_means_no_filing_found(sec, monkeypatch):
    found, _ = _pick(sec, monkeypatch, [_filing("10-K/A", "2025-04-30")])
    assert found is None


def test_the_form_type_is_compared_exactly(sec, monkeypatch):
    found, _ = _pick(sec, monkeypatch, [_filing("10-KT", "2025-03-01", url="transition"), _filing(" 10-k ", "2025-01-30", url="original")])
    assert found["url"] == "original"


# --- amendments are saved and indexed as their own filings ----------------------

@pytest.fixture
def run(sec, monkeypatch, tmp_path):
    """Runs one ticker's download against fake SEC and Pinecone. Returns (result, calls, folder)."""
    monkeypatch.setattr(sec, "base_path", str(tmp_path))
    monkeypatch.delenv("INDEX_AMENDMENTS", raising=False)

    def go(filings, indexed=(), fail_pdf=(), force=False, stored=()):
        folder = tmp_path / "shared" / "10K"
        folder.mkdir(parents=True, exist_ok=True)
        for name in stored:
            (folder / name).write_bytes(b"already here")
        calls = []
        monkeypatch.setattr(sec, "index_10k_pdf_bytes", lambda pdf, **k: calls.append(k))
        monkeypatch.setattr(sec, "is_filing_indexed", lambda t, y, doc="10K": f"{t}_{y}_{doc}" in indexed)
        obj = sec.save_10k(ticker="TSLA", year=2024)
        monkeypatch.setattr(obj.queryApi, "get_filings", lambda q: {"filings": filings})

        def get_pdf(url):
            if url in fail_pdf:
                raise RuntimeError("pdf service down")
            return f"pdf:{url}".encode()

        monkeypatch.setattr(obj.pdfGenApi, "get_pdf", get_pdf)
        result = obj._process_ticker("TSLA", "2024", True, force=force)
        return result, calls, tmp_path / "shared" / "10K"

    return go


ORIGINAL = _filing("10-K", "2025-01-30", url="orig")
AMEND_1 = _filing("10-K/A", "2025-04-30", url="am1")
AMEND_2 = _filing("10-K/A", "2025-09-01", url="am2")


def test_the_original_and_its_amendments_are_saved_as_separate_files(run):
    (ticker, ok, message), calls, folder = run([AMEND_2, AMEND_1, ORIGINAL])
    assert ok is True
    assert sorted(p.name for p in folder.iterdir()) == [
        "TSLA_2024_10K.pdf", "TSLA_2024_10KA1.pdf", "TSLA_2024_10KA2.pdf",
    ]
    assert (folder / "TSLA_2024_10KA1.pdf").read_bytes() == b"pdf:am1"  # numbered in the order filed
    assert (folder / "TSLA_2024_10KA2.pdf").read_bytes() == b"pdf:am2"
    assert [(c["source_file"], c.get("doc", "10K")) for c in calls] == [
        ("TSLA_2024_10K.pdf", "10K"), ("TSLA_2024_10KA1.pdf", "10KA1"), ("TSLA_2024_10KA2.pdf", "10KA2"),
    ]
    assert "amendment (10-K/A) saved: TSLA_2024_10KA1.pdf, TSLA_2024_10KA2.pdf" in message


def test_an_amendment_never_overwrites_the_original(run):
    _, _, folder = run([AMEND_1, ORIGINAL])
    assert (folder / "TSLA_2024_10K.pdf").read_bytes() == b"pdf:orig"


def test_only_an_amendment_is_saved_and_the_message_says_so(run):
    (ticker, ok, message), calls, folder = run([AMEND_1])
    assert ok is True
    assert [p.name for p in folder.iterdir()] == ["TSLA_2024_10KA1.pdf"]
    assert "No original 10-K" in message and "may be incomplete" in message


def test_nothing_at_all_is_still_a_failure(run):
    (ticker, ok, message), calls, folder = run([])
    assert ok is False and "No 10-K filing found" in message and calls == []


def test_one_failed_amendment_does_not_fail_the_report_or_the_other_amendment(run):
    (ticker, ok, message), calls, folder = run([AMEND_2, AMEND_1, ORIGINAL], fail_pdf=("am1",))
    assert ok is True
    assert sorted(p.name for p in folder.iterdir()) == ["TSLA_2024_10K.pdf", "TSLA_2024_10KA2.pdf"]
    assert "TSLA_2024_10KA1.pdf: pdf service down" in message


def test_an_amendment_already_stored_and_indexed_is_not_fetched_again(run):
    # Every download would raise, so any attempt to fetch a PDF would show up as an error.
    (ticker, ok, message), calls, folder = run(
        [AMEND_1, ORIGINAL],
        stored=("TSLA_2024_10K.pdf", "TSLA_2024_10KA1.pdf"),
        indexed=("TSLA_2024_10K", "TSLA_2024_10KA1"),
        fail_pdf=("orig", "am1"),
    )
    assert ok is True and calls == []
    assert "could not be saved" not in message
    assert "TSLA_2024_10KA1.pdf" in message


def test_a_stored_but_unindexed_amendment_is_indexed_without_downloading(run):
    (ticker, ok, message), calls, folder = run(
        [AMEND_1, ORIGINAL],
        stored=("TSLA_2024_10K.pdf", "TSLA_2024_10KA1.pdf"),
        indexed=("TSLA_2024_10K",),
        fail_pdf=("orig", "am1"),
    )
    assert ok is True and "could not be saved" not in message
    assert [(c["source_file"], c["doc"]) for c in calls] == [("TSLA_2024_10KA1.pdf", "10KA1")]
    assert (folder / "TSLA_2024_10KA1.pdf").read_bytes() == b"already here"


def test_amendments_can_be_turned_off(run, monkeypatch):
    monkeypatch.setenv("INDEX_AMENDMENTS", "false")
    (ticker, ok, message), calls, folder = run([AMEND_1, ORIGINAL])
    assert [p.name for p in folder.iterdir()] == ["TSLA_2024_10K.pdf"]
    assert "amendment" not in message.lower()


def test_the_sec_is_queried_once_for_the_original_and_its_amendments(sec, monkeypatch, tmp_path):
    monkeypatch.setattr(sec, "base_path", str(tmp_path))
    monkeypatch.setattr(sec, "index_10k_pdf_bytes", lambda *a, **k: None)
    monkeypatch.setattr(sec, "is_filing_indexed", lambda *a, **k: False)
    obj = sec.save_10k(ticker="TSLA", year=2024)
    asked = []
    monkeypatch.setattr(obj.queryApi, "get_filings", lambda q: asked.append(q) or {"filings": [AMEND_1, ORIGINAL]})
    monkeypatch.setattr(obj.pdfGenApi, "get_pdf", lambda url: b"x")
    obj._process_ticker("TSLA", "2024", True)
    assert len(asked) == 1
