"""
Shared Google GenAI client factory.

All Gemini calls (agent, reranker, embeddings) go through this client so they share
one request timeout (settings.LLM_TIMEOUT_SECONDS).
"""

import logging
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)

# Process-wide replacement client (used by the evaluation harness to route every
# Gemini call — agent, reranker, embeddings — through one rate-limited, metered client).
_client_override: Optional[Any] = None


def set_client_override(client: Optional[Any]) -> None:
    global _client_override
    _client_override = client


def get_genai_client() -> Optional["genai.Client"]:  # noqa: F821
    """Returns a configured genai.Client, or None when GEMINI_API_KEY is not set."""
    if _client_override is not None:
        return _client_override
    if not settings.GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        return genai.Client(
            api_key=settings.GEMINI_API_KEY,
            # HttpOptions.timeout is expressed in milliseconds.
            http_options=types.HttpOptions(timeout=int(settings.LLM_TIMEOUT_SECONDS * 1000)),
        )
    except Exception as e:
        logger.warning("Could not initialize Gemini client: %s", e)
        return None
