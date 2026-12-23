"""
Gives every stored 10-K the name of the fiscal year it really covers, and labels
amendments as amendments.

Older downloads were named for the year they were *filed*: Tesla's report for the
year ended 2023-12-31 sits in TSLA_2024_10K.pdf. The year on the cover page decides
the right name (TSLA_2023_10K.pdf). A 10-K/A amendment saved under an original's
name (it is often only Part III) is renamed to TSLA_2024_10KA1.pdf and indexed as an
amendment, so it no longer stands in for the year's report.

    python -m scripts.fix_fiscal_years            # preview: changes nothing
    python -m scripts.fix_fiscal_years --apply    # do it

Run from the backend/ directory. Reads shared/10K when IS_LOCAL is set, otherwise
Downloads/10K/ in the configured S3 bucket.

Order of work for each changed filing: write the new file, index it, check it was
indexed, only then delete the old index records and the old file. A failure leaves
the old copy in place. Saved answers that cite a changed filing are deleted, because
their page links would point at a different report.
"""
import argparse
import logging
import os
import re
import sys
from dataclasses import dataclass
from io import BytesIO

from pypdf import PdfReader

from filing_names import amendment_doc, doc_amendment_number, file_name, parse_file_name
from fiscal import extract_period_end, fiscal_year_from_period_end

BASE_PATH = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOCAL_DIR = os.path.join(BASE_PATH, "shared", "10K")
S3_PREFIX = "Downloads/10K/"
AMENDMENT_RE = re.compile(r"FORM\s+10-K\s*/\s*A\b|AMENDMENT\s+NO\.?\s*\d", re.IGNORECASE)
AMENDMENT_NUMBER_RE = re.compile(r"AMENDMENT\s+NO\.?\s*(\d+)", re.IGNORECASE)

logger = logging.getLogger("fix_fiscal_years")


@dataclass
class Cover:
    period_end: str | None
    amendment: bool
    number: int | None = None  # "Amendment No. N" when the cover says so


@dataclass
class Item:
    ticker: str
    stored_year: int
    doc: str  # document tag in the current file name: "10K" or "10KA1"
    cover: Cover
    action: str  # "ok" | "rename" | "skip"
    target_year: int | None = None
    target_doc: str | None = None
    reason: str = ""

    @property
    def name(self) -> str:
        return file_name(self.ticker, self.stored_year, self.doc)

    @property
    def new_name(self) -> str:
        return file_name(self.ticker, self.target_year, self.target_doc)


def read_cover(pdf: bytes) -> Cover:
    """Period end and amendment status, from the first pages of the PDF."""
    reader = PdfReader(BytesIO(pdf))
    pages = [(reader.pages[i].extract_text() or "") for i in range(min(3, len(reader.pages)))]
    first = " ".join(pages[0].split())[:1500] if pages else ""
    amendment = bool(AMENDMENT_RE.search(first))
    number = AMENDMENT_NUMBER_RE.search(first)
    return Cover(extract_period_end(" ".join(pages)), amendment, int(number.group(1)) if (amendment and number) else None)


def make_plan(found: list[tuple[str, int, str, Cover]]) -> list[Item]:
    """
    found: (ticker, stored year, document tag, cover) for every stored filing.
    Returns the items in the order they must be handled. A filing's new name is
    {ticker}_{year it covers}_{10K, or 10KA<n> for an amendment}.pdf. Items run with
    relabelled amendments first (they free their names), then by ticker and ascending
    year, so a shift down a year (2024 -> 2023, then 2025 -> 2024) never lands on a
    name still in use.
    """
    items = []
    for ticker, year, doc, cover in found:
        was_amendment = doc_amendment_number(doc) is not None
        if cover.amendment != was_amendment and was_amendment:
            items.append(Item(ticker, year, doc, cover, "skip",
                              reason="named as an amendment, but its cover page is not one"))
        elif not cover.period_end:
            items.append(Item(ticker, year, doc, cover, "skip",
                              reason="no 'fiscal year ended' date found on the cover page"))
        else:
            target = fiscal_year_from_period_end(cover.period_end)
            # An amendment named as an original needs a new tag; the rest keep theirs.
            tag = doc if (was_amendment or not cover.amendment) else None
            items.append(Item(ticker, year, doc, cover, "ok" if (target == year and tag == doc) else "rename",
                              target, tag, f"year ended {cover.period_end}"))
    items.sort(key=lambda i: (not (i.action == "rename" and i.target_doc is None), i.ticker, i.stored_year))

    # Walk the items in the order they will run, tracking which names are in use, to
    # choose each amendment's number and to refuse a rename onto a name that is taken.
    in_use = {i.name for i in items}
    for item in items:
        if item.action != "rename":
            continue
        if item.target_doc is None:  # an amendment saved under an original's name
            wanted = item.cover.number or 1
            number = wanted
            while file_name(item.ticker, item.target_year, amendment_doc(number)) in in_use:
                if item.cover.number:
                    break  # the cover fixes the number, so a clash is a real conflict
                number += 1
            item.target_doc = amendment_doc(number)
        if item.new_name in in_use:
            item.action, item.reason = "skip", f"{item.new_name} already exists"
        else:
            in_use.discard(item.name)
            in_use.add(item.new_name)
    return items


