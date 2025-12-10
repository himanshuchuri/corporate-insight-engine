from fastapi import APIRouter
from ...schemas.download_request import RequestDownloadModel

# Use APIRouter for modularity
router = APIRouter(tags=["Download"])

@router.post("/download/10k")
async def request_10k_download(request: RequestDownloadModel):
    """
    Endpoint to request a 10-K download for a given ticker symbol and year.
    """
    # Placeholder for actual download logic
    return {
        "message": f"Download request received for {request.ticker_symbol} for the year {request.year}."
    }

@router.get("/health")
async def health_check():
    """
    Health check endpoint to verify that the API is running.
    """
    return {"status": "ok", "service": "corporate-insight-engine-backend"}