import logging
import os
import boto3
from dotenv import load_dotenv
from sec_api import QueryApi, PdfGeneratorApi
from concurrent.futures import ThreadPoolExecutor, as_completed
from pineconde_vector_db import index_10k_pdf_bytes, is_filing_indexed
from config.settings import load_config
from fiscal import (
        fiscal_year_from_period_end,
    fiscal_year_window,
)

logger = logging.getLogger(__name__)

load_dotenv(override=True)
API_KEY = os.getenv("SEC_API_KEY")
IS_LOCAL = os.getenv("IS_LOCAL", "False").lower() in ("true", "1", "yes")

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

    def generate_filings_url(self, ticker):
        """
        Finds the 10-K for `ticker` whose fiscal year equals self.year.
        Returns {"url", "period_end", "filed_at", "fiscal_year", "filing_year"},
        or None if no filing is found or an error occurs.
        """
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
            "size": "1",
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

        filings = filings_response.get("filings") or []
        if not filings:
            logger.info("No 10-K filings found for %s, fiscal year %s", ticker, self.year)
            return None

        filing = filings[0]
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

    def _local_path(self, ticker, year):
        return os.path.join(base_path, "shared", "10K", f"{ticker}_{year}_10K.pdf")

    def _s3_target(self):
        if config is None:
            raise RuntimeError("Configuration not loaded; cannot determine S3 bucket.")
        bucket = getattr(config, "S3_BUCKET", None)
        if not bucket:
            raise ValueError("S3 bucket name is not configured.")
        return bucket, getattr(config, "AWS_REGION", None)

    def read_stored_pdf(self, ticker, year, isLocal=False):
        """
        Returns the stored 10-K PDF bytes, or None if it has not been saved yet.
        """
        if isLocal:
            path = self._local_path(ticker, year)
            if not os.path.exists(path):
                return None
            with open(path, "rb") as file:
                return file.read()

        bucket, region = self._s3_target()
        s3_client = boto3.client("s3", region_name=region)
        try:
            obj = s3_client.get_object(
                Bucket=bucket, Key=f"Downloads/10K/{ticker}_{year}_10K.pdf"
            )
        except s3_client.exceptions.NoSuchKey:
            return None
        return obj["Body"].read()

    def stored_pdf_exists(self, ticker, year, isLocal=False):
        """Cheap existence check (no download of the PDF body)."""
        if isLocal:
            return os.path.exists(self._local_path(ticker, year))

        bucket, region = self._s3_target()
        s3_client = boto3.client("s3", region_name=region)
        try:
            s3_client.head_object(
                Bucket=bucket, Key=f"Downloads/10K/{ticker}_{year}_10K.pdf"
            )
            return True
        except s3_client.exceptions.ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def save_10k_file(self, url, ticker, year, isLocal=False):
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
            filepath = self._local_path(ticker, year)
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
            s3_key = f"Downloads/10K/{ticker}_{year}_10K.pdf"
            try:
                s3_client = boto3.client("s3", region_name=region)
                s3_client.put_object(Bucket=bucket, Key=s3_key, Body=pdf_10k_filing)
            except Exception as exc:  # pragma: no cover - external dependency
                logger.error("Error uploading 10-K PDF to S3", exc_info=exc)
                raise

        return pdf_10k_filing

    def _process_ticker(self, ticker, year, isLocal, force=False):
        logger.info("Processing 10-K filing for %s, fiscal year %s", ticker, year)

        try:
            stored = (not force) and self.stored_pdf_exists(ticker, year, isLocal)
            indexed = (not force) and is_filing_indexed(ticker, year)

            if stored and indexed:
                return ticker, True, f"10-K for {ticker} in {year} already available"

            if stored:
                # Saved earlier but never indexed: index from storage, no SEC call.
                pdf_bytes = self.read_stored_pdf(ticker, year, isLocal)
                if pdf_bytes:
                    index_10k_pdf_bytes(
                        pdf_bytes,
                        ticker=ticker,
                        fiscal_year=year,
                        source_file=f"{ticker}_{year}_10K.pdf",
                    )
                    return ticker, True, f"Indexed stored 10-K for {ticker}, fiscal {year}"

            filing = self.generate_filings_url(ticker)
            logger.info("Found filing for %s, fiscal %s: %s", ticker, year, filing)
            if not filing:
                msg = f"No 10-K filing found for {ticker} for fiscal year {year}."
                logger.warning(msg)
                return ticker, False, msg

            pdf_bytes = self.save_10k_file(filing["url"], ticker, year, isLocal=isLocal)
            index_10k_pdf_bytes(
                pdf_bytes,
                ticker=ticker,
                fiscal_year=year,
                period_end=filing["period_end"],
                filing_year=filing["filing_year"],
                source_file=f"{ticker}_{year}_10K.pdf",
            )
            return ticker, True, f"Saved 10-K filing for {ticker}, fiscal {year}"
        except Exception as exc:
            logger.error(
                "Error while saving 10-K filing for %s in %s", ticker, year, exc_info=exc
            )
            return ticker, False, f"Error while saving 10-K filing for {ticker} in {year}: {exc}"

    def file_handler_10k(self, isLocal=IS_LOCAL, force=False):
        """
        High-level handler to normalize input, fetch filing URL,
        and save the 10-K file. Returns a human-readable status message.
        """
        successes = []
        failures = []
        parts = []

        try:
            tickers = self.normalize_ticker()
        except Exception as exc:
            logger.error("Invalid ticker input", exc_info=exc)
            return 404,f"Error: invalid ticker - {exc}"

        try:
            year = str(int(self.year))
        except (TypeError, ValueError) as exc:
            logger.error("Invalid year input: %s", self.year, exc_info=exc)
            return 404,f"Error: invalid year '{self.year}' - {exc}"
        
        with ThreadPoolExecutor(max_workers=min(8, len(tickers))) as executor:
            results = {
                executor.submit(self._process_ticker, ticker, year, isLocal, force): ticker for ticker in tickers
            }
            for future in as_completed(results):
                ticker, success, mssg = future.result()
                if success:
                    successes.append(ticker)
                else:
                    failures.append({"ticker": ticker, "message": mssg})
        if successes:
            parts.append(f"10-K filing for {', '.join(successes)} in {year} is ready.")

        if failures:
            failure_lines = "\n".join(f"{t}: {m}" for t, m in failures)
            parts.append(
                "10-K filing for following tickers failed because:\n" + failure_lines
            )

        # Always return 200 here; individual ticker failures are reported in the message.
        message = "\n".join(parts) if parts else f"No 10-K filings processed for {', '.join(tickers)} in {year}."
        return 200, message
