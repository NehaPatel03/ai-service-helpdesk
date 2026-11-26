"""
Shared Google GenAI client factory.

All Gemini calls (agent, reranker, embeddings) go through this client so they share
one request timeout (settings.LLM_TIMEOUT_SECONDS).
"""

import logging
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)


def get_genai_client() -> Optional["genai.Client"]:  # noqa: F821
    """Returns a configured genai.Client, or None when GEMINI_API_KEY is not set."""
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
