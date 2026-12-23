## Getting Started

### Prerequisites
| Tool | Version | Verification Command |
| :--- | :--- | :--- |
| **Python** | **3.12** or higher | `python3.12 --version` |
| **Node.js** | **25.x** or higher | `node --version` |
| **npm** | **11.x** or higher | `npm --version` |


### 1. Initial Setup and Configuration
git clone https://github.com/Shardul-Khandekar/corporate-insight-engine.git

### 2. Environment Variables
This project uses environment variables for configuration. You must create a file named **`.env`** in the **root directory**.

### 3. Frontend Setup (React)

The frontend is built using **React** and the **Vite** build tool. Run these commands from the **project root directory**:

#### 3.1. Create the React Project (One-Time Setup)

If the `frontend/` directory does not yet exist, or if you need to recreate it:

```bash
# Run this command from the project root directory
npm create vite@latest frontend -- --template react

# When prompted:
# Use rolldown-vite(Experimental) - No
# Install with npm and start now - Yes
```

#### 3.2. To start development server for frontend
```bash
cd frontend
npm install
npm run dev
```

### 4. Backend Setup (Python)
```bash
cd backend
python3.12 -m venv .venv
source ./.venv/bin/activate
python3.12 -m pip install -r requirements.txt
```

### 2. Environment Variables
Create a `.env` file in the project root directory
```env
SEC_API_KEY=your-sec-api-key

# If true, store PDFs locally under shared/10K instead of S3
IS_LOCAL=true
```

### To run FASTAPI server
Run the below command from backend directory
```bash
uvicorn backend.main:app --reload
```

#### Health Point Endpoint check
curl "http://127.0.0.1:8000/v1/health"

#### Download Document Endpoint check
curl -X POST "http://127.0.0.1:8000/v1/download/10k" \
     -H "Content-Type: application/json" \
     -d '{"ticker_symbol": "GOOGL", "year": 2023}'

#### Incorrect POST request that will throw a validation error
curl -X POST "http://127.0.0.1:8000/v1/download/10k" \
     -H "Content-Type: application/json" \
     -d '{"ticker_symbol": "GOOGL"}'

---

# How the App Works

## Overview

The app downloads a company's annual report (Form 10-K) from the SEC, stores the PDF, cuts it into searchable pieces ("chunks"), and loads them into a Pinecone vector database. A React page lets you request filings and view the ones already stored.

The chat then answers questions from those chunks, with links to the pages it used.

```
 React UI ──POST /v1/download/10k──▶ FastAPI
                                       │
                          ┌────────────┴─────────────┐
                          ▼                          ▼
                 already stored + indexed?     sec-api.io QueryApi
                      yes → stop               (find the right 10-K)
                                                     │
                                          PdfGeneratorApi → PDF bytes
                                                     │
                              save to shared/10K/ (IS_LOCAL) or S3
                                                     │
                      pypdf (text per page) → chunking.build_chunks
                                                     │
                      Pinecone upsert_records (embedded server-side)
```

## Files

| File | Job |
| :--- | :--- |
| `backend/main.py` | FastAPI app, CORS, serves local PDFs at `/static/10k` |
| `backend/api/v1/router.py` | `POST /v1/download/10k`, `GET /v1/view/10k`, `POST /v1/chat`, `GET /v1/health` |
| `backend/sec_api_download10k.py` | Finds the filing, saves the PDF, decides what work is still needed |
| `backend/fiscal.py` | Maps a filing's period-end date to a fiscal year |
| `backend/chunking.py` | Turns page text into chunks (the core of the app) |
| `backend/pineconde_vector_db.py` | Builds records, writes them to Pinecone and searches them |
| `backend/chat.py` | Answers questions from the indexed filings |
| `backend/scripts/reindex.py` | Re-chunks and re-indexes stored PDFs without calling the SEC |
| `backend/tests/` | Tests for chunking and the chat |

## Request flow

1. The UI posts `{ticker_symbol, year, force}`. `year` is the **fiscal** year (the year the fiscal period ended).
2. For each ticker (comma-separated lists work, up to 8 in parallel) the backend checks two things: is the PDF stored, and is the filing indexed?
   - Stored **and** indexed: nothing to do.
   - Stored but not indexed: read the PDF from storage and index it. No SEC call.
   - Otherwise: query the SEC API, generate the PDF, save it, then index it.
   - `force: true` skips both checks and redoes everything.
