from pydantic import BaseModel, Field

class RequestDownloadModel(BaseModel):
    """
        Pydantic model for validating download request payloads
    """
    ticker_symbol: str = Field(..., description="The stock ticker symbol (e.g., AAPL).", min_length=1, max_length=10)
    # For year greater than and less than functionality can be added later
    year: int = Field(..., description="The fiscal year of the 10-K (the year the fiscal period ended, e.g. 2024 for the year ended 2024-12-31).")
    force: bool = Field(False, description="Re-download and re-index even if the filing is already stored.")
