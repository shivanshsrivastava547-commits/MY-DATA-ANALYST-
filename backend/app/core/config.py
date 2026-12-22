from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # LLM Provider: "anthropic" (direct API), "bedrock" (AWS) or
    # "gemini" (Google AI Studio / Gemini API, alias "google")
    LLM_PROVIDER: str = "anthropic"

    # Anthropic / LLM Configuration
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-haiku-4-5-20251001"
    ANTHROPIC_MAX_TOKENS: int = 1024

    # AWS Bedrock Configuration (only needed if LLM_PROVIDER=bedrock)
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "us-east-1"

    # Google AI Studio / Gemini API (only needed if LLM_PROVIDER=gemini)
    # Free API key: https://aistudio.google.com/apikey
    GEMINI_API_KEY: str = ""
    GOOGLE_API_KEY: str = ""  # accepted alias for GEMINI_API_KEY
    # Free-tier friendly default: 15 RPM / 500 RPD (limits may change)
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"

    # LLM reliability layer (fallback, cache, validation, budgets)
    LLM_FALLBACK_ENABLED: bool = True
    LLM_CACHE_ENABLED: bool = True
    LLM_CACHE_TTL_SECONDS: int = 3600
    LLM_CACHE_MAX_ENTRIES: int = 256
    LLM_RATE_LIMIT_PER_MINUTE: int = 60
    LLM_DAILY_BUDGET_USD: float = 5.0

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

    # LangSmith Observability (tracing)
    LANGSMITH_TRACING: bool = False
    LANGSMITH_API_KEY: str = ""
    LANGSMITH_PROJECT: str = "data-analytics-agent"
    # Must match your LangSmith account region (US default, EU/APAC/AWS data planes)
    LANGSMITH_ENDPOINT: str = "https://api.smith.langchain.com"
    # Legacy LANGCHAIN_* aliases (still accepted by LangSmith)
    LANGCHAIN_TRACING_V2: bool = False
    LANGCHAIN_API_KEY: str = ""
    LANGCHAIN_PROJECT: str = ""

    # File Configuration
    MAX_UPLOAD_SIZE_MB: int = 50
    JOBS_DATA_DIR: str = "./jobs_data"
    # Persisted table storage: duckdb (local catalog.duckdb), postgres (SQL via
    # JOBS_STORAGE_SQL_URL / DATABASE_URL) or json (legacy fallback)
    JOBS_STORAGE_BACKEND: str = "duckdb"
    JOBS_STORAGE_SQL_URL: str = ""
    # Jobs older than this many days are removed by storage cleanup (0 disables)
    JOBS_RETENTION_DAYS: int = 30
    REDIS_URL: str = "redis://localhost:6379"
    UPLOAD_DIR: str = "./uploads"

    # Sandboxed code execution (chat pandas runner)
    SANDBOX_TIMEOUT_SECONDS: int = 10
    SANDBOX_MEMORY_MB: int = 512

    class Config:
        env_file = ".env"
        case_sensitive = False  

settings = Settings()

