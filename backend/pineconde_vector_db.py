from pinecone import Pinecone
import logging
import os
import threading
from io import BytesIO
from dotenv import load_dotenv
from pypdf import PdfReader
from config.settings import load_config
from chunking import build_chunks
from filing_names import ORIGINAL, doc_amendment_number
from fiscal import extract_period_end, hit_fiscal_year

logger = logging.getLogger(__name__)
load_dotenv(override=True)

NAMESPACE = "10k-filings"

# Nothing below talks to Pinecone until it is first needed, so the app starts (and
# its health check passes) even when Pinecone is slow, unreachable or not set up.
_lock = threading.Lock()
_index = None


class PineconeUnavailable(RuntimeError):
    """Pinecone can't be used yet: no key, or no index. The message can be shown."""


def _settings() -> tuple[str, str, str]:
    """(index name, embedding model, region) from config.json."""
    try:
        config = load_config()
    except Exception as exc:  # pragma: no cover - defensive logging
        logger.error("Failed to load configuration for Pinecone settings", exc_info=exc)
        config = None
    return (
        getattr(config, "INDEX_NAME", None),
        getattr(config, "EMBED_MODEL", None),
        getattr(config, "PINECONE_REGION", None),
    )


def get_index(create: bool = False):
    """
    The Pinecone index, set up on first use and reused after that.

    create=False (reading): if the index doesn't exist, raises PineconeUnavailable.
    create=True (writing): creates the index first when it doesn't exist.
    A failed attempt is not remembered, so the next call tries again.
    """
    global _index
    if _index is not None:
        return _index
    with _lock:
        if _index is None:
            api_key = os.getenv("PINECONE_API_KEY")
            if not api_key:
                raise PineconeUnavailable(
                    "PINECONE_API_KEY environment variable is not set; "
                    "cannot reach Pinecone."
                )
            name, model, region = _settings()
            client = Pinecone(api_key)
            if not client.has_index(name):
                if not create:
                    raise PineconeUnavailable(
                        f"The Pinecone index '{name}' doesn't exist yet. "
                        "Download a filing to create it."
                    )
                client.create_index_for_model(
                    name=name,
                    cloud="aws",
                    region=region,
                    embed={"model": model, "field_map": {"text": "chunk_text"}},
                )
            _index = client.Index(name)
    return _index


def _extract_pages_from_pdf_bytes(pdf_bytes: bytes) -> list[str]:
    """
    Extracts text from a PDF represented as bytes, one string per page. The list
    index is the PDF page number minus one (the printed page number differs).
    """
    if not pdf_bytes:
        return []

    reader = PdfReader(BytesIO(pdf_bytes))
    pages: list[str] = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    return pages


def is_filing_indexed(ticker: str, fiscal_year, doc: str = ORIGINAL) -> bool:
    """
    True if this filing's first chunk is already in Pinecone. Record IDs are
    deterministic (<ticker>_<year>_<doc>_<n>), so one fetch is enough.
    """
    record_id = f"{_id_prefix((ticker or '').upper().strip(), str(fiscal_year).strip(), doc)}0"
    try:
        response = get_index().fetch(ids=[record_id], namespace=NAMESPACE)
    except PineconeUnavailable:
        return False  # not set up yet, so nothing is indexed
    except Exception as exc:  # pragma: no cover - external dependency
        logger.warning("Could not check index for %s; assuming not indexed.", record_id, exc_info=exc)
        return False
    vectors = getattr(response, "vectors", None) or {}
    return record_id in vectors


def _id_prefix(ticker: str, year: str, doc: str = ORIGINAL) -> str:
    return f"{ticker}_{year}_{doc}_"


