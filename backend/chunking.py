"""Text splitting and chunking for 10-K filings (no external dependencies)."""
import re

ROW_SEP = "\ue002"  # stands in for a newline inside a table so rows survive splitting


_TERMINAL = (".", ":", ";", "!", "?", ")", '"', "\u201d")


def _is_wrapped(line: str, nxt: str) -> bool:
    """
    True if `line` looks like a hard-wrapped piece of prose that continues on
    `nxt`. Table rows, headings and short lines are never joined.
    """
    if len(line) < 40 or not nxt or not nxt[0].islower():
        return False
    if line.endswith(_TERMINAL):
        return False
    digits = sum(ch.isdigit() for ch in line)
    return digits / len(line) < 0.2


def _split_long(line: str, max_chars: int, unit_max: int) -> list[str]:
    """Break a line longer than max_chars at a sentence, then a space, then anywhere."""
    pieces = []
    while len(line) > max_chars:
        cut = line.rfind(". ", 0, unit_max)
        cut = cut + 1 if cut > unit_max // 2 else line.rfind(" ", 0, unit_max)
        if cut <= 0:
            cut = unit_max
        pieces.append(line[:cut].strip())
        line = line[cut:].strip()
    if line:
        pieces.append(line)
    return pieces


def _tail(units: list[str], overlap: int) -> list[str]:
    """Trailing whole units (lines/sentences) of a chunk that fit in `overlap` chars."""
    if overlap <= 0:
        return []
    out: list[str] = []
    size = 0
    for unit in reversed(units):
        if unit == "":
            if out:
                out.append(unit)
            continue
        if size + len(unit) + (1 if out else 0) > overlap:
            break
        size += len(unit) + (1 if out else 0)
        out.append(unit)
    if not any(out):
        # The last unit alone is too big: take its tail, starting at a word.
        last = next((u for u in reversed(units) if u), "")
        piece = last[-overlap:]
        if len(piece) < len(last) and " " in piece:
            piece = piece[piece.index(" ") + 1 :]
        return [piece] if piece and len(piece) < len(last) else []
    out.reverse()
    while out and out[0] == "":
        out.pop(0)
    return out


