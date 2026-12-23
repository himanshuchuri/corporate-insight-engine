"""Checks the script that renames filings to the year they cover. Files are in a
temporary folder, and Pinecone and the saved answers are replaced by recorders."""

import pytest

from scripts import fix_fiscal_years as fix


def cover(period_end, amendment=False, number=None):
    return fix.Cover(period_end, amendment, number)


def plan(*found):
    return {i.name: i for i in fix.make_plan(list(found))}


def test_a_correctly_named_filing_is_left_alone():
    items = plan(("AAPL", 2024, "10K", cover("2024-09-28")))
    assert items["AAPL_2024_10K.pdf"].action == "ok"


def test_filings_stored_under_their_filing_year_shift_down_in_order():
    items = fix.make_plan([
        ("TSLA", 2025, "10K", cover("2024-12-31")),
        ("TSLA", 2024, "10K", cover("2023-12-31")),
    ])
    assert [(i.name, i.new_name) for i in items] == [
        ("TSLA_2024_10K.pdf", "TSLA_2023_10K.pdf"),
        ("TSLA_2025_10K.pdf", "TSLA_2024_10K.pdf"),
    ]


def test_an_amendment_saved_as_an_original_becomes_amendment_one_and_frees_its_name():
    items = fix.make_plan([
        ("TSLA", 2025, "10K", cover("2024-12-31", amendment=True, number=1)),
        ("TSLA", 2024, "10K", cover("2023-12-31")),
    ])
    assert [(i.name, i.new_name) for i in items] == [
        ("TSLA_2025_10K.pdf", "TSLA_2024_10KA1.pdf"),
        ("TSLA_2024_10K.pdf", "TSLA_2023_10K.pdf"),
    ]
    assert items[0].target_doc == "10KA1"


def test_an_amendment_with_no_number_on_its_cover_takes_the_next_free_number():
    items = plan(
        ("X", 2024, "10KA1", cover("2024-06-30", amendment=True, number=1)),
        ("X", 2025, "10K", cover("2024-06-30", amendment=True)),
    )
    assert items["X_2025_10K.pdf"].new_name == "X_2024_10KA2.pdf"
    assert items["X_2024_10KA1.pdf"].action == "ok"


def test_an_amendment_number_that_is_taken_is_a_conflict_not_an_overwrite():
    items = plan(
        ("X", 2024, "10KA1", cover("2024-06-30", amendment=True, number=1)),
        ("X", 2025, "10K", cover("2024-06-30", amendment=True, number=1)),
    )
    assert items["X_2025_10K.pdf"].action == "skip"
    assert "already exists" in items["X_2025_10K.pdf"].reason


def test_a_file_named_as_an_amendment_that_is_not_one_is_left_alone():
    items = plan(("X", 2024, "10KA1", cover("2024-06-30", amendment=False)))
    assert items["X_2024_10KA1.pdf"].action == "skip"


def test_an_amendment_file_is_renamed_to_the_right_year_and_keeps_its_number():
    items = plan(("TSLA", 2025, "10KA1", cover("2024-12-31", amendment=True, number=1)))
    assert items["TSLA_2025_10KA1.pdf"].new_name == "TSLA_2024_10KA1.pdf"


def test_a_rename_never_lands_on_a_name_in_use():
    items = plan(("X", 2024, "10K", cover("2023-12-31")), ("X", 2023, "10K", cover("2023-06-30")))
    assert items["X_2024_10K.pdf"].action == "skip"
    assert "already exists" in items["X_2024_10K.pdf"].reason
    assert items["X_2023_10K.pdf"].action == "ok"


def test_a_filing_with_no_readable_period_end_is_left_alone():
    assert plan(("X", 2024, "10K", cover(None)))["X_2024_10K.pdf"].action == "skip"


def test_a_january_year_end_belongs_to_the_year_before():
    item = plan(("X", 2025, "10K", cover("2025-01-03")))["X_2025_10K.pdf"]
    assert item.action == "rename" and item.target_year == 2024


@pytest.mark.parametrize("first_page,amendment,number", [
    ("UNITED STATES FORM 10-K/A (Amendment No. 1) For the fiscal year ended December 31, 2024", True, 1),
    ("FORM 10-K ANNUAL REPORT For the fiscal year ended December 31, 2023", False, None),
    ("FORM 10-K Amendment No. 2 to the annual report", True, 2),
    ("FORM 10-K/A for the year, with no number given", True, None),
    ("FORM 10-K ... Item 9B. Other Information about the amendment of our bylaws", False, None),
])
def test_amendments_are_recognised_from_the_first_page(monkeypatch, first_page, amendment, number):
    class Page:
        def __init__(self, text): self.text = text
        def extract_text(self): return self.text

    class Reader:
        def __init__(self, _): self.pages = [Page(first_page), Page(""), Page("")]

    monkeypatch.setattr(fix, "PdfReader", Reader)
    result = fix.read_cover(b"x")
    assert (result.amendment, result.number) == (amendment, number)


# --- applying the plan ---------------------------------------------------------

