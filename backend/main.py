import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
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

# CORS Setup
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=settings.CORS_ALLOWED_METHODS,
    allow_headers=settings.CORS_ALLOWED_HEADERS,
)

# Serve local 10-K PDFs when running in local mode
if IS_LOCAL:
    local_10k_dir = os.path.join(base_path, "shared", "10K")
    app.mount("/static/10k", StaticFiles(directory=local_10k_dir), name="static_10k")

# Include API router
app.include_router(v1_router, prefix="/v1")