def build_records(
    pdf_bytes: bytes,
    ticker: str,
    fiscal_year,
    period_end: str | None = None,
    filing_year: int | None = None,
    source_file: str | None = None,
    doc: str = ORIGINAL,
) -> list[dict]:
    """Extract, section and chunk a 10-K PDF into Pinecone records (no I/O to Pinecone)."""
    ticker = (ticker or "").upper().strip()
    year = str(fiscal_year).strip()
    if not ticker or not year:
        raise ValueError("Both ticker and fiscal year are required for indexing.")

    pages = _extract_pages_from_pdf_bytes(pdf_bytes)
    if not period_end:
        period_end = extract_period_end("\n".join(pages))

    # Sections are chunked separately, so a chunk never spans two Items. Each
    # chunk starts with a context line and carries its PDF page range.
    amendment_no = doc_amendment_number(doc)
    form = "10-K/A" if amendment_no else "10-K"
    label = f"10-K/A (Amendment No. {amendment_no})" if amendment_no else "10-K"
    chunks = build_chunks(pages, context=f"{ticker} {label}, fiscal year {year}")

    records = []
    for i, chunk in enumerate(chunks):
        records.append(
            {
                "_id": f"{_id_prefix(ticker, year, doc)}{i}",
                "chunk_text": chunk["text"],
                "ticker": ticker,
                "fiscal_year": int(year),
                "form_type": form,
                "section": chunk["section"],
                "section_title": chunk["section_title"],
                "page_start": chunk["page_start"],
                "page_end": chunk["page_end"],
                "chunk_index": i,
                **({"amendment_no": amendment_no} if amendment_no else {}),
                **({"period_end": period_end} if period_end else {}),
                **({"filing_year": int(filing_year)} if filing_year else {}),
                **({"source_file": source_file} if source_file else {}),
            }
        )
    return records


def list_filing_ids(ticker: str, fiscal_year, namespace: str = NAMESPACE, doc: str = ORIGINAL) -> list[str]:
    """All record IDs currently stored for this filing."""
    prefix = _id_prefix((ticker or "").upper().strip(), str(fiscal_year).strip(), doc)
    ids: list[str] = []
    for page in get_index().list(prefix=prefix, namespace=namespace):
        ids.extend(page)
    return ids


def delete_filing_records(ticker: str, fiscal_year, namespace: str = NAMESPACE, doc: str = ORIGINAL) -> int:
    """Deletes every stored record of one filing. Returns how many were deleted."""
    ids = list_filing_ids(ticker, fiscal_year, namespace, doc)
    for start in range(0, len(ids), 1000):
        get_index().delete(ids=ids[start : start + 1000], namespace=namespace)
    return len(ids)


def index_filing_records(
    records: list[dict],
    ticker: str,
    fiscal_year,
    namespace: str = NAMESPACE,
    dry_run: bool = False,
    doc: str = ORIGINAL,
) -> dict:
    """
    Write `records` first, then delete any stored IDs for this filing that are
    not in the new set. A failure while writing leaves the old vectors intact,
    so the filing stays searchable. Returns {"chunks", "existing", "stale"}.
    """
    ticker = (ticker or "").upper().strip()
    year = str(fiscal_year).strip()
    new_ids = {r["_id"] for r in records}
    if not dry_run:
        get_index(create=True)  # writing is what creates a missing index
    existing = list_filing_ids(ticker, year, namespace, doc)
    stale = sorted(set(existing) - new_ids)
    summary = {"chunks": len(records), "existing": len(existing), "stale": stale}

    if dry_run:
        return summary

    # Pinecone limits upsert_records batches (96 for text records).
    batch_size = 96
    for start in range(0, len(records), batch_size):
        try:
            get_index().upsert_records(namespace, records[start : start + batch_size])
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error(
                "Error upserting 10-K records into Pinecone for %s in %s",
                ticker,
                year,
                exc_info=exc,
            )
            raise

    for start in range(0, len(stale), 1000):
        get_index().delete(ids=stale[start : start + 1000], namespace=namespace)
    return summary


def index_10k_pdf_bytes(
    pdf_bytes: bytes,
    ticker: str,
    fiscal_year,
    period_end: str | None = None,
    filing_year: int | None = None,
    source_file: str | None = None,
    namespace: str = NAMESPACE,
    dry_run: bool = False,
    doc: str = ORIGINAL,
) -> dict | None:
    """
    Single entry point for indexing a 10-K PDF, used by both the download path
    and scripts.reindex. Embedding happens server-side.

    `fiscal_year` is the fiscal year the filing covers (TSLA's 10-K filed in 2024
    for the year ended 2023-12-31 is fiscal 2023); `filing_year` is the year it
    was submitted. `period_end` is the ISO date the fiscal year ended. `doc` is
    "10K" for the original report or "10KA<n>" for amendment n (see amendment_doc).
    """
    ticker = (ticker or "").upper().strip()
    year = str(fiscal_year).strip()
    records = build_records(
        pdf_bytes, ticker, year, period_end, filing_year, source_file, doc
    )
    if not records:
        # Never prune when extraction yields nothing: keep the existing vectors.
        logger.warning(
            "No text extracted from 10-K PDF for %s in %s; skipping indexing.",
            ticker,
            year,
        )
        return None

    logger.info(
        "Indexing 10-K PDF for %s in %s into Pinecone (%d chunks).",
        ticker,
        year,
        len(records),
    )
    summary = index_filing_records(records, ticker, year, namespace, dry_run, doc)
    if summary["stale"]:
        logger.info(
            "%s %s: %s %d stale records.",
            ticker, year, "would delete" if dry_run else "deleted", len(summary["stale"]),
        )
    return summary


