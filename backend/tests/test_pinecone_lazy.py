"""Checks that Pinecone is only contacted when first needed. A fake Pinecone is used."""

import sys
import threading
import time

import pytest


class FakePinecone:
    created = []
    has = True
    fail_next = False
    delay = 0.0

    def __init__(self, api_key):
        FakePinecone.created.append(("client", api_key))

    def has_index(self, name):
        time.sleep(FakePinecone.delay)
        if FakePinecone.fail_next:
            FakePinecone.fail_next = False
            raise ConnectionError("pinecone is down")
        return FakePinecone.has

    def create_index_for_model(self, **kwargs):
        FakePinecone.created.append(("create", kwargs))
        FakePinecone.has = True

    def Index(self, name):
        FakePinecone.created.append(("index", name))
        return FakeIndex()


class FakeIndex:
    def __init__(self):
        self.calls = []

    def fetch(self, ids, namespace):
        return type("R", (), {"vectors": {ids[0]: {}}})()

    def search(self, namespace, query, fields):
        self.calls.append(("search", namespace))
        return type("R", (), {"result": type("H", (), {"hits": []})()})()


@pytest.fixture
def vdb(monkeypatch):
    # Importing runs load_dotenv, which would bring the real key in from .env.
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    monkeypatch.delenv("PINECONE_API_KEY", raising=False)
    monkeypatch.delitem(sys.modules, "pineconde_vector_db", raising=False)
    import pineconde_vector_db as module

    FakePinecone.created, FakePinecone.has = [], True
    FakePinecone.fail_next, FakePinecone.delay = False, 0.0
    monkeypatch.setattr(module, "Pinecone", FakePinecone)
    monkeypatch.setattr(module, "_settings", lambda: ("test-index", "test-model", "us-east-1"))
    yield module
    sys.modules.pop("pineconde_vector_db", None)


def test_importing_needs_no_key_and_contacts_nothing(vdb):
    assert FakePinecone.created == []
    assert vdb._index is None


def test_using_it_without_a_key_gives_a_clear_error(vdb):
    with pytest.raises(vdb.PineconeUnavailable, match="PINECONE_API_KEY"):
        vdb.search_filings("net sales")
    assert FakePinecone.created == []


def test_the_client_and_index_are_set_up_once_on_first_use(vdb, monkeypatch):
    monkeypatch.setenv("PINECONE_API_KEY", "k")
    vdb.search_filings("a")
    vdb.search_filings("b")
    vdb.find_similar_questions("c")
    assert FakePinecone.created == [("client", "k"), ("index", "test-index")]


def test_reading_never_creates_a_missing_index(vdb, monkeypatch):
    monkeypatch.setenv("PINECONE_API_KEY", "k")
    FakePinecone.has = False
    with pytest.raises(vdb.PineconeUnavailable, match="doesn't exist"):
        vdb.search_filings("x")
    assert not any(kind == "create" for kind, _ in FakePinecone.created)


def test_writing_creates_a_missing_index_with_the_configured_settings(vdb, monkeypatch):
    monkeypatch.setenv("PINECONE_API_KEY", "k")
    FakePinecone.has = False
    vdb.get_index(create=True)
    (_, created), = [c for c in FakePinecone.created if c[0] == "create"]
    assert created == {
        "name": "test-index", "cloud": "aws", "region": "us-east-1",
        "embed": {"model": "test-model", "field_map": {"text": "chunk_text"}},
    }
    assert vdb.search_filings("x") == []  # and reads work afterwards


def test_a_failed_setup_is_retried_next_time(vdb, monkeypatch):
    monkeypatch.setenv("PINECONE_API_KEY", "k")
    FakePinecone.fail_next = True
    with pytest.raises(ConnectionError):
        vdb.get_index()
    assert vdb._index is None
    assert vdb.get_index() is vdb.get_index()


