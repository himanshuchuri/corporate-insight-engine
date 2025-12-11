## Corporate Insight Engine – Backend

FastAPI backend for downloading and storing SEC 10‑K filings as PDFs, with optional S3 integration and CORS-enabled APIs for the frontend.

---

## Tech Stack
- Python 3.12
- FastAPI
- Pydantic
- `sec-api` (SEC filings API)
- `boto3` (AWS S3)
- `python-dotenv`

---

## Project Structure

Key files in this `backend/` folder:

- `backend/main.py` – FastAPI application entrypoint, CORS setup, and v1 router registration.
- `backend/api/v1/router.py` – API routes:
  - `GET /v1/health` – simple health check.
  - `POST /v1/download/10k` – trigger 10‑K download.
- `backend/schemas/download_request.py` – Pydantic model for request validation (`RequestDownloadModel`).
- `backend/sec_api_download10k.py` – Integration with SEC API plus logic to save 10‑K PDFs locally or to S3.
- `backend/config/settings.py` – Loads and validates configuration from `config.json`.
- `backend/config/config.json` – JSON configuration (host, CORS, S3 bucket, region).

---

## Prerequisites

- Python **3.12** or higher
- A valid SEC API key from [sec-api.com](https://sec-api.com/)
- (Optional) AWS credentials configured if you want to upload PDFs to S3

---

## Installation

Run the following from the **project root**:

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate          # On macOS/Linux
# .venv\Scripts\activate           # On Windows (PowerShell / cmd)

python3.12 -m pip install -r requirements.txt
```

---

## Configuration

### 1. `config.json`

The file `backend/config/config.json` controls server and CORS settings and S3 integration. Example:

```json
{
  "HOST": "0.0.0.0",
  "PORT": 8000,
  "CORS_ALLOWED_ORIGINS": ["*"],
  "CORS_ALLOWED_METHODS": ["*"],
  "CORS_ALLOWED_HEADERS": ["*"],
  "S3_BUCKET": "your-s3-bucket-name",
  "AWS_REGION": "us-east-1"
}
```

These values are loaded and validated by `backend/config/settings.py` and used by the FastAPI app and S3 upload logic.

### 2. Environment Variables (`.env`)

Create a `.env` file (typically in the **project root** or `backend/`) and define:

```env
SEC_API_KEY=your-sec-api-key

# If true, store PDFs locally under shared/10K instead of S3
IS_LOCAL=true
```

The backend uses `python-dotenv` to load these environment variables.

---

## Running the Backend

From the **project root**, with the virtual environment activated:

```bash
uvicorn backend.main:app --reload
```

By default (per `config.json`) the app listens on `0.0.0.0:8000`.

---

## Run Locally (Store PDFs on Disk)

To run everything purely locally and save 10‑K PDFs on your machine instead of S3:

1. Ensure dependencies are installed and the virtual environment is active (see **Installation**).
2. Set up `.env` (in project root or `backend/`) with at least:
   ```env
   SEC_API_KEY=your-sec-api-key
   IS_LOCAL=true
   ```
3. Start the backend from the **project root**:
   ```bash
   uvicorn backend.main:app --reload
   ```
4. Call the download endpoint, for example:
   ```bash
   curl -X POST "http://127.0.0.1:8000/v1/download/10k" \
        -H "Content-Type: application/json" \
        -d '{"ticker_symbol": "GOOGL", "year": 2023}'
   ```
5. Check the generated PDF under `shared/10K/<TICKER>_<YEAR>_10K.pdf`.

---

## API Endpoints

### API Documentation (Swagger / OpenAPI)

- Once the server is running, open your browser at:
  - `http://127.0.0.1:8000/docs` for the interactive Swagger UI.
  - `http://127.0.0.1:8000/redoc` for ReDoc documentation.
- You can use Swagger UI to inspect schemas, try out the `/v1/health` and `/v1/download/10k` endpoints, and see live request/response examples.

### Health Check

- **Method:** `GET`
- **Path:** `/v1/health`
- **Response:**
  ```json
  {
    "status": "ok",
    "service": "corporate-insight-engine-backend"
  }
  ```

### Download 10‑K Filing

- **Method:** `POST`
- **Path:** `/v1/download/10k`
- **Request body (JSON):**
  ```json
  {
    "ticker_symbol": "GOOGL",
    "year": 2023
  }
  ```
- **Behavior:**
  - Validates the request using `RequestDownloadModel`.
  - Uses `sec_api_download10k.save_10k` to:
    - query SEC filings via `sec-api`,
    - generate a PDF for the first matching 10‑K filing,
    - save the PDF either:
      - locally under `shared/10K/<TICKER>_<YEAR>_10K.pdf` when `IS_LOCAL=true`, or
      - to an S3 bucket (`S3_BUCKET`) when `IS_LOCAL` is false.
  - Returns a JSON message indicating success or an error; non‑200 statuses are propagated as HTTP errors.

**Example cURL (success case):**

```bash
curl -X POST "http://127.0.0.1:8000/v1/download/10k" \
     -H "Content-Type: application/json" \
     -d '{"ticker_symbol": "GOOGL", "year": 2023}'
```

**Example cURL (validation error):**

```bash
curl -X POST "http://127.0.0.1:8000/v1/download/10k" \
     -H "Content-Type: application/json" \
     -d '{"ticker_symbol": "GOOGL"}'
```

---

## Development Notes

- CORS is configured via values in `backend/config/config.json` and applied in `backend/main.py`.
- Errors from SEC API or S3 uploads are logged and surfaced as HTTP error responses from the download endpoint.
- For local development, it is often easiest to set `IS_LOCAL=true` to avoid S3 configuration until needed.