3. The response is always HTTP 200 once the input is valid. Per-ticker failures are described in the `message` text.

### Fiscal year

A 10-K is filed after the year it covers, and companies end their years on different dates (Apple in September, Tesla in December). So the app searches by `periodOfReport` (the period-end date) in the window **Jan 8 of year N to Jan 7 of year N+1**. The window absorbs 52/53-week calendars, such as a year ending 2025-01-03, which counts as fiscal 2024.

## The chunking process

Goal: pieces small enough to embed well, each one self-explanatory, and each one traceable to a PDF page. All of this lives in `chunking.build_chunks(pages, context)`. Defaults are **2000 characters per chunk (about 500 tokens) with 200 characters of overlap**.

### Step by step

1. **Extract text per page.** `pypdf` gives one string per PDF page. Page numbers stored in Pinecone are 1-based *PDF* pages, not the numbers printed on the page.
2. **Remove running headers and footers.** `strip_repeated_lines` looks at the first and last 3 lines of every page. After replacing digits with `#`, any line that repeats on at least 30% of pages (min. 3) is dropped. So "Apple Inc. | 2024 Form 10-K | 18" and the bare page number both go. Lines that look like an `Item` heading are never dropped.
3. **Skip the table-of-contents page.** A page with 10 or more `Item` headings is the contents page, and it is left out so it cannot be mistaken for real headings.
4. **Find the real Item headings.** `_select_headings` matches lines like `Item 1A. Risk Factors`, then filters out false hits:
   - contents lines that end in a page number,
   - cross-references that start a line (`Item 15 of this report...`), because a real title never starts lowercase,
   - out-of-order strays. Real headings run in increasing Item order, so it keeps the in-order chain that covers the most text (a weighted longest-increasing-subsequence).
5. **Split into sections.** Text before the first heading becomes a `Cover` section. Each Item becomes a section. **A chunk never crosses from one Item into another.**
6. **Protect tables.** `_mark_tables` finds 3 or more consecutive mostly-numeric lines and keeps each row on its own line. If a table is later split across chunks, its title and column headings are repeated at the top of the continuation (`TABLE_RESERVE` = 250 characters kept free for that).
7. **Split the text.** `split_text` works in this order of preference:
   - Hard-wrapped prose lines are re-joined. Table rows, headings and short lines are not.
   - Cuts fall on a line boundary first, then a sentence end, then a space, and only as a last resort mid-word.
   - Each new chunk starts with up to 200 characters of the previous one, beginning at a whole line or sentence.
8. **Add a context line.** Every chunk starts with a label such as `AAPL 10-K, fiscal year 2024, 1A: Risk Factors`. It counts toward the 2000-character limit. The label makes a chunk meaningful on its own, because the embedding model sees it.
9. **Record the page range.** Invisible markers are put at each page start before splitting. After splitting, each chunk's `page_start` and `page_end` are read from the markers it contains.

If no Item headings are found at all, each page is chunked on its own with an empty section.

### What is stored in Pinecone

Namespace `10k-filings`, one record per chunk. The record ID is deterministic: `<TICKER>_<FISCAL_YEAR>_10K_<n>`.

| Field | Example |
| :--- | :--- |
| `chunk_text` (embedded) | `AAPL 10-K, fiscal year 2024, 1A: Risk Factors\n...` |
| `ticker`, `fiscal_year`, `form_type` | `AAPL`, `2024`, `10-K` |
| `section`, `section_title` | `1A`, `Risk Factors` |
| `page_start`, `page_end`, `chunk_index` | `12`, `13`, `41` |
| `period_end`, `filing_year`, `source_file` | `2024-09-28`, `2024`, `AAPL_2024_10K.pdf` |

The index is created with `create_index_for_model`, so Pinecone embeds `chunk_text` itself (model `llama-text-embed-v2`). The app never computes embeddings.

### Re-indexing safely

Because IDs are deterministic, indexing the same filing again overwrites the same records. The write order is **upsert the new records first, then delete IDs that are no longer used** (for example when a new chunker produces fewer chunks). A failure partway through leaves the old vectors in place. The code also refuses to prune if extraction produced nothing.

```bash
cd backend
python -m scripts.reindex --ticker AAPL --year 2024
python -m scripts.reindex --all --dry-run                # show counts and stale IDs, write nothing
python -m scripts.reindex --all --namespace test-v2      # build in a new namespace to compare first
```

