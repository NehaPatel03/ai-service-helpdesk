"""
Configuration settings for the DigiPlus AI Service.

Loads configuration from environment variables or .env/.env.local files
using pydantic-settings. Environment variables take precedence over files.
"""

from typing import List, Literal, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

RetrievalMode = Literal["vector", "fulltext", "hybrid"]


class Settings(BaseSettings):
    """Application settings with environment variable overrides."""
    model_config = SettingsConfigDict(
        env_file=(".env.local", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database Configuration
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/support_desk"

    # Gemini & Embedding Model Configuration
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    # Comma-separated models tried in order if GEMINI_MODEL fails.
    GEMINI_FALLBACK_MODELS: str = "gemini-3.1-flash-lite,gemini-3.8-flash"
    EMBED_MODEL: str = "gemini-embedding-001"
    # Must match the vector(N) columns in db/migrations (768). Single source of truth.
    EMBED_DIM: int = 768

    # AI Service Configuration
    AI_SERVICE_URL: str = "http://localhost:8000"
    APP_VERSION: str = "1.0.0"

    # Retrieval feature flags.
    # USE_HYBRID=true  -> vector + full-text fused with RRF
    # USE_HYBRID=false -> embeddings (pgvector) only
    # RETRIEVAL_MODE, when set, overrides USE_HYBRID (vector | fulltext | hybrid).
    USE_HYBRID: bool = True
    USE_RERANK: bool = True
    RETRIEVAL_MODE: Optional[RetrievalMode] = None
    # Restrict KB retrieval to articles with this kb_articles.source (e.g. "seed").
    KB_SOURCE_FILTER: Optional[str] = None

    # Timeouts (seconds)
    LLM_TIMEOUT_SECONDS: float = 30.0
    TOOL_TIMEOUT_SECONDS: float = 15.0
    ANALYZE_TIMEOUT_SECONDS: float = 50.0  # whole agent run; the web app waits 60s
    # Retries for transient Gemini errors (429/5xx), with exponential backoff
    LLM_MAX_ATTEMPTS: int = 3

    # Production settings
    # Comma-separated allowed browser origins (the Next.js app calls this service server-side,
    # so browsers only need access if you expose the API directly).
    CORS_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"
    # Requests per minute per client for expensive endpoints (0 disables).
    RATE_LIMIT_ANALYZE_PER_MIN: int = 10
    RATE_LIMIT_SEARCH_PER_MIN: int = 60
    RATE_LIMIT_FEEDBACK_PER_MIN: int = 30
    # Honour X-Forwarded-For for the client key (set true behind a hosting proxy).
    TRUST_FORWARDED_FOR: bool = False
    # When set, POST /index requires the header X-Admin-Token with this value.
    ADMIN_TOKEN: str = ""
    LOG_FORMAT: Literal["text", "json"] = "text"
    LOG_LEVEL: str = "INFO"

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def gemini_models(self) -> List[str]:
        """GEMINI_MODEL followed by fallbacks, de-duplicated, order preserved."""
        models = [self.GEMINI_MODEL] + [m.strip() for m in self.GEMINI_FALLBACK_MODELS.split(",")]
        return list(dict.fromkeys(m for m in models if m))

    @property
    def retrieval_mode(self) -> RetrievalMode:
        if self.RETRIEVAL_MODE:
            return self.RETRIEVAL_MODE
        return "hybrid" if self.USE_HYBRID else "vector"


# Global settings instance
settings = Settings()