class LocalStore:
    def __init__(self, folder=LOCAL_DIR):
        self.folder = folder

    def names(self) -> list[str]:
        return sorted(os.listdir(self.folder)) if os.path.isdir(self.folder) else []

    def read(self, name: str) -> bytes:
        with open(os.path.join(self.folder, name), "rb") as f:
            return f.read()

    def write(self, name: str, data: bytes) -> None:
        with open(os.path.join(self.folder, name), "wb") as f:
            f.write(data)

    def delete(self, name: str) -> None:
        os.remove(os.path.join(self.folder, name))


class S3Store:
    def __init__(self, s3, bucket: str):
        self.s3, self.bucket = s3, bucket

    def names(self) -> list[str]:
        out = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=S3_PREFIX):
            out += [o["Key"][len(S3_PREFIX):] for o in page.get("Contents", [])]
        return sorted(n for n in out if n)

    def read(self, name: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=S3_PREFIX + name)["Body"].read()

    def write(self, name: str, data: bytes) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=S3_PREFIX + name, Body=data, ContentType="application/pdf")

    def delete(self, name: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=S3_PREFIX + name)


def scan(store) -> tuple[list[Item], dict[str, bytes]]:
    found, pdfs = [], {}
    for name in store.names():
        parsed = parse_file_name(name)
        if not parsed:
            continue
        pdf = store.read(name)
        found.append((*parsed, read_cover(pdf)))
        pdfs[name] = pdf
    return make_plan(found), pdfs


def apply(items: list[Item], store, pdfs: dict[str, bytes], db, answers, namespace: str, say=print) -> int:
    """Carries out the plan. Returns the number of items that failed."""
    failed = 0
    for item in items:
        if item.action != "rename":
            continue
        try:
            store.write(item.new_name, pdfs[item.name])
            summary = db.index_10k_pdf_bytes(
                pdfs[item.name], item.ticker, item.target_year,
                period_end=item.cover.period_end, source_file=item.new_name,
                namespace=namespace, doc=item.target_doc,
            )
            if not summary or not summary.get("chunks"):
                store.delete(item.new_name)
                raise RuntimeError("nothing could be read from the PDF, so the old copy was kept")
            if not db.list_filing_ids(item.ticker, item.target_year, namespace, item.target_doc):
                raise RuntimeError("the new records did not show up in the index, so the old copy was kept")
            gone = db.delete_filing_records(item.ticker, item.stored_year, namespace, item.doc)
            store.delete(item.name)
            say(f"  {item.name} -> {item.new_name}: {summary['chunks']} new records, {gone} old removed")
            for q in answers.forget_citing({item.name}):
                say(f"    deleted saved answer #{q['id']}: {q['question']!r}")
        except Exception as exc:
            failed += 1
            say(f"  {item.name}: FAILED - {exc}")
    return failed


def describe(items: list[Item], answers, say=print) -> None:
    for item in items:
        if item.action == "ok":
            say(f"  {item.name}: ok (year ended {item.cover.period_end})")
        elif item.action == "rename":
            kind = " (an amendment, 10-K/A)" if doc_amendment_number(item.target_doc) else ""
            say(f"  {item.name} -> {item.new_name}{kind}  ({item.reason})")
        else:
            say(f"  {item.name}: left alone ({item.reason})")
    touched = {i.name for i in items if i.action == "rename"}
    if touched:
        for q in answers.forget_citing(touched, dry_run=True):
            say(f"  would delete saved answer #{q['id']}: {q['question']!r}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="make the changes (the default only shows them)")
    ap.add_argument("--namespace", help="index namespace (default: the live one)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    import answer_store
    import pineconde_vector_db as db
    from config.settings import load_config

    is_local = os.getenv("IS_LOCAL", "False").lower() in ("true", "1", "yes")
    if is_local:
        store = LocalStore()
    else:
        import boto3

        cfg = load_config()
        store = S3Store(boto3.client("s3", region_name=cfg.AWS_REGION), cfg.S3_BUCKET)
    namespace = args.namespace or db.NAMESPACE

    items, pdfs = scan(store)
    if not items:
        print("No filings found.")
        return 1
    print(("Applying" if args.apply else "Preview (nothing is changed; add --apply to do it)") + ":")
    describe(items, answer_store)
    if not args.apply:
        return 0
    print("Working:")
    return 1 if apply(items, store, pdfs, db, answer_store, namespace) else 0


if __name__ == "__main__":
    sys.exit(main())
