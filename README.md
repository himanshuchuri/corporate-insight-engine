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

### Chat
The chat answers questions from the indexed filings with Claude and links each answer to its PDF page. It needs filings indexed with `chunk_text`, page numbers and fiscal years (`search_filings` in `backend/pineconde_vector_db.py`).

Add these to `.env`:
```env
PINECONE_API_KEY=your-pinecone-key
ANTHROPIC_API_KEY=your-anthropic-key

# Optional: use a different Claude model
# CHAT_MODEL=claude-sonnet-5-6
```

#### Chat endpoint check
```bash
curl -N -X POST "http://127.0.0.1:8000/v1/chat" \
     -H "Content-Type: application/json" \
     -d '{"messages": [{"role": "user", "content": "What were Apple'"'"'s total net sales in fiscal 2024?"}]}'
```
