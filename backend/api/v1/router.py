from fastapi import APIRouter, HTTPException
from schemas.download_request import RequestDownloadModel
from sec_api_download10k import save_10k

# Use APIRouter for modularity
router = APIRouter(tags=["Download"])

@router.post("/download/10k")
async def request_10k_download(request: RequestDownloadModel):
    """
    Endpoint to request a 10-K download for a given ticker symbol and year.
    Calls the SEC API integration and saves the 10-K file.
    """
    downloader = save_10k(ticker=request.ticker_symbol, year=request.year)
    status_code, message = downloader.file_handler_10k()

    if status_code != 200:
        raise HTTPException(status_code=status_code, detail=message)

    return {"status": "success", "message": message}

@router.get("/health")
async def health_check():
    """
    Health check endpoint to verify that the API is running.
    """
    return {"status": "ok", "service": "corporate-insight-engine-backend"}
