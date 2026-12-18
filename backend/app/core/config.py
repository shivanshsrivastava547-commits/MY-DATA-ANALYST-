from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # LLM Provider: "anthropic" (direct API) or "bedrock" (AWS)
    LLM_PROVIDER: str = "anthropic"

    # Anthropic / LLM Configuration
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-haiku-4-5-20251001"
    ANTHROPIC_MAX_TOKENS: int = 1024

    # AWS Bedrock Configuration (only needed if LLM_PROVIDER=bedrock)
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "us-east-1"

    # JWT Configuration
    JWT_SECRET: str = "your-secret-key-change-in-production"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRATION_HOURS: int = 24

    # Database Configuration
    DATABASE_URL: str = "sqlite:///./data.db"

    # Environment Configuration
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    FRONTEND_URL: str = "http://localhost:5173"

    # Optional API Keys
    OPENAI_API_KEY: Optional[str] = None

    # File Configuration
    MAX_UPLOAD_SIZE_MB: int = 50
    JOBS_DATA_DIR: str = "./jobs_data"
    REDIS_URL: str = "redis://localhost:6379"
    UPLOAD_DIR: str = "./uploads"

    class Config:
        env_file = ".env"
        case_sensitive = False  

settings = Settings()

