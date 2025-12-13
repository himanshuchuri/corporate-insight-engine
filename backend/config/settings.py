import json
from pathlib import Path
from pydantic import BaseModel, ValidationError

# Path to the config JSON file
config_path = Path(__file__).parent / "config.json"

class ServerConfig(BaseModel):
    """
        Pydantic model for validating and holding server settings
    """
    HOST: str
    PORT: int
    CORS_ALLOWED_ORIGINS: list[str]
    CORS_ALLOWED_METHODS: list[str]
    CORS_ALLOWED_HEADERS: list[str]
    S3_BUCKET: str
    AWS_REGION: str
    PINECONE_REGION: str
    INDEX_NAME: str
    EMBED_MODEL: str

def load_config():
    """
        Loads configuration from config.json and validates it
    """
    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found at: {config_path}")

    with open(config_path, 'r') as f:
        config_data = json.load(f)

        try:
            # Validate the loaded data against the Pydantic model
            settings = ServerConfig(**config_data)
            return settings
        except ValidationError as e:
            print("Configuration validation failed!")
            print(e.json())
            raise

# Instantiate and export the settings
settings = load_config()
print(f"Configuration loaded successfully. Host={settings.HOST}, Port={settings.PORT}")