### Running the tests

```bash
cd backend
python -m pytest tests -v
```

## The chat

Each question takes two AI requests:

1. The AI turns the question (and the chat so far) into up to 4 searches, each with an optional ticker and fiscal year.
2. The app runs them in Pinecone and sends the AI the numbered passages. The AI marks the passages it used, like `[3]`, and the app turns each mark into a link to the PDF page.

It uses **Gemini 3.5 Flash-Lite** on Google's free tier. Create a key at https://aistudio.google.com/apikey and add it to `.env` as `GEMINI_API_KEY`. No card is needed, and a project without billing can't be charged: past the free limit, requests fail until it resets. On the free tier Google may use questions and answers to improve its products, so don't type anything confidential.

To run the AI on your own computer instead, any server that speaks the OpenAI API works, such as [Ollama](https://ollama.com). Start it with a context of at least 16,000 tokens (`OLLAMA_CONTEXT_LENGTH=16384 ollama serve`), then set:

```env
AI_BASE_URL=http://localhost:11434/v1
CHAT_MODEL=name-of-a-model-you-pulled
```

---

# How the App Works

## Overview

The app downloads a company's annual report (Form 10-K) from the SEC, stores the PDF, cuts it into searchable pieces ("chunks"), and loads them into a Pinecone vector database. A React page lets you request filings and view the ones already stored.

> **Status:** ingestion is built. There is no search or question-answering endpoint yet. The index is ready for retrieval, but nothing queries it.

```
 React UI ──POST /v1/download/10k──▶ FastAPI
                                       │
                          ┌────────────┴─────────────┐
                          ▼                          ▼
                 already stored + indexed?     sec-api.io QueryApi
                      yes → stop               (find the right 10-K)
                                                     │
                                          PdfGeneratorApi → PDF bytes
                                                     │
                              save to shared/10K/ (IS_LOCAL) or S3
                                                     │
                      pypdf (text per page) → chunking.build_chunks
                                                     │
                      Pinecone upsert_records (embedded server-side)
```

## Files

| File | Job |
| :--- | :--- |
| `backend/main.py` | FastAPI app, CORS, serves local PDFs at `/static/10k` |
| `backend/api/v1/router.py` | `POST /v1/download/10k`, `GET /v1/view/10k`, `GET /v1/health` |
| `backend/sec_api_download10k.py` | Finds the filing, saves the PDF, decides what work is still needed |
| `backend/fiscal.py` | Maps a filing's period-end date to a fiscal year |
| `backend/chunking.py` | Turns page text into chunks (the core of the app) |
| `backend/pineconde_vector_db.py` | Builds records and writes them to Pinecone |
| `backend/scripts/reindex.py` | Re-chunks and re-indexes stored PDFs without calling the SEC |
| `backend/tests/test_chunking.py` | Tests for chunking |

## Request flow

1. The UI posts `{ticker_symbol, year, force}`. `year` is the **fiscal** year (the year the fiscal period ended).
2. For each ticker (comma-separated lists work, up to 8 in parallel) the backend checks two things: is the PDF stored, and is the filing indexed?
   - Stored **and** indexed: nothing to do.
   - Stored but not indexed: read the PDF from storage and index it. No SEC call.
   - Otherwise: query the SEC API, generate the PDF, save it, then index it.
   - `force: true` skips both checks and redoes everything.
3. The response is always HTTP 200 once the input is valid. Per-ticker failures are described in the `message` text.

### Fiscal year

A 10-K is filed after the year it covers, and companies end their years on different dates (Apple in September, Tesla in December). So the app searches by `periodOfReport` (the period-end date) in the window **Jan 8 of year N to Jan 7 of year N+1**. The window absorbs 52/53-week calendars, such as a year ending 2025-01-03, which counts as fiscal 2024.

## The chunking process

Goal: pieces small enough to embed well, each one self-explanatory, and each one traceable to a PDF page. All of this lives in `chunking.build_chunks(pages, context)`. Defaults are **2000 characters per chunk (about 500 tokens) with 200 characters of overlap**.

### Step by step

1. **Extract text per page.** `pypdf` gives one string per PDF page. Page numbers stored in Pinecone are 1-based *PDF* pages, not the numbers printed on the page.
2. **Remove running headers and footers.** `strip_repeated_lines` looks at the first and last 3 lines of every page. After replacing digits with `#`, any line that repeats on at least 30% of pages (min. 3) is dropped. So "Apple Inc. | 2024 Form 10-K | 18" and the bare page number both go. Lines that look like an `Item` heading are never dropped.
3. **Skip the table-of-contents page.** A page with 10 or more `Item` headings is the contents page, and it is left out so it cannot be mistaken for real headings.
4. **Find the real Item headings.** `_select_headings` matches lines like `Item 1A. Risk Factors`, then filters out false hits:
   - contents lines that end in a page number,
   - cross-references that start a line (`Item 15 of this report...`), because a real title never starts lowercase,
   - out-of-order strays. Real headings run in increasing Item order, so it keeps the in-order chain that covers the most text (a weighted longest-increasing-subsequence).
5. **Split into sections.** Text before the first heading becomes a `Cover` section. Each Item becomes a section. **A chunk never crosses from one Item into another.**
6. **Protect tables.** `_mark_tables` finds 3 or more consecutive mostly-numeric lines and keeps each row on its own line. If a table is later split across chunks, its title and column headings are repeated at the top of the continuation (`TABLE_RESERVE` = 250 characters kept free for that).
7. **Split the text.** `split_text` works in this order of preference:
   - Hard-wrapped prose lines are re-joined. Table rows, headings and short lines are not.
   - Cuts fall on a line boundary first, then a sentence end, then a space, and only as a last resort mid-word.
   - Each new chunk starts with up to 200 characters of the previous one, beginning at a whole line or sentence.
8. **Add a context line.** Every chunk starts with a label such as `AAPL 10-K, fiscal year 2024, 1A: Risk Factors`. It counts toward the 2000-character limit. The label makes a chunk meaningful on its own, because the embedding model sees it.
9. **Record the page range.** Invisible markers are put at each page start before splitting. After splitting, each chunk's `page_start` and `page_end` are read from the markers it contains.

If no Item headings are found at all, each page is chunked on its own with an empty section.

### What is stored in Pinecone

Namespace `10k-filings`, one record per chunk. The record ID is deterministic: `<TICKER>_<FISCAL_YEAR>_10K_<n>`.

| Field | Example |
| :--- | :--- |
| `chunk_text` (embedded) | `AAPL 10-K, fiscal year 2024, 1A: Risk Factors\n...` |
| `ticker`, `fiscal_year`, `form_type` | `AAPL`, `2024`, `10-K` |
| `section`, `section_title` | `1A`, `Risk Factors` |
| `page_start`, `page_end`, `chunk_index` | `12`, `13`, `41` |
| `period_end`, `filing_year`, `source_file` | `2024-09-28`, `2024`, `AAPL_2024_10K.pdf` |

The index is created with `create_index_for_model`, so Pinecone embeds `chunk_text` itself (model `llama-text-embed-v2`). The app never computes embeddings.

### Re-indexing safely

Because IDs are deterministic, indexing the same filing again overwrites the same records. The write order is **upsert the new records first, then delete IDs that are no longer used** (for example when a new chunker produces fewer chunks). A failure partway through leaves the old vectors in place. The code also refuses to prune if extraction produced nothing.

```bash
cd backend
python -m scripts.reindex --ticker AAPL --year 2024
python -m scripts.reindex --all --dry-run                # show counts and stale IDs, write nothing
python -m scripts.reindex --all --namespace test-v2      # build in a new namespace to compare first
```

### Running the tests

```bash
cd backend
python -m pytest tests -v
```

## Configuration

- `backend/config/config.json`: host, port, CORS, S3 bucket and region, Pinecone region, index name, embedding model.
- `.env` (read from `backend/` or above):

```env
SEC_API_KEY=...
PINECONE_API_KEY=...   # required: the backend fails at import without it
IS_LOCAL=true          # true: PDFs in shared/10K/, false: S3 under Downloads/10K/
```

## Known limits

- No query or retrieval endpoint yet.
- The download endpoint reports HTTP 200 even when a ticker fails, so the UI shows a success toast with the failure text inside. Check the message.
- Text comes from `pypdf`. Complex tables can lose their layout, and scanned PDFs yield no text.
- The "already indexed" check looks only at the first chunk (`_0`) of a filing.
