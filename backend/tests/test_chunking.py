"""
Tests for text splitting (split_into_sections) and chunking (split_text,
including chunk size and overlap) in chunking.py.
Run from backend/:  python -m pytest tests -v
"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))


@pytest.fixture(scope="module")
def db():
    import chunking

    return chunking


def _sentences(n: int, width: int = 60) -> str:
    """n distinct sentences of roughly `width` characters each."""
    return " ".join(
        f"Sentence {i:04d} " + "word " * ((width - 18) // 5) + "end."
        for i in range(n)
    )


# ---------------------------------------------------------------- chunk_text


class TestChunkText:
    @pytest.mark.parametrize("value", ["", "   ", "\n\n\n", None])
    def test_empty_input_returns_no_chunks(self, db, value):
        assert db.split_text(value) == []

    def test_short_text_is_single_chunk(self, db):
        assert db.split_text("Hello world.") == ["Hello world."]

    def test_whitespace_is_normalised(self, db):
        # runs of spaces/tabs collapse; line breaks are kept
        assert db.split_text("a   b\n c\t d") == ["a b\nc d"]

    def test_text_exactly_max_chars_is_single_chunk(self, db):
        text = "x" * 100
        assert db.split_text(text, max_chars=100, overlap=10) == [text]

    @pytest.mark.parametrize("max_chars", [100, 250, 500, 2000])
    def test_no_chunk_exceeds_max_chars(self, db, max_chars):
        text = _sentences(300)
        chunks = db.split_text(text, max_chars=max_chars, overlap=max_chars // 10)
        assert len(chunks) > 1
        assert all(len(c) <= max_chars for c in chunks)

    def test_default_chunk_size_is_2000(self, db):
        chunks = db.split_text(_sentences(500))
        assert len(chunks) > 1
        assert max(len(c) for c in chunks) <= 2000
        # chunks should be reasonably full, not tiny fragments
        assert all(len(c) > 1000 for c in chunks[:-1])

    def test_smaller_chunk_size_gives_more_chunks(self, db):
        text = _sentences(300)
        small = db.split_text(text, max_chars=200, overlap=20)
        large = db.split_text(text, max_chars=1000, overlap=20)
        assert len(small) > len(large)

    def test_no_text_is_lost(self, db):
        text = _sentences(200)
        chunks = db.split_text(text, max_chars=300, overlap=30)
        joined = " ".join(chunks)
        for i in range(200):
            assert f"Sentence {i:04d}" in joined

    def test_chunks_are_in_order(self, db):
        chunks = db.split_text(_sentences(200), max_chars=300, overlap=30)
        firsts = [int(c.split("Sentence ")[1][:4]) for c in chunks if "Sentence " in c]
        assert firsts == sorted(firsts)

    def test_consecutive_chunks_overlap(self, db):
        # many short paragraphs -> chunks are assembled from small units
        text = "\n\n".join(f"Para {i:03d} " + "word " * 6 + "end." for i in range(200))
        chunks = db.split_text(text, max_chars=400, overlap=100)
        assert len(chunks) > 2
        for prev, nxt in zip(chunks, chunks[1:]):
            # the start of the next chunk repeats words from the end of the previous
            assert " ".join(nxt.split()[:3]) in prev

    def test_overlap_kept_for_long_single_paragraph(self, db):
        chunks = db.split_text(_sentences(200), max_chars=400, overlap=100)
        assert len(chunks) > 2
        for prev, nxt in zip(chunks, chunks[1:]):
            assert " ".join(nxt.split()[:3]) in prev

    def test_overlap_does_not_exceed_requested_size(self, db):
        overlap = 80
        chunks = db.split_text(_sentences(200), max_chars=400, overlap=overlap)
        for prev, nxt in zip(chunks, chunks[1:]):
            shared = 0
            for k in range(min(len(prev), len(nxt)), 0, -1):
                if prev.endswith(nxt[:k]):
                    shared = k
                    break
            assert shared <= overlap

    def test_zero_overlap_means_no_repeated_text(self, db):
        chunks = db.split_text(_sentences(200), max_chars=400, overlap=0)
        seen = set()
        for c in chunks:
            for i in range(200):
                tag = f"Sentence {i:04d}"
                if tag in c:
                    assert tag not in seen
                    seen.add(tag)

    def test_prefers_paragraph_boundaries(self, db):
        p1 = "Alpha " * 20
        p2 = "Beta " * 20
        chunks = db.split_text(f"{p1}\n\n{p2}", max_chars=130, overlap=0)
        assert len(chunks) == 2
        assert chunks[0].startswith("Alpha") and "Beta" not in chunks[0]
        assert chunks[1].startswith("Beta")

    def test_long_paragraph_splits_on_sentence_boundary(self, db):
        text = " ".join(f"This is sentence number {i} of the paragraph." for i in range(60))
        chunks = db.split_text(text, max_chars=300, overlap=0)
        assert len(chunks) > 1
        assert all(c.endswith(".") for c in chunks)

    def test_unbroken_string_is_hard_split(self, db):
        chunks = db.split_text("x" * 1050, max_chars=100, overlap=0)
        assert all(len(c) <= 100 for c in chunks)
        assert sum(len(c) for c in chunks) == 1050

    def test_word_is_not_cut_mid_word_when_spaces_exist(self, db):
        text = " ".join(["supercalifragilistic"] * 100)
        chunks = db.split_text(text, max_chars=150, overlap=0)
        for c in chunks:
            assert all(w == "supercalifragilistic" for w in c.split())


class TestLineAwareChunking:
    def test_line_breaks_are_kept(self, db):
        text = "Revenue 383,285 394,328\nCost of sales 214,137 223,546\nGross margin 169,148 170,782"
        assert db.split_text(text) == [text]

    def test_text_with_no_blank_lines_is_split_on_lines(self, db):
        rows = [f"Row {i:04d} 1,234 5,678 9,012" for i in range(400)]
        chunks = db.split_text("\n".join(rows), max_chars=500, overlap=60)
        assert len(chunks) > 5
        assert all(len(c) <= 500 for c in chunks)
        for c in chunks:  # no row is cut in half
            assert all(ln in rows for ln in c.split("\n"))
        assert {ln for c in chunks for ln in c.split("\n")} == set(rows)

    def test_one_very_long_line_respects_max(self, db):
        line = _sentences(400, width=80).replace("end. ", "end.  ")
        assert "\n" not in line
        chunks = db.split_text(line, max_chars=300, overlap=50)
        assert len(chunks) > 10
        assert all(len(c) <= 300 for c in chunks)
        joined = " ".join(chunks)
        assert all(f"Sentence {i:04d}" in joined for i in range(400))

    def test_one_very_long_line_without_spaces(self, db):
        chunks = db.split_text("y" * 5000, max_chars=400, overlap=40)
        assert all(len(c) <= 400 for c in chunks)
        assert sum(len(c) for c in chunks) >= 5000

    def test_hard_wrapped_prose_is_rejoined(self, db):
        text = "The company designs, manufactures and markets smartphones\nand personal computers worldwide."
        assert db.split_text(text) == [text.replace("\n", " ")]

    def test_table_rows_are_not_rejoined(self, db):
        text = "Net sales by category are as follows in millions:\niPhone 200,583\nMac 29,984"
        assert db.split_text(text) == [text]

    def test_overlap_starts_on_a_line_boundary(self, db):
        rows = [f"Row {i:04d} 1,234 5,678 9,012" for i in range(300)]
        chunks = db.split_text("\n".join(rows), max_chars=400, overlap=100)
        for prev, nxt in zip(chunks, chunks[1:]):
            first = nxt.split("\n")[0]
            assert first in prev.split("\n")  # whole line repeated, not a fragment
            shared = "\n".join(nxt.split("\n")[: len(set(nxt.split("\n")) & set(prev.split("\n")))])
            assert len(shared) <= 100

    def test_no_line_is_lost(self, db):
        rows = [f"Row {i:04d} " + "x" * (i % 40 + 1) for i in range(500)]
        chunks = db.split_text("\n\n".join(rows), max_chars=600, overlap=80)
        seen = {ln for c in chunks for ln in c.split("\n")}
        assert set(rows) <= seen

    def test_crlf_input(self, db):
        assert db.split_text("a b\r\nc d") == ["a b\nc d"]


# ----------------------------------------------------------- split_into_sections


def _filing() -> str:
    return (
        "UNITED STATES SECURITIES AND EXCHANGE COMMISSION\n"
        "FORM 10-K\nFor the fiscal year ended September 28, 2024\n"
        "TABLE OF CONTENTS\n"
        "Item 1. Business 3\n"
        "Item 1A. Risk Factors 10\n"
        "Item 7. Management's Discussion and Analysis 30\n"
        "PART I\n"
        "Item 1. Business\n"
        "The Company designs smartphones.\n" + "Business detail. " * 20 + "\n"
        "Item 1A. Risk Factors\n"
        "Risks exist.\n" + "Risk detail. " * 20 + "\n"
        "Item 7. Management's Discussion and Analysis\n"
        "Revenue grew.\n" + "MD&A detail. " * 20 + "\n"
    )


class TestSplitIntoSections:
    @pytest.mark.parametrize("value", ["", "   \n", None])
    def test_empty_input(self, db, value):
        assert db.split_into_sections(value) == []

    def test_no_headings_returns_single_document_section(self, db):
        result = db.split_into_sections("Just some text without headings.")
        assert result == [("Document", "", "Just some text without headings.")]

    def test_sections_found_in_order(self, db):
        items = [s[0] for s in db.split_into_sections(_filing())]
        assert items == ["Cover", "Item 1", "Item 1A", "Item 7"]

    def test_titles_extracted(self, db):
        sections = {s[0]: s[1] for s in db.split_into_sections(_filing())}
        assert sections["Item 1"] == "Business"
        assert sections["Item 1A"] == "Risk Factors"
        assert sections["Item 7"] == "Management's Discussion and Analysis"

    def test_table_of_contents_is_skipped(self, db):
        sections = db.split_into_sections(_filing())
        cover = dict((s[0], s[2]) for s in sections)["Cover"]
        assert "TABLE OF CONTENTS" in cover
        bodies = [s[2] for s in sections if s[0] != "Cover"]
        assert not any("TABLE OF CONTENTS" in b for b in bodies)

    def test_heading_line_removed_from_body(self, db):
        sections = {s[0]: s[2] for s in db.split_into_sections(_filing())}
        assert sections["Item 1"].startswith("The Company designs smartphones.")
        assert not sections["Item 1A"].startswith("Item 1A")

    def test_body_content_stays_in_its_own_section(self, db):
        sections = {s[0]: s[2] for s in db.split_into_sections(_filing())}
        assert "Business detail." in sections["Item 1"]
        assert "Risk detail." not in sections["Item 1"]
        assert "Risk detail." in sections["Item 1A"]
        assert "MD&A detail." in sections["Item 7"]

    def test_cross_reference_at_line_start_is_not_a_heading(self, db):
        text = (
            "Item 1. Business\nWe sell things.\n"
            "Item 7 of this Annual Report discusses results.\n"
            "Item 7. Management's Discussion\nResults here.\n"
        )
        items = [s[0] for s in db.split_into_sections(text)]
        assert items == ["Item 1", "Item 7"]

    def test_item_letters_are_uppercased(self, db):
        text = "Item 1a. Risk Factors\nSome risk.\nItem 1b. Unresolved Staff Comments\nNone.\n"
        assert [s[0] for s in db.split_into_sections(text)] == ["Item 1A", "Item 1B"]

    def test_non_breaking_spaces_are_handled(self, db):
        text = "Item\u00a01.\u00a0Business\nWe sell things.\n"
        assert [s[0] for s in db.split_into_sections(text)] == ["Item 1"]

    def test_empty_sections_are_dropped(self, db):
        text = "Item 1. Business\nItem 2. Properties\nOffices here.\n"
        assert [s[0] for s in db.split_into_sections(text)] == ["Item 2"]


# ----------------------------------------------------- sections -> chunks pipeline


class TestSectionChunkPipeline:
    def test_chunks_never_span_sections(self, db):
        text = (
            "Item 1. Business\n" + "Alpha content here. " * 100 + "\n"
            "Item 1A. Risk Factors\n" + "Omega content here. " * 100 + "\n"
        )
        for item, _title, body in db.split_into_sections(text):
            for chunk in db.split_text(body, max_chars=300, overlap=30):
                assert len(chunk) <= 300
                assert not ("Alpha" in chunk and "Omega" in chunk)

    def test_sample_filing_chunks_within_limit(self, db):
        total = 0
        for _item, _title, body in db.split_into_sections(_filing() * 1):
            chunks = db.split_text(body, max_chars=120, overlap=20)
            assert all(len(c) <= 120 for c in chunks)
            total += len(chunks)
        assert total >= 3


# ------------------------------------------------------------ page-aware build_chunks

ALL_ITEMS = [
    "1", "1A", "1B", "1C", "2", "3", "4", "5", "6", "7", "7A", "8", "9", "9A",
    "9B", "9C", "10", "11", "12", "13", "14", "15", "16",
]
CTX = "TEST 10-K, fiscal year 2024"


def _item_pages(prefix: str = "") -> list[str]:
    """A tiny 10-K: cover, a table-of-contents page, then one page per Item."""
    toc = "TABLE OF CONTENTS\n" + "\n".join(f"Item {i}. Topic {i} section {n + 3}" for n, i in enumerate(ALL_ITEMS))
    pages = ["Cover page. Annual report.", toc]
    for n, item in enumerate(ALL_ITEMS):
        pages.append(
            f"Table of Contents\nItem\u00a0{item}.\u00a0Topic {item} section\n"
            f"Body of item {item}. " + "Detail sentence. " * 10 + f"\nTEST Inc. | 2024 Form 10-K | {n + 1}"
        )
    return pages


class TestBuildChunks:
    def test_every_item_found_once_in_order(self, db):
        chunks = db.build_chunks(_item_pages(), CTX)
        seen = []
        for c in chunks:
            if c["section"] != "Cover" and (not seen or seen[-1] != c["section"]):
                seen.append(c["section"])
        assert seen == ALL_ITEMS

    def test_table_of_contents_page_is_skipped(self, db):
        chunks = db.build_chunks(_item_pages(), CTX)
        assert not any("Topic 1A section 4" in c["text"] for c in chunks)
        assert not any(c["page_start"] == 2 for c in chunks)

    def test_pages_are_pdf_pages(self, db):
        chunks = db.build_chunks(_item_pages(), CTX)
        item_1 = [c for c in chunks if c["section"] == "1"]
        assert {c["page_start"] for c in item_1} == {3}  # cover=1, toc=2, Item 1=3
        item_16 = [c for c in chunks if c["section"] == "16"]
        assert item_16[0]["page_start"] == 2 + len(ALL_ITEMS)

    def test_section_title_stored(self, db):
        chunks = db.build_chunks(_item_pages(), CTX)
        c = next(c for c in chunks if c["section"] == "1A")
        assert c["section_title"] == "Topic 1A section"

    def test_headers_and_footers_removed(self, db):
        chunks = db.build_chunks(_item_pages(), CTX)
        assert not any("2024 Form 10-K |" in c["text"] for c in chunks)
        assert not any("Table of Contents" in c["text"] for c in chunks)

    def test_context_line_counts_toward_size(self, db):
        pages = _item_pages()
        pages[5] = pages[5] + "\n" + "More filler sentence here. " * 400
        chunks = db.build_chunks(pages, CTX, max_chars=500, overlap=50)
        assert all(len(c["text"]) <= 500 for c in chunks)
        item = next(c for c in chunks if c["section"] == "1B")
        assert item["text"].startswith(f"{CTX}, 1B: Topic 1B section\n")

    def test_no_chunk_mixes_two_items(self, db):
        chunks = db.build_chunks(_item_pages(), CTX, max_chars=300, overlap=30)
        for c in chunks:
            for other in ALL_ITEMS:
                if other != c["section"]:
                    assert f"Body of item {other}. " not in c["text"]

    def test_chunk_spanning_pages_has_page_range(self, db):
        pages = ["Item 1. Business", "Alpha " * 40, "Beta " * 40]
        chunks = db.build_chunks(pages, CTX, max_chars=1000, overlap=0)
        assert len(chunks) == 1
        assert (chunks[0]["page_start"], chunks[0]["page_end"]) == (2, 3)

    def test_no_internal_markers_leak(self, db):
        for c in db.build_chunks(_item_pages(), CTX):
            assert not any(0xE000 <= ord(ch) <= 0xE007 for ch in c["text"])

    def test_without_headings_falls_back_to_pages(self, db):
        pages = ["First page text. " * 5, "Second page text. " * 5]
        chunks = db.build_chunks(pages, CTX)
        assert [(c["page_start"], c["page_end"], c["section"]) for c in chunks] == [
            (1, 1, ""),
            (2, 2, ""),
        ]

    def test_empty_input(self, db):
        assert db.build_chunks([], CTX) == []
        assert db.build_chunks(["", " "], CTX) == []


class TestTables:
    def _pages(self):
        rows = "\n".join(
            f"Region{i} $ {100 + i},000 {i} % $ {90 + i},000" for i in range(40)
        )
        table = (
            "The following table shows net sales (dollars in millions):\n"
            "2024 Change 2023\n" + rows
        )
        return ["Item 7. MD&A", "Intro text here.\n" + table + "\nClosing remarks."]

    def test_split_table_repeats_title_and_columns(self, db):
        chunks = db.build_chunks(self._pages(), CTX, max_chars=700, overlap=0)
        table_chunks = [c for c in chunks if "Region" in c["text"]]
        assert len(table_chunks) > 2
        for c in table_chunks:
            assert "The following table shows net sales (dollars in millions):" in c["text"]
            assert "2024 Change 2023" in c["text"]
            assert len(c["text"]) <= 700

    def test_table_rows_stay_on_separate_lines(self, db):
        chunks = db.build_chunks(self._pages(), CTX, max_chars=700, overlap=0)
        lines = [l for c in chunks for l in c["text"].split("\n") if l.startswith("Region")]
        assert len(lines) == 40
        assert all(l.count("Region") == 1 for l in lines)

    def test_small_table_is_not_duplicated(self, db):
        chunks = db.build_chunks(self._pages(), CTX)
        assert sum("2024 Change 2023" in c["text"] for c in chunks) == 1


SAMPLES = sorted((BACKEND_DIR.parent / "shared" / "10K").glob("*_10K.pdf"))


@pytest.mark.skipif(not SAMPLES, reason="sample PDFs not present")
@pytest.mark.parametrize("pdf", SAMPLES, ids=lambda p: p.name)
def test_sample_pdf(db, pdf):
    from pypdf import PdfReader

    pages = [p.extract_text() or "" for p in PdfReader(str(pdf)).pages]
    chunks = db.build_chunks(pages, "X 10-K, fiscal year 2024")
    seen = []
    for c in chunks:
        if c["section"] and c["section"] != "Cover" and (not seen or seen[-1] != c["section"]):
            seen.append(c["section"])
    assert len(seen) == len(set(seen)), "an Item appears in two places"
    assert seen == [i for i in ALL_ITEMS if i in seen], "Items out of order"
    if "_2025_10K" in pdf.name and pdf.name.startswith("TSLA"):
        assert seen == ["10", "11", "12", "13", "14", "15"]  # a Part III amendment
    else:
        assert seen == ALL_ITEMS
    assert all(1 <= c["page_start"] <= c["page_end"] <= len(pages) for c in chunks)
    assert all(len(c["text"]) <= 2000 for c in chunks)
