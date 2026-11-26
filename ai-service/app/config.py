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
