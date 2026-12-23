import os
from fastapi import FastAPI
from cors import add_cors
from config.settings import settings
from api.v1.router import router as v1_router
from fastapi.staticfiles import StaticFiles
from sec_api_download10k import base_path, IS_LOCAL

# Initialize FastAPI application
app = FastAPI(
    title="Corporate Insight Engine Backend",
    description="API for financial data analysis and reporting.",
    version="0.0.1",
)

# CORS Setup: only the frontend addresses in CORS_ALLOWED_ORIGINS (see cors.py)
add_cors(app)

# Serve local 10-K PDFs when running in local mode
if IS_LOCAL:
    local_10k_dir = os.path.join(base_path, "shared", "10K")
    app.mount("/static/10k", StaticFiles(directory=local_10k_dir), name="static_10k")

# Include API router
app.include_router(v1_router, prefix="/v1")