SEARCH_FIELDS = [
    "chunk_text", "ticker", "fiscal_year", "filing_year", "section",
    "section_title", "page_start", "page_end", "source_file", "period_end",
    "form_type", "amendment_no",
]


# A filing stored under its filing year is stored one year higher than the year it
# covers. So a search for year Y looks under the stored years Y and Y + 1, each in
# its own query (one filing can't crowd the other out of the results), and keeps
# only the passages whose period end really falls in Y. Extra passages are fetched
# because the wrong-year ones are thrown away.
_OVERFETCH = 3
_MAX_FETCH = 100


def search_filings(
    query: str,
    ticker: str | None = None,
    fiscal_year: int | None = None,
    top_k: int = 5,
    section: str | None = None,
    namespace: str = NAMESPACE,
) -> list[dict]:
    """
    Semantic search over indexed filings. Returns the best passages as dicts with
    the SEARCH_FIELDS, optionally limited to a ticker, fiscal year or Item
    (`section`, e.g. "1A"). Used by the chat.

    `fiscal_year` is matched against the year the filing covers (see
    fiscal.hit_fiscal_year), not only the year it was stored under.
    """
    base: dict = {}
    if ticker:
        base["ticker"] = ticker.upper().strip()
    if section:
        base["section"] = section.upper().replace("ITEM", "").strip()
    wanted = int(fiscal_year) if fiscal_year else None
    index = get_index()

    def run(metadata_filter: dict, top: int) -> list:
        response = index.search(
            namespace=namespace,
            query={
                "inputs": {"text": query},
                "top_k": top,
                **({"filter": metadata_filter} if metadata_filter else {}),
            },
            fields=SEARCH_FIELDS,
        )
        return response.result.hits

    if not wanted:
        return [dict(hit.fields) for hit in run(base, top_k)]

    def collect(fetch: int) -> tuple[list, bool]:
        """(matching passages with scores, whether any query came back full)."""
        scored, full = [], False
        for stored_year in (wanted, wanted + 1):
            hits = run({**base, "fiscal_year": stored_year}, fetch)
            full = full or len(hits) >= fetch
            for hit in hits:
                fields = dict(hit.fields)
                if hit_fiscal_year(fields) == wanted:
                    scored.append((getattr(hit, "_score", 0) or 0, fields))
        return scored, full

    fetch = min(top_k * _OVERFETCH, _MAX_FETCH)
    scored, full = collect(fetch)
    # Too few survived and a query was cut off at `fetch`: more may be waiting
    # behind the wrong-year passages, so look deeper once.
    if len(scored) < top_k and full and fetch < _MAX_FETCH:
        scored, _ = collect(_MAX_FETCH)
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [fields for _, fields in scored[:top_k]]


QUESTIONS_NAMESPACE = "questions"


def index_question(question_id: int, text: str) -> None:
    """Stores a question in its own namespace, so similar wording can be found."""
    get_index().upsert_records(
        QUESTIONS_NAMESPACE, [{"_id": str(question_id), "chunk_text": text}]
    )


def delete_questions(question_ids: list[int]) -> None:
    """Removes questions from the similar-question index."""
    ids = [str(i) for i in question_ids]
    for start in range(0, len(ids), 1000):
        get_index().delete(ids=ids[start : start + 1000], namespace=QUESTIONS_NAMESPACE)


def find_similar_questions(text: str, top_k: int = 3) -> list[tuple[int, float, str]]:
    """Returns (question id, similarity score, stored question text), best first."""
    response = get_index().search(
        namespace=QUESTIONS_NAMESPACE,
        query={"inputs": {"text": text}, "top_k": top_k},
        fields=["chunk_text"],
    )
    return [
        (int(hit["_id"]), float(hit["_score"]), hit.fields.get("chunk_text", ""))
        for hit in response.result.hits
    ]
