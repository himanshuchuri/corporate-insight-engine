import logging
import os
import boto3
from dotenv import load_dotenv
from sec_api import QueryApi, PdfGeneratorApi
from concurrent.futures import ThreadPoolExecutor, as_completed
from pineconde_vector_db import index_10k_pdf_bytes
from config.settings import load_config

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
        Generates the SEC filings URL for a given ticker/year.
        Returns None if no filing is found or an error occurs.
        """
        query = {
            "query": {
                "query_string": {
                    "query": (
                        f"ticker:{ticker} AND "
                        f"filedAt:[{self.year}-01-01 TO {self.year}-12-31] "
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
            logger.info("No 10-K filings found for %s in %s", ticker, self.year)
            return None

        first_filing = filings[0]
        url = first_filing.get("linkToFilingDetails")
        if not url:
            logger.error("Filing record missing 'linkToFilingDetails' key.")
        return url

    def save_10k_file(self, url, ticker, year, isLocal=False):
        """
        Saves the 10-K filing PDF either locally or to S3.
        Raises exceptions on failure; caller is expected to handle them.
        """
        if not url:
            raise ValueError("Filing URL is required to save 10-K file.")

        try:
            pdf_10k_filing = self.pdfGenApi.get_pdf(url)
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error("Error generating PDF for 10-K filing", exc_info=exc)
            raise

        # First, save the file (locally or to S3)

        if isLocal:
            filename = f"{ticker}_{year}_10K.pdf"
            filepath = os.path.join(base_path, "shared", "10K", filename)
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
            if config is None:
                raise RuntimeError(
                    "Configuration not loaded; cannot determine S3 bucket."
                )

            s3_bucket = getattr(config, "S3_BUCKET", None)
            region = getattr(config, "AWS_REGION", None)

            if not s3_bucket:
                raise ValueError("S3 bucket name is not configured.")

            s3_key = f"Downloads/10K/{ticker}_{year}_10K.pdf"

            try:
                s3_client = boto3.client("s3", region_name=region)
                s3_client.put_object(Bucket=s3_bucket, Key=s3_key, Body=pdf_10k_filing)
            except Exception as exc:  # pragma: no cover - external dependency
                logger.error("Error uploading 10-K PDF to S3", exc_info=exc)
                raise

        # Then, index the PDF into Pinecone so it is searchable.
        try:
            index_10k_pdf_bytes(pdf_10k_filing, ticker=ticker, year=year)
        except Exception as exc:  # pragma: no cover - external dependency
            logger.error(
                "Error indexing 10-K PDF for %s in %s into Pinecone",
                ticker,
                year,
                exc_info=exc,
            )
            raise
            
    def _process_ticker(self, ticker, year, isLocal):
        logger.info("Processing 10-K filing for %s in %s", ticker, year)

        url = self.generate_filings_url(ticker)
        logger.info("Generated filing URL for %s in %s: %s", ticker, year, url)

        if not url:
            msg = f"No 10-K filing found for {ticker} in {year}."
            logger.warning(msg)
            return ticker ,False, msg

        try:
            self.save_10k_file(url, ticker, year, isLocal=isLocal)
            return ticker,True, f"Saved 10-K filing for {ticker} in {year}"
        except Exception as exc:
            logger.error(
                "Error while saving 10-K filing for %s in %s", ticker, year, exc_info=exc
            )
            return ticker ,False, f"Error while saving 10-K filing for {ticker} in {year}: {exc}"

    def file_handler_10k(self, isLocal=IS_LOCAL):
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
                executor.submit(self._process_ticker, ticker, year, isLocal): ticker for ticker in tickers
            }
            for future in as_completed(results):
                ticker, success, mssg = future.result()
                if success:
                    successes.append(ticker)
                else:
                    failures.append({"ticker": ticker, "message": mssg})
        if successes:
            parts.append(f"10-K filing for {', '.join(successes)} in {year} saved successfully.")

        if failures:
            failure_lines = "\n".join(f"{t}: {m}" for t, m in failures)
            parts.append(
                "10-K filing for following tickers failed because:\n" + failure_lines
            )

        # Always return 200 here; individual ticker failures are reported in the message.
        message = "\n".join(parts) if parts else f"No 10-K filings processed for {', '.join(tickers)} in {year}."
        return 200, message