def split_text(text: str, max_chars: int = 2000, overlap: int = 200) -> list[str]:
    """
    Splits text into chunks of at most `max_chars`. Line breaks are kept inside
    chunks (table rows depend on them); only hard-wrapped prose lines are
    re-joined. Cuts fall on line boundaries first, then sentences, then spaces,
    then a hard character limit. Consecutive chunks share up to `overlap`
    characters, starting at a line or sentence boundary.
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]

    # Re-join hard-wrapped prose; "" marks a blank line (paragraph break).
    merged: list[str] = []
    for ln in lines:
        if merged and merged[-1] and ln and _is_wrapped(merged[-1], ln):
            merged[-1] = f"{merged[-1]} {ln}"
        elif ln or (merged and merged[-1]):
            merged.append(ln)

    # Keep room for the overlap tail beside any single unit.
    unit_max = max(max_chars - overlap - 1, max_chars // 2)
    units: list[str] = []
    for ln in merged:
        units.extend(_split_long(ln, max_chars, unit_max) if len(ln) > max_chars else [ln])

    chunks: list[str] = []
    current: list[str] = []
    size = 0  # length of "\n".join(current)

    def emit() -> None:
        chunk = "\n".join(current).strip()
        if chunk:
            chunks.append(chunk)

    for unit in units:
        add = len(unit) + (1 if current else 0)
        if current and size + add > max_chars:
            emit()
            carried = _tail(current, overlap)
            current = carried
            size = len("\n".join(current))
            if current and size + len(unit) + 1 > max_chars:
                current, size = [], 0
            add = len(unit) + (1 if current else 0)
        if not current and unit == "":
            continue
        current.append(unit)
        size += add
    emit()
    return chunks


_ITEM_HEADING = re.compile(
    r"^[ \t]*item[ \t]+(\d{1,2}[A-C]?)\b\.?[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE
)


_NBSP = re.compile(r"[\u00a0\u202f\u2009\u2007]")


def _item_order(item: str) -> int:  # "Item 1A" -> 11, "Item 10" -> 100
    m = re.match(r"Item (\d+)([A-C]?)", item)
    return int(m.group(1)) * 10 + (ord(m.group(2)) - 64 if m.group(2) else 0)


def _select_headings(text: str, skip: list[tuple[int, int]] = ()) -> list[tuple[int, int, str, str]]:
    """
    Returns the real Item headings of a 10-K as (start, end, "Item 1A", title),
    where `end` is where the next heading starts. `text` must already have
    non-breaking spaces normalised. Headings inside `skip` ranges are ignored.

    - Table-of-contents entries (titles ending in a page number) are skipped.
    - Cross-references that start a line ("Item 15 of this Annual Report...")
      are ignored because a heading's title never starts lowercase.
    - Real headings appear in increasing Item order; stray matches break that
      order and cover little text, so the in-order chain of headings that covers
      the most text is chosen (weighted longest increasing subsequence).
    """
    heads = []
    for m in _ITEM_HEADING.finditer(text):
        if any(a <= m.start() < b for a, b in skip):
            continue
        title = m.group(2).strip()
        if title and title[0].islower():
            continue
        if re.search(r"\s\d{1,3}$", title):  # table-of-contents line ("... 17")
            continue
        heads.append((m.start(), "Item " + m.group(1).upper(), title))
    if not heads:
        return []

    n = len(heads)
    weight = [
        (heads[i + 1][0] if i + 1 < n else len(text)) - heads[i][0] for i in range(n)
    ]
    best_score = weight[:]
    prev = [-1] * n
    for i in range(n):
        for j in range(i):
            if _item_order(heads[j][1]) < _item_order(heads[i][1]) and best_score[j] + weight[i] > best_score[i]:
                best_score[i] = best_score[j] + weight[i]
                prev[i] = j
    i = max(range(n), key=lambda k: best_score[k])
    chain = []
    while i != -1:
        chain.append(i)
        i = prev[i]
    chain.reverse()

    kept = []
    for pos, i in enumerate(chain):
        end = heads[chain[pos + 1]][0] if pos + 1 < len(chain) else len(text)
        kept.append((heads[i][0], end, heads[i][1], heads[i][2]))
    return kept


def split_into_sections(text: str) -> list[tuple[str, str, str]]:
    """
    Splits a 10-K into (section, title, body) tuples at "Item N." headings,
    e.g. ("Item 1A", "Risk Factors", "...").

    - Text before the first heading is returned as ("Cover", "", ...).
    - If no headings are found, the whole text is one ("Document", "", ...).
    """
    text = _NBSP.sub(" ", text or "")
    kept = _select_headings(text)
    if not kept:
        return [("Document", "", text)] if text.strip() else []

    sections = []
    cover = text[: kept[0][0]].strip()
    if cover:
        sections.append(("Cover", "", cover))
    for start, end, item, title in kept:
        body = text[start:end].strip()
        # Drop the heading line itself; the section name is stored as metadata.
        body = body.split("\n", 1)[1].strip() if "\n" in body else ""
        if body:
            sections.append((item, title, body))
    return sections


# --------------------------------------------------------------- page-aware chunks

TOC_MIN_HEADINGS = 10  # a page with this many Item headings is the table of contents


def strip_repeated_lines(
    pages: list[str], edge: int = 3, min_frac: float = 0.3, min_count: int = 3
) -> list[str]:
    """
    Removes running headers and footers: lines among the first/last `edge` lines
    of a page that, ignoring digits and case, recur on at least `min_frac` of the
    pages (e.g. "Table of Contents", "Apple Inc. | 2024 Form 10-K | 18", "18").
    """

    def norm(line: str) -> str:
        return re.sub(r"\d+", "#", " ".join(_NBSP.sub(" ", line).split())).lower()

    def edges(lines: list[str]) -> set[int]:
        idx = [i for i, l in enumerate(lines) if l.strip()]
        return set(idx[:edge]) | set(idx[-edge:])

    split = [p.split("\n") for p in pages]
    counts: dict[str, int] = {}
    for lines in split:
        for key in {norm(lines[i]) for i in edges(lines)}:
            counts[key] = counts.get(key, 0) + 1
    threshold = max(min_count, min_frac * len(pages))
    repeated = {k for k, c in counts.items() if c >= threshold}

    cleaned = []
    for lines in split:
        drop = {
            i
            for i in edges(lines)
            if norm(lines[i]) in repeated and not _ITEM_HEADING.match(_NBSP.sub(" ", lines[i]))
        }
        cleaned.append("\n".join(l for i, l in enumerate(lines) if i not in drop))
    return cleaned


_MARK = re.compile("\ue000(\\d+)\ue001")  # page marker
_BLOCK = re.compile("\ue003(\\d+)\ue004|(\ue005)")  # table start (id) / table end
_PRIV = re.compile("[\ue000-\ue007]")
_NUM = re.compile(r"^\(?[\d][\d,\.]*\)?%?\)?$")
TABLE_RESERVE = 250  # room kept in chunks for a repeated table title + column headings


def _is_row(line: str) -> bool:
    """A table row: mostly numbers once $ and % signs are ignored."""
    toks = [t for t in line.split() if t not in ("$", "%", "|")]
    nums = sum(1 for t in toks if _NUM.match(t))
    return nums >= 2 and nums * 2 >= len(toks)


def _mark_tables(body: str) -> tuple[str, dict[str, str]]:
    """
    Finds tables (3+ consecutive numeric rows) in `body` and keeps their rows on
    separate lines through splitting (ROW_SEP instead of "\\n"). Each table is
    wrapped in start/end markers; returns the marked body and {table id: header},
    where the header is the table's title line and column-heading row, if found.
    """
    lines = body.split("\n")
    rows = [_is_row(l) for l in lines]
    out: list[str] = []
    headers: dict[str, str] = {}
    i = 0
    while i < len(lines):
        if not rows[i]:
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and rows[j]:
            j += 1
        if j - i < 3:
            out.extend(lines[i:j])
            i = j
            continue
        title = ""
        if out:
            prev = out[-1].strip()
            if prev and not _MARK.fullmatch(prev) and len(prev) <= 200 and (
                prev.endswith(":") or "table" in prev.lower() or len(prev) <= 80
            ):
                title = out.pop().strip()
        first = lines[i].strip()
        columns = first if not re.search(r"[,$%()]", first) else ""
        tid = str(len(headers))
        parts = [p for p in (title, columns) if p]
        header = "\n".join(parts)
        if len(header) > TABLE_RESERVE - 1:
            header = columns if len(columns) <= TABLE_RESERVE - 1 else ""
        headers[tid] = header
        block = ROW_SEP.join(([title] if title else []) + [l.strip() for l in lines[i:j]])
        out.append(f"\ue003{tid}\ue004{block}\ue005{ROW_SEP}")
        i = j
    return "\n".join(out), headers


def _chunks_with_pages(body: str, first_page: int, max_chars: int, overlap: int):
    """Chunks `body` -> [(text, page_start, page_end)], repeating table headers."""
    body, headers = _mark_tables(body)
    reserve = TABLE_RESERVE if headers else 0
    out = []
    cur = first_page
    table = None  # id of the table the previous chunk ended inside
    for chunk in split_text(body, max_chars - reserve, overlap):
        marks = [(m.start(), int(m.group(1))) for m in _MARK.finditer(chunk)]
        start = marks[0][1] if marks and marks[0][0] == 0 else cur
        end = marks[-1][1] if marks else cur
        cur = end

        events = [(m.group(1), m.group(2)) for m in _BLOCK.finditer(chunk)]
        carried = ""
        if table is not None and not any(tid == table for tid, _ in events):
            carried = headers.get(table, "")
        for tid, ended in events:
            table = None if ended else tid

        text = _clean(chunk)
        if carried and all(line in text for line in carried.split("\n")):
            carried = ""  # the overlap already brought the header along
        if text:
            out.append((f"{carried}\n{text}" if carried else text, start, end))
    return out


def _clean(chunk: str) -> str:
    """Strips markers and collapses whitespace, keeping table rows on their own lines."""
    chunk = _MARK.sub("", chunk)
    chunk = re.sub("\ue003\\d+\ue004|\ue005", "", chunk)
    text = " ".join(chunk.split()).replace(ROW_SEP, "\n")
    return re.sub(r" *\n[ \n]*", "\n", text).strip()


def build_chunks(
    pages: list[str], context: str = "", max_chars: int = 2000, overlap: int = 200
) -> list[dict]:
    """
    Splits a 10-K, given as one string per PDF page, into chunks:

        {"text", "page_start", "page_end", "section", "section_title"}

    - Page numbers are 1-based PDF page numbers, not the printed ones.
    - Repeated headers/footers are removed and the table-of-contents page skipped.
    - A chunk never crosses from one Item into another.
    - Every chunk starts with a context line (`context` + the section, e.g.
      "AAPL 10-K, fiscal year 2024, Item 7: MD&A") that counts toward `max_chars`.
    - If no Item headings are found, each page is chunked on its own with an
      empty section.
    """
    pages = strip_repeated_lines([_NBSP.sub(" ", p or "") for p in pages])

    toc_pages = {
        n
        for n, p in enumerate(pages, 1)
        if len(_ITEM_HEADING.findall(p)) >= TOC_MIN_HEADINGS
    }

    def header(section: str, title: str) -> str:
        label = f"{section}: {title}" if section and title else section
        return ", ".join(x for x in (context, label) if x)

    def emit(section: str, title: str, body: str, first_page: int, out: list[dict]):
        head = header(section, title)
        budget = max_chars - len(head) - 1 if head else max_chars
        for text, p0, p1 in _chunks_with_pages(body, first_page, budget, overlap):
            out.append(
                {
                    "text": f"{head}\n{text}" if head else text,
                    "page_start": p0,
                    "page_end": p1,
                    "section": section,
                    "section_title": title,
                }
            )

    # One text with a marker line at the start of every page.
    text, starts = "", []
    for n, p in enumerate(pages, 1):
        starts.append(len(text))
        if n not in toc_pages:
            text += f"\ue000{n}\ue001\n{p}\n"
    skip = [(starts[n - 1], starts[n] if n < len(starts) else len(text)) for n in toc_pages]

    def page_at(pos: int) -> int:
        return max(1, sum(1 for s in starts if s <= pos))

    kept = _select_headings(text)
    kept = _select_headings(text, skip) if skip else kept
    out: list[dict] = []

    if not kept:  # no recognisable headings: chunk page by page
        for n, p in enumerate(pages, 1):
            if n not in toc_pages:
                emit("", "", f"\ue000{n}\ue001\n{p}", n, out)
        return out

    def trim(body: str) -> str:  # drop a trailing marker belonging to the next page
        return re.sub("\ue000\\d+\ue001\\s*$", "", body.strip())

    cover = trim(text[: kept[0][0]])
    if _PRIV.sub("", _MARK.sub("", cover)).strip():
        emit("Cover", "", cover, page_at(0), out)
    for start, end, item, title in kept:
        body = trim(text[start:end])
        body = body.split("\n", 1)[1] if "\n" in body else ""
        if not body.strip() and title:
            body = title  # e.g. "Item 6. [Reserved]": keep the Item findable
        if body.strip():
            emit(item.removeprefix("Item "), title, body, page_at(start), out)
    return out
