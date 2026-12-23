"""Helpers for fiscal-year handling of 10-K filings."""
import re
from datetime import date, datetime

_COVER_PERIOD = re.compile(
    r"(?:fiscal\s+)?year\s+ended:?\s+([A-Za-z]+\s+\d{1,2}\s*,\s*\d{4})", re.IGNORECASE
)


def fiscal_year_from_period_end(period_end: str) -> int:
    """
    Fiscal year of a filing from its period-end date (ISO "YYYY-MM-DD").

    Normally the calendar year of the period end. 52/53-week companies whose
    year ends in the first days of January (e.g. 2025-01-03) belong to the
    previous year, so those days map to year - 1.
    """
    d = date.fromisoformat(period_end[:10])
    return d.year - 1 if d.month == 1 and d.day <= 7 else d.year


def fiscal_year_window(fiscal_year: int) -> tuple[str, str]:
    """Inclusive period-end date range (ISO) that maps to `fiscal_year`."""
    return f"{fiscal_year}-01-08", f"{fiscal_year + 1}-01-07"


def extract_period_end(text: str) -> str | None:
    """Reads the period end ("For the fiscal year ended ...") from cover-page text."""
    match = _COVER_PERIOD.search(" ".join((text or "")[:20000].split()))
    if not match:
        return None
    raw = re.sub(r"\s*,\s*", ", ", match.group(1))
    try:
        return datetime.strptime(raw, "%B %d, %Y").date().isoformat()
    except ValueError:
        return None
