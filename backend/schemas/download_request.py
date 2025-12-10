from pydantic import BaseModel, Field

class RequestDownloadModel(BaseModel):
    """
        Pydantic model for validating download request payloads
    """
    ticker_symbol: str = Field(..., description="The stock ticker symbol (e.g., AAPL).", min_length=1, max_length=10)
    # For year greater than and less than functionality can be added later
    year: int = Field(..., description="The year for which to perform the analysis.")