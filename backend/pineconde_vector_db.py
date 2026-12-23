from pinecone import Pinecone, ServerlessSpec
import logging
import os
from io import BytesIO
from dotenv import load_dotenv
from pypdf import PdfReader
from config.settings import load_config
from chunking import build_chunks
from fiscal import extract_period_end

logger = logging.getLogger(__name__)
load_dotenv(override=True)

PINECONE_API_KEY = os.getenv("PINECONE_API_KEY")

if not PINECONE_API_KEY:
    raise RuntimeError(
        "PINECONE_API_KEY environment variable is not set; "
        "cannot initialize Pinecone client."
    )

pc = Pinecone(PINECONE_API_KEY)

try:
    _config = load_config()
except Exception as exc:  # pragma: no cover - defensive logging
    logger.error("Failed to load configuration for Pinecone settings", exc_info=exc)
    _config = None

# Prefer values from config.json, fall back to environment variables, then defaults.
INDEX_NAME = getattr(_config, "INDEX_NAME", None)
EMBED_MODEL = getattr(_config, "EMBED_MODEL", None)
REGION = getattr(_config, "PINECONE_REGION", None)

if not pc.has_index(INDEX_NAME):
    pc.create_index_for_model(
        name=INDEX_NAME,
        cloud="aws",
        region=REGION,
        embed={
            "model": EMBED_MODEL,
            "field_map": {"text": "chunk_text"},
        },
    )

NAMESPACE = "10k-filings"
index = pc.Index(INDEX_NAME)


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


def is_filing_indexed(ticker: str, fiscal_year) -> bool:
    """
    True if this filing's first chunk is already in Pinecone. Record IDs are
    deterministic (<ticker>_<year>_10K_<n>), so one fetch is enough.
    """
    record_id = f"{(ticker or '').upper().strip()}_{str(fiscal_year).strip()}_10K_0"
    try:
        response = index.fetch(ids=[record_id], namespace=NAMESPACE)
    except Exception as exc:  # pragma: no cover - external dependency
        logger.warning("Could not check index for %s; assuming not indexed.", record_id, exc_info=exc)
        return False
    vectors = getattr(response, "vectors", None) or {}
    return record_id in vectors


def _id_prefix(ticker: str, year: str) -> str:
    return f"{ticker}_{year}_10K_"


def build_records(
    pdf_bytes: bytes,
    ticker: str,
    fiscal_year,
    period_end: str | None = None,
    filing_year: int | None = None,
    source_file: str | None = None,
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
    chunks = build_chunks(pages, context=f"{ticker} 10-K, fiscal year {year}")

    records = []
    for i, chunk in enumerate(chunks):
        records.append(
            {
                "_id": f"{_id_prefix(ticker, year)}{i}",
                "chunk_text": chunk["text"],
                "ticker": ticker,
                "fiscal_year": int(year),
                "form_type": "10-K",
                "section": chunk["section"],
                "section_title": chunk["section_title"],
                "page_start": chunk["page_start"],
                "page_end": chunk["page_end"],
                "chunk_index": i,
                **({"period_end": period_end} if period_end else {}),
                **({"filing_year": int(filing_year)} if filing_year else {}),
                **({"source_file": source_file} if source_file else {}),
            }
        )
    return records


def list_filing_ids(ticker: str, fiscal_year, namespace: str = NAMESPACE) -> list[str]:
    """All record IDs currently stored for this filing."""
    prefix = _id_prefix((ticker or "").upper().strip(), str(fiscal_year).strip())
    ids: list[str] = []
    for page in index.list(prefix=prefix, namespace=namespace):
        ids.extend(page)
    return ids


def index_filing_records(
    records: list[dict],
    ticker: str,
    fiscal_year,
    namespace: str = NAMESPACE,
    dry_run: bool = False,
) -> dict:
    """
    Write `records` first, then delete any stored IDs for this filing that are
    not in the new set. A failure while writing leaves the old vectors intact,
    so the filing stays searchable. Returns {"chunks", "existing", "stale"}.
    """
    ticker = (ticker or "").upper().strip()
    year = str(fiscal_year).strip()
    new_ids = {r["_id"] for r in records}
    existing = list_filing_ids(ticker, year, namespace)
    stale = sorted(set(existing) - new_ids)
    summary = {"chunks": len(records), "existing": len(existing), "stale": stale}

    if dry_run:
        return summary

    # Pinecone limits upsert_records batches (96 for text records).
    batch_size = 96
    for start in range(0, len(records), batch_size):
        try:
            index.upsert_records(namespace, records[start : start + batch_size])
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error(
                "Error upserting 10-K records into Pinecone for %s in %s",
                ticker,
                year,
                exc_info=exc,
            )
            raise

    for start in range(0, len(stale), 1000):
        index.delete(ids=stale[start : start + 1000], namespace=namespace)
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
) -> dict | None:
    """
    Single entry point for indexing a 10-K PDF, used by both the download path
    and scripts.reindex. Embedding happens server-side.

    `fiscal_year` is the fiscal year the filing covers (TSLA's 10-K filed in 2024
    for the year ended 2023-12-31 is fiscal 2023); `filing_year` is the year it
    was submitted. `period_end` is the ISO date the fiscal year ended.
    """
    ticker = (ticker or "").upper().strip()
    year = str(fiscal_year).strip()
    records = build_records(
        pdf_bytes, ticker, year, period_end, filing_year, source_file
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
    summary = index_filing_records(records, ticker, year, namespace, dry_run)
    if summary["stale"]:
        logger.info(
            "%s %s: %s %d stale records.",
            ticker, year, "would delete" if dry_run else "deleted", len(summary["stale"]),
        )
    return summary


SEARCH_FIELDS = [
    "chunk_text", "ticker", "fiscal_year", "filing_year", "section",
    "section_title", "page_start", "page_end", "source_file",
]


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
    """
    metadata_filter: dict = {}
    if ticker:
        metadata_filter["ticker"] = ticker.upper().strip()
    if fiscal_year:
        metadata_filter["fiscal_year"] = int(fiscal_year)
    if section:
        metadata_filter["section"] = section.upper().replace("ITEM", "").strip()

    response = index.search(
        namespace=namespace,
        query={
            "inputs": {"text": query},
            "top_k": top_k,
            **({"filter": metadata_filter} if metadata_filter else {}),
        },
        fields=SEARCH_FIELDS,
    )
    return [dict(hit.fields) for hit in response.result.hits]


QUESTIONS_NAMESPACE = "questions"


def index_question(question_id: int, text: str) -> None:
    """Stores a question in its own namespace, so similar wording can be found."""
    index.upsert_records(
        QUESTIONS_NAMESPACE, [{"_id": str(question_id), "chunk_text": text}]
    )


def find_similar_questions(text: str, top_k: int = 3) -> list[tuple[int, float]]:
    """Returns (question id, similarity score) pairs, best first."""
    response = index.search(
        namespace=QUESTIONS_NAMESPACE,
        query={"inputs": {"text": text}, "top_k": top_k},
        fields=["chunk_text"],
    )
    return [(int(hit["_id"]), float(hit["_score"])) for hit in response.result.hits]
