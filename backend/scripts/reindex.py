"""
Re-index existing 10-K PDFs into Pinecone without calling the SEC API.

    python -m scripts.reindex --ticker AAPL --year 2024
    python -m scripts.reindex --ticker TSLA --year 2024 --doc 10KA1   # an amendment (10-K/A)
    python -m scripts.reindex --all [--dry-run] [--namespace NAME]

Run from the backend/ directory. Reads shared/10K when IS_LOCAL is set,
otherwise Downloads/10K/ in the configured S3 bucket.
"""
import argparse
import logging
import os
import sys

import boto3

from config.settings import load_config
from filing_names import ORIGINAL, file_name, parse_file_name

BASE_PATH = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOCAL_DIR = os.path.join(BASE_PATH, "shared", "10K")
S3_PREFIX = "Downloads/10K/"

logger = logging.getLogger("reindex")


def list_filings(is_local: bool, s3, bucket: str) -> list[tuple[str, str, str]]:
    names: list[str] = []
    if is_local:
        names = os.listdir(LOCAL_DIR) if os.path.isdir(LOCAL_DIR) else []
    else:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=S3_PREFIX):
            names += [o["Key"][len(S3_PREFIX):] for o in page.get("Contents", [])]
    # (ticker, year, document tag): "10K" for the report, "10KA1" for amendment 1.
    return [(t, str(y), doc) for n in sorted(names) if (parsed := parse_file_name(n)) for t, y, doc in [parsed]]


def read_pdf(is_local: bool, s3, bucket: str, ticker: str, year: str, doc: str = ORIGINAL) -> bytes | None:
    name = file_name(ticker, year, doc)
    if is_local:
        path = os.path.join(LOCAL_DIR, name)
        if not os.path.exists(path):
            return None
        with open(path, "rb") as f:
            return f.read()
    try:
        return s3.get_object(Bucket=bucket, Key=S3_PREFIX + name)["Body"].read()
    except s3.exceptions.NoSuchKey:
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker")
    ap.add_argument("--year")
    ap.add_argument("--doc", default=ORIGINAL, help='"10K" (default) or an amendment such as "10KA1"')
    ap.add_argument("--all", action="store_true", help="re-index every stored filing")
    ap.add_argument("--dry-run", action="store_true", help="print chunk counts and stale IDs; write and delete nothing")
    ap.add_argument("--namespace", help="target namespace (default: the live one); use a new one to compare before switching")
    args = ap.parse_args(argv)

    if args.all == bool(args.ticker or args.year):
        ap.error("use either --all, or --ticker together with --year")
    if not args.all and not (args.ticker and args.year):
        ap.error("--ticker and --year are required together")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # Imported late: this module connects to Pinecone at import time.
    from pineconde_vector_db import NAMESPACE, index_10k_pdf_bytes

    namespace = args.namespace or NAMESPACE
    is_local = os.getenv("IS_LOCAL", "False").lower() in ("true", "1", "yes")
    cfg = load_config()
    s3 = None if is_local else boto3.client("s3", region_name=cfg.AWS_REGION)

    if args.all:
        filings = list_filings(is_local, s3, cfg.S3_BUCKET)
    else:
        filings = [(args.ticker.upper().strip(), str(int(args.year)), args.doc)]
    if not filings:
        print("No filings found.")
        return 1

    failed = 0
    tag = "[dry-run] " if args.dry_run else ""
    for ticker, year, doc in filings:
        label = f"{ticker} {year}" + ("" if doc == ORIGINAL else f" {doc}")
        try:
            pdf = read_pdf(is_local, s3, cfg.S3_BUCKET, ticker, year, doc)
            if pdf is None:
                raise FileNotFoundError(f"{file_name(ticker, year, doc)} not found")
            res = index_10k_pdf_bytes(
                pdf, ticker, year,
                source_file=file_name(ticker, year, doc),
                namespace=namespace, dry_run=args.dry_run, doc=doc,
            )
            if res is None:
                print(f"{tag}{label}: no text extracted, left untouched")
                failed += 1
                continue
            verb = "would delete" if args.dry_run else "deleted"
            print(f"{tag}{label}: {res['chunks']} chunks, {res['existing']} existing, {verb} {len(res['stale'])} stale")
            if args.dry_run and res["stale"]:
                print("    " + ", ".join(res["stale"]))
        except Exception as exc:
            failed += 1
            print(f"{tag}{label}: FAILED - {exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