class FakeDb:
    def __init__(self, fail_indexing=False, empty=False):
        self.log, self.fail, self.empty, self.records = [], fail_indexing, empty, {}

    def index_10k_pdf_bytes(self, pdf, ticker, year, period_end=None, source_file=None, namespace=None, doc="10K"):
        self.log.append(("index", f"{ticker}_{year}_{doc}"))
        if self.fail:
            raise ConnectionError("pinecone is down")
        if self.empty:
            return None
        self.records[f"{ticker}_{year}_{doc}"] = 5
        return {"chunks": 5}

    def list_filing_ids(self, ticker, year, namespace=None, doc="10K"):
        return ["id"] * self.records.get(f"{ticker}_{year}_{doc}", 0)

    def delete_filing_records(self, ticker, year, namespace=None, doc="10K"):
        self.log.append(("delete", f"{ticker}_{year}_{doc}"))
        return self.records.pop(f"{ticker}_{year}_{doc}", 0)


class FakeAnswers:
    def __init__(self):
        self.asked = []

    def forget_citing(self, names, dry_run=False):
        self.asked.append(set(names))
        return [{"id": 7, "question": "q"}]


@pytest.fixture
def store(tmp_path):
    folder = tmp_path / "10K"
    folder.mkdir()
    (folder / "TSLA_2024_10K.pdf").write_bytes(b"old-2023-report")
    (folder / "TSLA_2025_10K.pdf").write_bytes(b"amendment")
    return fix.LocalStore(str(folder))


def items_for():
    return fix.make_plan([
        ("TSLA", 2025, "10K", cover("2024-12-31", amendment=True, number=1)),
        ("TSLA", 2024, "10K", cover("2023-12-31")),
    ])


def pdfs(store):
    return {n: store.read(n) for n in store.names()}


def test_apply_renames_the_report_and_relabels_the_amendment(store):
    db, answers, said = FakeDb(), FakeAnswers(), []
    db.records["TSLA_2024_10K"], db.records["TSLA_2025_10K"] = 301, 92
    failed = fix.apply(items_for(), store, pdfs(store), db, answers, "ns", say=said.append)
    assert failed == 0
    assert store.names() == ["TSLA_2023_10K.pdf", "TSLA_2024_10KA1.pdf"]
    assert store.read("TSLA_2023_10K.pdf") == b"old-2023-report"
    assert store.read("TSLA_2024_10KA1.pdf") == b"amendment"
    assert sorted(db.records) == ["TSLA_2023_10K", "TSLA_2024_10KA1"]
    # The new records were written before the old ones were deleted.
    assert db.log.index(("index", "TSLA_2023_10K")) < db.log.index(("delete", "TSLA_2024_10K"))
    assert answers.asked == [{"TSLA_2025_10K.pdf"}, {"TSLA_2024_10K.pdf"}]


def test_a_failed_indexing_keeps_the_old_file_and_records(store):
    db, answers, said = FakeDb(fail_indexing=True), FakeAnswers(), []
    db.records["TSLA_2024_10K"] = 301
    failed = fix.apply(items_for(), store, pdfs(store), db, answers, "ns", say=said.append)
    assert failed == 2
    assert {"TSLA_2024_10K.pdf", "TSLA_2025_10K.pdf"} <= set(store.names())
    assert db.records["TSLA_2024_10K"] == 301
    assert not any(kind == "delete" for kind, _ in db.log)
    assert answers.asked == []  # saved answers still stand


def test_nothing_readable_in_the_pdf_removes_the_new_copy_and_keeps_the_old(store):
    db = FakeDb(empty=True)
    db.records["TSLA_2024_10K"] = 301
    failed = fix.apply(items_for(), store, pdfs(store), db, FakeAnswers(), "ns", say=lambda m: None)
    assert failed == 2
    assert sorted(store.names()) == ["TSLA_2024_10K.pdf", "TSLA_2025_10K.pdf"]
    assert db.records["TSLA_2024_10K"] == 301


def test_a_preview_changes_nothing(store, capsys):
    fix.describe(items_for(), FakeAnswers(), say=print)
    out = capsys.readouterr().out
    assert "TSLA_2024_10K.pdf -> TSLA_2023_10K.pdf" in out
    assert "TSLA_2025_10K.pdf -> TSLA_2024_10KA1.pdf (an amendment, 10-K/A)" in out
    assert sorted(store.names()) == ["TSLA_2024_10K.pdf", "TSLA_2025_10K.pdf"]


# --- saved answers that cite a filing ------------------------------------------

def test_answers_citing_a_filing_are_deleted_and_others_kept(monkeypatch, tmp_path):
    import sys
    from types import ModuleType

    fake = ModuleType("pineconde_vector_db")
    removed = []
    fake.index_question = lambda *a: None
    fake.find_similar_questions = lambda *a, **k: []
    fake.delete_questions = removed.extend
    monkeypatch.setitem(sys.modules, "pineconde_vector_db", fake)
    monkeypatch.setenv("CHAT_DB_PATH", str(tmp_path / "a.sqlite3"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delitem(sys.modules, "answer_store", raising=False)
    import answer_store

    cite = lambda name: [{"filename": name, "page": 1, "ticker": "X", "fiscal_year": 2024}]
    answer_store.save("About tesla", "a", cite("TSLA_2025_10K.pdf"))
    answer_store.save("About apple", "b", cite("AAPL_2025_10K.pdf"))
    assert [q["question"] for q in answer_store.forget_citing({"TSLA_2025_10K.pdf"}, dry_run=True)] == ["About tesla"]
    assert answer_store.find("About tesla") is not None  # a preview deletes nothing
    gone = answer_store.forget_citing({"TSLA_2025_10K.pdf"})
    assert [q["question"] for q in gone] == ["About tesla"]
    assert answer_store.find("About tesla") is None
    assert answer_store.find("About apple") is not None
    assert removed == [gone[0]["id"]]
    sys.modules.pop("answer_store", None)
