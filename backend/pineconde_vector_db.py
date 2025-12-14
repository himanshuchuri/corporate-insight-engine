from pinecone import Pinecone, ServerlessSpec
import logging
import os
from io import BytesIO
from dotenv import load_dotenv
from pypdf import PdfReader
from config.settings import load_config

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

index = pc.Index(INDEX_NAME)


def _extract_text_from_pdf_bytes(pdf_bytes: bytes) -> str:
    """
    Extracts text from a PDF represented as bytes.
    """
    if not pdf_bytes:
        return ""

    reader = PdfReader(BytesIO(pdf_bytes))
    parts: list[str] = []

    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text:
            parts.append(text)

    return "\n".join(parts)


def _chunk_text(text: str, max_chars: int = 4000) -> list[str]:
    """
    Simple text chunker that splits long documents into smaller pieces.
    Uses character counts to keep chunks a manageable size.
    """
    text = (text or "").strip()
    if not text:
        return []

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for paragraph in text.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        if current_len + len(paragraph) + 1 > max_chars and current:
            chunks.append(" ".join(current))
            current = [paragraph]
            current_len = len(paragraph)
        else:
            current.append(paragraph)
            current_len += len(paragraph) + 1

    if current:
        chunks.append(" ".join(current))

    return chunks


def index_10k_pdf_bytes(pdf_bytes: bytes, ticker: str, year: str) -> None:
    """
    Extracts text from a 10-K PDF and upserts it into Pinecone,
    chunked with metadata for ticker and year.
    """
    ticker = (ticker or "").upper().strip()
    year = str(year).strip()

    if not ticker or not year:
        raise ValueError("Both ticker and year are required for indexing.")

    text = _extract_text_from_pdf_bytes(pdf_bytes)
    chunks = _chunk_text(text)

    if not chunks:
        logger.warning(
            "No text extracted from 10-K PDF for %s in %s; skipping indexing.",
            ticker,
            year,
        )
        return

    logger.info(
        "Indexing 10-K PDF for %s in %s into Pinecone (%d chunks).",
        ticker,
        year,
        len(chunks),
    )

    # Use Pinecone's managed embedding API to embed and upsert in batches.
    batch_size = 32
    for batch_start in range(0, len(chunks), batch_size):
        batch = chunks[batch_start : batch_start + batch_size]
        try:
            embed_response = pc.inference.embed(
                model=EMBED_MODEL,
                inputs=batch,
                parameters={"input_type": "passage"},
            )
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error(
                "Error embedding 10-K chunks for %s in %s", ticker, year, exc_info=exc
            )
            raise

        # Handle both dict-style and attribute-style responses defensively.
        data = getattr(embed_response, "data", None) or embed_response.get("data", [])

        vectors = []
        for idx, record in enumerate(data):
            values = getattr(record, "values", None) or record.get("values")
            if values is None:
                continue

            chunk_index = batch_start + idx
            vectors.append(
                {
                    "id": f"{ticker}_{year}_10K_{chunk_index}",
                    "values": values,
                    "metadata": {
                        "ticker": ticker,
                        "year": year,
                        "chunk_index": chunk_index,
                    },
                }
            )

        if not vectors:
            logger.warning(
                "No vectors produced for 10-K batch %d for %s in %s; skipping upsert.",
                batch_start,
                ticker,
                year,
            )
            continue

        try:
            index.upsert(vectors=vectors)
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error(
                "Error upserting 10-K vectors into Pinecone for %s in %s",
                ticker,
                year,
                exc_info=exc,
            )
            raise