def test_two_threads_asking_at_once_set_it_up_once(vdb, monkeypatch):
    monkeypatch.setenv("PINECONE_API_KEY", "k")
    FakePinecone.delay = 0.2
    results = []
    threads = [threading.Thread(target=lambda: results.append(vdb.get_index())) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len({id(r) for r in results}) == 1
    assert [c for c in FakePinecone.created if c[0] == "client"] == [("client", "k")]


def test_is_filing_indexed_is_quietly_false_before_setup(vdb, caplog):
    assert vdb.is_filing_indexed("AAPL", 2024) is False
    assert "Could not check index" not in caplog.text


def test_is_filing_indexed_works_once_set_up(vdb, monkeypatch):
    monkeypatch.setenv("PINECONE_API_KEY", "k")
    assert vdb.is_filing_indexed("AAPL", 2024) is True


def test_a_dry_run_reindex_does_not_set_anything_up(vdb, monkeypatch):
    monkeypatch.setattr(vdb, "list_filing_ids", lambda *a, **k: ["AAPL_2024_10K_0", "AAPL_2024_10K_9"])
    summary = vdb.index_filing_records([{"_id": "AAPL_2024_10K_0"}], "AAPL", 2024, dry_run=True)
    assert summary["stale"] == ["AAPL_2024_10K_9"]
    assert FakePinecone.created == []


def test_the_chat_reports_missing_pinecone_in_words_and_the_app_still_starts(vdb, monkeypatch):
    for name in ("GEMINI_API_KEY", "CLAUDE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delitem(sys.modules, "chat", raising=False)
    import chat

    with pytest.raises(chat.ChatError, match="couldn't search"):
        chat._run_search({"query": "x", "ticker": None, "fiscal_year": None}, {})
    sys.modules.pop("chat", None)
    sys.modules.pop("answer_store", None)


# --- the year filter -------------------------------------------------------

def _hit(ticker, stored_year, period_end, text="passage"):
    fields = {
        "ticker": ticker, "fiscal_year": stored_year, "period_end": period_end,
        "chunk_text": text, "page_start": 1, "page_end": 1,
        "source_file": f"{ticker}_{stored_year}_10K.pdf",
    }
    return type("Hit", (), {"fields": fields})()


class RecordingIndex:
    """Answers like Pinecone: only passages matching the query's filter, best first."""

    def __init__(self, hits):
        self.hits, self.queries = hits, []

    def search(self, namespace, query, fields):
        self.queries.append(query)
        wanted = query.get("filter", {})
        matching = [
            h for h in self.hits
            if all(h.fields.get(key) == value for key, value in wanted.items())
        ]
        return type("R", (), {"result": type("H", (), {"hits": matching[: query["top_k"]]})()})()


# What the real index holds for Tesla: filings stored under the year they were filed.
TESLA_FOR_2023 = _hit("TSLA", 2024, "2023-12-31", "year ended 2023")
TESLA_FOR_2024 = _hit("TSLA", 2025, "2024-12-31", "year ended 2024")


def _search(vdb, monkeypatch, hits, **kwargs):
    index = RecordingIndex(hits)
    monkeypatch.setattr(vdb, "get_index", lambda create=False: index)
    return vdb.search_filings("revenue", **kwargs), index


def test_a_year_search_finds_a_filing_stored_under_its_filing_year(vdb, monkeypatch):
    found, index = _search(vdb, monkeypatch, [TESLA_FOR_2023, TESLA_FOR_2024], ticker="TSLA", fiscal_year=2023)
    assert [h["chunk_text"] for h in found] == ["year ended 2023"]
    # Both stored years are asked for, since the right one may be a year higher.
    # Each stored year is asked for on its own, so one filing can't crowd out the other.
    assert [q["filter"] for q in index.queries] == [
        {"ticker": "TSLA", "fiscal_year": 2023},
        {"ticker": "TSLA", "fiscal_year": 2024},
    ]


def test_the_next_year_gets_its_own_filing_not_the_one_before(vdb, monkeypatch):
    found, _ = _search(vdb, monkeypatch, [TESLA_FOR_2023, TESLA_FOR_2024], ticker="TSLA", fiscal_year=2024)
    assert [h["chunk_text"] for h in found] == ["year ended 2024"]


def test_a_correctly_stored_filing_still_matches(vdb, monkeypatch):
    apple = _hit("AAPL", 2024, "2024-09-28", "apple 2024")
    found, _ = _search(vdb, monkeypatch, [apple], ticker="AAPL", fiscal_year=2024)
    assert [h["chunk_text"] for h in found] == ["apple 2024"]


def test_a_year_with_no_filing_finds_nothing(vdb, monkeypatch):
    found, _ = _search(vdb, monkeypatch, [TESLA_FOR_2023, TESLA_FOR_2024], ticker="TSLA", fiscal_year=2022)
    assert found == []


def test_a_search_without_a_year_is_unchanged(vdb, monkeypatch):
    found, index = _search(vdb, monkeypatch, [TESLA_FOR_2023, TESLA_FOR_2024], ticker="TSLA")
    assert len(found) == 2
    assert len(index.queries) == 1
    assert index.queries[0]["top_k"] == 5 and index.queries[0]["filter"] == {"ticker": "TSLA"}


def test_a_year_search_fetches_extra_and_still_returns_only_top_k(vdb, monkeypatch):
    many = [_hit("TSLA", 2024, "2023-12-31", f"p{i}") for i in range(10)]
    found, index = _search(vdb, monkeypatch, many, ticker="TSLA", fiscal_year=2023, top_k=4)
    assert [q["top_k"] for q in index.queries] == [12, 12]
    assert len(found) == 4


def test_one_filing_cannot_crowd_the_other_out(vdb, monkeypatch):
    # Twenty strong passages from the 2023 filing must not hide the 2024 one.
    crowd = [_hit("TSLA", 2024, "2023-12-31", f"old{i}") for i in range(20)]
    found, _ = _search(vdb, monkeypatch, crowd + [TESLA_FOR_2024], ticker="TSLA", fiscal_year=2024)
    assert [h["chunk_text"] for h in found] == ["year ended 2024"]


def test_the_best_scoring_passages_win_across_both_stored_years(vdb, monkeypatch):
    def scored(stored, period_end, text, score):
        hit = _hit("TSLA", stored, period_end, text)
        hit._score = score
        return hit

    hits = [
        scored(2023, "2023-03-31", "stored same year, weak", 0.2),
        scored(2024, "2023-12-31", "stored a year higher, strong", 0.9),
    ]
    found, _ = _search(vdb, monkeypatch, hits, ticker="TSLA", fiscal_year=2023)
    assert [h["chunk_text"] for h in found] == ["stored a year higher, strong", "stored same year, weak"]


def test_a_section_filter_is_kept_alongside_the_year(vdb, monkeypatch):
    _, index = _search(vdb, monkeypatch, [], ticker="tsla", fiscal_year=2023, section="Item 1A")
    assert index.queries[0]["filter"] == {"ticker": "TSLA", "section": "1A", "fiscal_year": 2023}


def test_a_filing_with_no_period_end_is_matched_by_its_stored_year(vdb, monkeypatch):
    old = _hit("MSFT", 2023, None, "no date")
    found, _ = _search(vdb, monkeypatch, [old], ticker="MSFT", fiscal_year=2023)
    assert [h["chunk_text"] for h in found] == ["no date"]


def test_a_short_result_looks_deeper_once(vdb, monkeypatch):
    # 40 wrong-year passages rank above the 3 right ones, so the first pass (15) finds none.
    wrong = []
    for i in range(40):
        hit = _hit("MIX", 2025, "2024-12-31", f"wrong{i}")  # stored 2025, covers 2024
        hit._score = 1.0 - i / 100
        wrong.append(hit)
    right = []
    for i in range(3):
        hit = _hit("MIX", 2025, "2025-12-31", f"right{i}")  # stored 2025, covers 2025
        hit._score = 0.5 - i / 100
        right.append(hit)
    found, index = _search(vdb, monkeypatch, wrong + right, ticker="MIX", fiscal_year=2025, top_k=5)
    assert [h["chunk_text"] for h in found] == ["right0", "right1", "right2"]
    assert [q["top_k"] for q in index.queries] == [15, 15, 100, 100]


def test_a_complete_result_does_not_search_twice(vdb, monkeypatch):
    many = [_hit("TSLA", 2024, "2024-12-31", f"p{i}") for i in range(10)]
    _, index = _search(vdb, monkeypatch, many, ticker="TSLA", fiscal_year=2024, top_k=4)
    assert len(index.queries) == 2


def test_an_empty_year_does_not_search_twice(vdb, monkeypatch):
    _, index = _search(vdb, monkeypatch, [], ticker="TSLA", fiscal_year=2019)
    assert len(index.queries) == 2


# --- amendments are indexed as their own filings -----------------------------------

@pytest.fixture
def records(vdb, monkeypatch):
    contexts = []
    monkeypatch.setattr(vdb, "_extract_pages_from_pdf_bytes", lambda pdf: ["page one", "page two"])

    def chunks(pages, context):
        contexts.append(context)
        return [{"text": "t", "section": "11", "section_title": "Executive Compensation", "page_start": 1, "page_end": 1}] * 2

    monkeypatch.setattr(vdb, "build_chunks", chunks)
    monkeypatch.setattr(vdb, "extract_period_end", lambda text: None)
    return vdb, contexts


def test_an_original_keeps_exactly_the_ids_it_always_had(records):
    vdb, contexts = records
    out = vdb.build_records(b"x", "TSLA", 2024, "2024-12-31", 2025, "TSLA_2024_10K.pdf")
    assert [r["_id"] for r in out] == ["TSLA_2024_10K_0", "TSLA_2024_10K_1"]
    assert out[0]["form_type"] == "10-K" and "amendment_no" not in out[0]
    assert contexts == ["TSLA 10-K, fiscal year 2024"]


def test_an_amendment_has_its_own_ids_form_type_and_number(records):
    vdb, contexts = records
    out = vdb.build_records(b"x", "TSLA", 2024, "2024-12-31", 2025, "TSLA_2024_10KA2.pdf", doc="10KA2")
    assert [r["_id"] for r in out] == ["TSLA_2024_10KA2_0", "TSLA_2024_10KA2_1"]
    assert out[0]["form_type"] == "10-K/A" and out[0]["amendment_no"] == 2
    assert out[0]["source_file"] == "TSLA_2024_10KA2.pdf"
    assert contexts == ["TSLA 10-K/A (Amendment No. 2), fiscal year 2024"]


def test_an_original_and_its_amendment_never_share_an_id_prefix(vdb):
    original, amendment = vdb._id_prefix("TSLA", "2024"), vdb._id_prefix("TSLA", "2024", "10KA1")
    assert not "TSLA_2024_10KA1_0".startswith(original)
    assert not "TSLA_2024_10K_0".startswith(amendment)
    assert not vdb._id_prefix("TSLA", "2024", "10KA1").startswith(vdb._id_prefix("TSLA", "2024", "10KA"))


def test_listing_and_deleting_an_amendment_does_not_touch_the_original(vdb, monkeypatch):
    class Index:
        def __init__(self):
            self.deleted, self.prefixes = [], []

        def list(self, prefix, namespace):
            self.prefixes.append(prefix)
            yield [f"{prefix}0", f"{prefix}1"]

        def delete(self, ids, namespace):
            self.deleted += ids

    index = Index()
    monkeypatch.setattr(vdb, "get_index", lambda create=False: index)
    assert vdb.delete_filing_records("TSLA", 2024, doc="10KA1") == 2
    assert index.prefixes == ["TSLA_2024_10KA1_"]
    assert index.deleted == ["TSLA_2024_10KA1_0", "TSLA_2024_10KA1_1"]


def test_amendment_fields_are_returned_by_search(vdb):
    assert "form_type" in vdb.SEARCH_FIELDS and "amendment_no" in vdb.SEARCH_FIELDS
