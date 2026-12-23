"""How a stored filing is named. Used by the downloader, the index and the scripts.

A filing is identified by ticker, fiscal year and a "document tag":
  "10K"            the year's original report         TSLA_2024_10K.pdf
  "10KA1", "10KA2" its amendments (10-K/A), numbered   TSLA_2024_10KA1.pdf
                   in the order they were filed
The tag is also part of the Pinecone record ids (TSLA_2024_10KA1_0, ...).
"""
import re

ORIGINAL = "10K"
FILE_NAME = re.compile(r"^([A-Z0-9.\-]+)_(\d{4})_(10K|10KA\d+)\.pdf$")
_AMENDMENT = re.compile(r"10KA(\d+)")


def amendment_doc(number: int) -> str:
    return f"10KA{int(number)}"


def doc_amendment_number(doc: str) -> int | None:
    """1 for "10KA1"; None for the original."""
    match = _AMENDMENT.fullmatch(doc or "")
    return int(match.group(1)) if match else None


def file_name(ticker: str, year, doc: str = ORIGINAL) -> str:
    return f"{ticker}_{year}_{doc}.pdf"


def parse_file_name(name: str) -> tuple[str, int, str] | None:
    """(ticker, fiscal year, document tag) of a stored PDF's name, or None."""
    match = FILE_NAME.match(name or "")
    return (match.group(1), int(match.group(2)), match.group(3)) if match else None
