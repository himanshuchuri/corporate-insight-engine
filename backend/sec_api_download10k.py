import logging
import os
import boto3
from dotenv import load_dotenv
from sec_api import QueryApi, PdfGeneratorApi
from concurrent.futures import ThreadPoolExecutor, as_completed
from pineconde_vector_db import index_10k_pdf_bytes, is_filing_indexed
from config.settings import load_config
from filing_names import ORIGINAL, amendment_doc, file_name
from fiscal import (
        fiscal_year_from_period_end,
    fiscal_year_window,
)

logger = logging.getLogger(__name__)

load_dotenv(override=True)
API_KEY = os.getenv("SEC_API_KEY")
IS_LOCAL = os.getenv("IS_LOCAL", "False").lower() in ("true", "1", "yes")


def _index_amendments() -> bool:
    """Amendments (10-K/A) are saved and indexed too, unless INDEX_AMENDMENTS is off."""
    return os.getenv("INDEX_AMENDMENTS", "true").strip().lower() not in ("false", "0", "no", "off")

base_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


try:
    config = load_config()
except Exception as exc:  # pragma: no cover - defensive logging
    logger.error("Failed to load configuration", exc_info=exc)
    config = None


class save_10k:
    def __init__(self, ticker, year):
        if not API_KEY:
            raise RuntimeError(
                "SEC_API_KEY environment variable is not set; "
                "cannot initialize SEC API client."
            )

        self.ticker = ticker
        self.year = year
        self.queryApi = QueryApi(api_key=API_KEY)
        self.pdfGenApi = PdfGeneratorApi(api_key=API_KEY)

    def normalize_ticker(self):
        """
        Normalizes the ticker input to a single upper‑cased ticker string.
        Raises ValueError if the ticker is missing or empty.
        """
        if self.ticker is None:
            raise ValueError("Ticker symbol is required.")

        items = []
        if isinstance(self.ticker, (list, tuple, set)):
            items = list(self.ticker)
        elif isinstance(self.ticker, str):
            if "," in self.ticker:
                items = [t.strip() for t in self.ticker.split(",") if t.strip()]
            else:
                items = [self.ticker]
        else:
            items = [str(self.ticker)]

        normalized = [
            str(t).upper().strip()
            for t in items
            if t is not None and str(t).strip()
        ]

        if not normalized:
            raise ValueError("Ticker symbol is empty after normalization.")

        return normalized

    def _query_filings(self, ticker):
        """
        The 10-K and 10-K/A filings for `ticker` whose period end falls in fiscal
        year self.year, newest first, or None if the SEC API fails. Cached for this
        object, so the original and its amendments cost one query.
        """
        cache = self.__dict__.setdefault("_filings_cache", {})
        if ticker in cache:
            return cache[ticker]
        start, end = fiscal_year_window(int(self.year))
        query = {
            "query": {
                "query_string": {
                    "query": (
                        f"ticker:{ticker} AND "
                        f"periodOfReport:[{start} TO {end}] "
                        'AND formType:"10-K"'
                    )
                }
            },
            "from": "0",
            # The search matches amendments ("10-K/A") as well, which are filed after
            # the report they amend, so ask for several and sort them out below.
            "size": "20",
            "sort": [{"filedAt": {"order": "desc"}}],
        }

        try:
            filings_response = self.queryApi.get_filings(query)
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error("Error fetching filings from SEC API", exc_info=exc)
            return None

        if not isinstance(filings_response, dict):
            logger.error(
                "Unexpected filings response type: %s", type(filings_response)
            )
            return None

        cache[ticker] = filings_response.get("filings") or []
        return cache[ticker]

    def _describe(self, filing):
        """The fields the downloader needs from one SEC filing record, or None."""
        url = filing.get("linkToFilingDetails")
        if not url:
            logger.error("Filing record missing 'linkToFilingDetails' key.")
            return None
        period_end = (filing.get("periodOfReport") or "")[:10] or None
        filed_at = (filing.get("filedAt") or "")[:10] or None
        return {
            "url": url,
            "period_end": period_end,
            "filed_at": filed_at,
            "fiscal_year": fiscal_year_from_period_end(period_end) if period_end else int(self.year),
            "filing_year": int(filed_at[:4]) if filed_at else None,
        }

    @staticmethod
    def _form(filing):
        return str(filing.get("formType", "")).strip().upper()

    def generate_filings_url(self, ticker):
        """
        Finds the original 10-K for `ticker` whose fiscal year equals self.year.
        Returns {"url", "period_end", "filed_at", "fiscal_year", "filing_year"},
        or None if there is none (an amendment alone does not count) or on error.
        """
        filings = self._query_filings(ticker)
        if filings is None:
            return None
        if not filings:
            logger.info("No 10-K filings found for %s, fiscal year %s", ticker, self.year)
            return None

        # An amendment (10-K/A) is often just Part III (directors, pay) or a fix to
        # one item, so it is never taken as the year's report. It is saved on its
        # own, as an amendment (see generate_amendment_urls).
        originals = [f for f in filings if self._form(f) == "10-K"]
        if not originals:
            logger.warning(
                "Only amendments (%s) found for %s, fiscal year %s; no original 10-K.",
                ", ".join(sorted({str(f.get("formType")) for f in filings})), ticker, self.year,
            )
            return None
        return self._describe(originals[0])

    def generate_amendment_urls(self, ticker):
        """
        The amendments (10-K/A) to the year's report, oldest first, each as
        {"number", "url", "period_end", "filed_at", "fiscal_year", "filing_year"}.
        "number" counts them in the order filed (1, 2, ...), which names the file
        (TSLA_2024_10KA1.pdf). [] when there are none or on error.
        """
        amendments = [f for f in (self._query_filings(ticker) or []) if self._form(f) == "10-K/A"]
        amendments.sort(key=lambda f: f.get("filedAt") or "")
        found = []
        for number, filing in enumerate(amendments, start=1):
            described = self._describe(filing)
            if described:
                found.append({"number": number, **described})
        return found

    def _local_path(self, ticker, year, doc=ORIGINAL):
        return os.path.join(base_path, "shared", "10K", file_name(ticker, year, doc))

    def _s3_target(self):
        if config is None:
            raise RuntimeError("Configuration not loaded; cannot determine S3 bucket.")
        bucket = getattr(config, "S3_BUCKET", None)
        if not bucket:
            raise ValueError("S3 bucket name is not configured.")
        return bucket, getattr(config, "AWS_REGION", None)

    def read_stored_pdf(self, ticker, year, isLocal=False, doc=ORIGINAL):
        """
        Returns the stored 10-K PDF bytes, or None if it has not been saved yet.
        """
        if isLocal:
            path = self._local_path(ticker, year, doc)
            if not os.path.exists(path):
                return None
            with open(path, "rb") as file:
                return file.read()

        bucket, region = self._s3_target()
        s3_client = boto3.client("s3", region_name=region)
        try:
            obj = s3_client.get_object(
                Bucket=bucket, Key=f"Downloads/10K/{file_name(ticker, year, doc)}"
            )
        except s3_client.exceptions.NoSuchKey:
            return None
        return obj["Body"].read()

    def stored_pdf_exists(self, ticker, year, isLocal=False, doc=ORIGINAL):
        """Cheap existence check (no download of the PDF body)."""
        if isLocal:
            return os.path.exists(self._local_path(ticker, year, doc))

        bucket, region = self._s3_target()
        s3_client = boto3.client("s3", region_name=region)
        try:
            s3_client.head_object(
                Bucket=bucket, Key=f"Downloads/10K/{file_name(ticker, year, doc)}"
            )
            return True
        except s3_client.exceptions.ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def save_10k_file(self, url, ticker, year, isLocal=False, doc=ORIGINAL):
        """
        Generates the 10-K PDF from the SEC API and saves it locally or to S3.
        Returns the PDF bytes. Raises on failure; caller handles it.
        """
        if not url:
            raise ValueError("Filing URL is required to save 10-K file.")

        try:
            pdf_10k_filing = self.pdfGenApi.get_pdf(url)
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error("Error generating PDF for 10-K filing", exc_info=exc)
            raise

        if isLocal:
            filepath = self._local_path(ticker, year, doc)
            try:
                os.makedirs(os.path.dirname(filepath), exist_ok=True)
                with open(filepath, "wb") as file:
                    file.write(pdf_10k_filing)
            except OSError as exc:
                logger.error(
                    "Error writing 10-K PDF to local file '%s'", filepath, exc_info=exc
                )
                raise
        else:
            bucket, region = self._s3_target()
            s3_key = f"Downloads/10K/{file_name(ticker, year, doc)}"
            try:
                s3_client = boto3.client("s3", region_name=region)
                s3_client.put_object(Bucket=bucket, Key=s3_key, Body=pdf_10k_filing)
            except Exception as exc:  # pragma: no cover - external dependency
                logger.error("Error uploading 10-K PDF to S3", exc_info=exc)
                raise

        return pdf_10k_filing

    def _process_original(self, ticker, year, isLocal, force):
        """
        Saves and indexes the year's original 10-K. Returns (found, message): `found`
        is False when the SEC has no original for that year (its amendments may still
        exist). Raises on a real failure.
        """
        stored = (not force) and self.stored_pdf_exists(ticker, year, isLocal)
        indexed = (not force) and is_filing_indexed(ticker, year)

        if stored and indexed:
            return True, f"10-K for {ticker} in {year} already available"

        if stored:
            # Saved earlier but never indexed: index from storage, no SEC call.
            pdf_bytes = self.read_stored_pdf(ticker, year, isLocal)
            if pdf_bytes:
                index_10k_pdf_bytes(
                    pdf_bytes,
                    ticker=ticker,
                    fiscal_year=year,
                    source_file=file_name(ticker, year),
                )
                return True, f"Indexed stored 10-K for {ticker}, fiscal {year}"

        filing = self.generate_filings_url(ticker)
        logger.info("Found filing for %s, fiscal %s: %s", ticker, year, filing)
        if not filing:
            return False, f"No 10-K filing found for {ticker} for fiscal year {year}."

        pdf_bytes = self.save_10k_file(filing["url"], ticker, year, isLocal=isLocal)
        index_10k_pdf_bytes(
            pdf_bytes,
            ticker=ticker,
            fiscal_year=year,
            period_end=filing["period_end"],
            filing_year=filing["filing_year"],
            source_file=file_name(ticker, year),
        )
        return True, f"Saved 10-K filing for {ticker}, fiscal {year}"

    def _process_amendments(self, ticker, year, isLocal, force):
        """
        Saves and indexes each amendment (10-K/A) to the year's report, as its own
        file and its own records (TSLA_2024_10KA1). One amendment failing does not
        stop the others. Returns the names that are now available, and the errors.
        """
        ready, errors = [], []
        for amendment in self.generate_amendment_urls(ticker):
            doc = amendment_doc(amendment["number"])
            name = file_name(ticker, year, doc)
            try:
                stored = (not force) and self.stored_pdf_exists(ticker, year, isLocal, doc=doc)
                indexed = (not force) and is_filing_indexed(ticker, year, doc=doc)
                if stored and indexed:
                    ready.append(name)
                    continue
                if stored and self.read_stored_pdf(ticker, year, isLocal, doc=doc):
                    pdf_bytes = self.read_stored_pdf(ticker, year, isLocal, doc=doc)
                else:
                    pdf_bytes = self.save_10k_file(amendment["url"], ticker, year, isLocal=isLocal, doc=doc)
                index_10k_pdf_bytes(
                    pdf_bytes,
                    ticker=ticker,
                    fiscal_year=year,
                    period_end=amendment["period_end"],
                    filing_year=amendment["filing_year"],
                    source_file=name,
                    doc=doc,
                )
                ready.append(name)
            except Exception as exc:
                logger.error("Error while saving amendment %s", name, exc_info=exc)
                errors.append(f"{name}: {exc}")
        return ready, errors

    def _process_ticker(self, ticker, year, isLocal, force=False):
        logger.info("Processing 10-K filing for %s, fiscal year %s", ticker, year)

        try:
            found, message = self._process_original(ticker, year, isLocal, force)
            ready, errors = ([], [])
            if _index_amendments():
                ready, errors = self._process_amendments(ticker, year, isLocal, force)

            if not found:
                if ready:
                    # The SEC has only amendments for that year: say so plainly.
                    return ticker, True, (
                        f"No original 10-K for {ticker}, fiscal {year}; only an amendment "
                        f"(10-K/A), which may be incomplete: {', '.join(ready)}"
                    )
                logger.warning(message)
                return ticker, False, message

            if ready:
                message += f"; amendment (10-K/A) saved: {', '.join(ready)}"
            if errors:
                message += f"; amendment (10-K/A) could not be saved: {'; '.join(errors)}"
            return ticker, True, message
        except Exception as exc:
            logger.error(
                "Error while saving 10-K filing for %s in %s", ticker, year, exc_info=exc
            )
            return ticker, False, f"Error while saving 10-K filing for {ticker} in {year}: {exc}"

    def process_filings(self, isLocal=IS_LOCAL, force=False) -> dict:
        """
        Downloads and indexes the filing for every ticker. Returns
        {"status": "succeeded" | "partial" | "failed", "message", "successes",
        "failures": [{"ticker", "message"}]}, so a caller can tell a total
        success from a partial one.
        """
        def failed(message):
            return {"status": "failed", "message": message, "successes": [],
                    "failures": [{"ticker": "", "message": message}], "invalid": True}

        try:
            tickers = self.normalize_ticker()
        except Exception as exc:
            logger.error("Invalid ticker input", exc_info=exc)
            return failed(f"Error: invalid ticker - {exc}")

        try:
            year = str(int(self.year))
        except (TypeError, ValueError) as exc:
            logger.error("Invalid year input: %s", self.year, exc_info=exc)
            return failed(f"Error: invalid year '{self.year}' - {exc}")

        successes = []
        failures = []
        notes = []
        with ThreadPoolExecutor(max_workers=min(8, len(tickers))) as executor:
            results = {
                executor.submit(self._process_ticker, ticker, year, isLocal, force): ticker for ticker in tickers
            }
            for future in as_completed(results):
                ticker, success, mssg = future.result()
                if success:
                    successes.append(ticker)
                    if "amendment" in mssg.lower():
                        notes.append(f"{ticker}: {mssg}")
                else:
                    failures.append({"ticker": ticker, "message": mssg})

        parts = []
        if successes:
            parts.append(f"10-K filing for {', '.join(successes)} in {year} is ready.")
        if notes:
            parts.append("\n".join(notes))
        if failures:
            failure_lines = "\n".join(f"{f['ticker']}: {f['message']}" for f in failures)
            parts.append(
                "10-K filing for following tickers failed because:\n" + failure_lines
            )
        message = "\n".join(parts) if parts else f"No 10-K filings processed for {', '.join(tickers)} in {year}."
        status = "failed" if not successes else ("partial" if failures else "succeeded")
        return {"status": status, "message": message, "successes": successes,
                "failures": failures, "invalid": False}

    def file_handler_10k(self, isLocal=IS_LOCAL, force=False):
        """
        Same as process_filings, as (HTTP status, message). The status is 200
        even when a ticker fails; the failure is described in the message.
        """
        result = self.process_filings(isLocal=isLocal, force=force)
        return (404 if result["invalid"] else 200), result["message"]
