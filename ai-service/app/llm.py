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
            http_options=types.HttpOptions(
                # HttpOptions.timeout is expressed in milliseconds.
                timeout=int(settings.LLM_TIMEOUT_SECONDS * 1000),
                # Exponential backoff with jitter on transient server errors. 429 is deliberately
                # NOT retried here: a quota 429 (e.g. the free tier's per-day limit) never succeeds
                # on retry and only burns the tool/request timeouts. Callers move straight to the
                # next model in GEMINI_FALLBACK_MODELS instead; the eval harness waits out 429s itself.
                retry_options=types.HttpRetryOptions(
                    attempts=settings.LLM_MAX_ATTEMPTS,
                    initial_delay=1.0,
                    max_delay=20.0,
                    exp_base=2.0,
                    jitter=1.0,
                    http_status_codes=[500, 502, 503, 504],
                ),
            ),
        )
    except Exception as e:
        logger.warning("Could not initialize Gemini client: %s", e)
        return None
