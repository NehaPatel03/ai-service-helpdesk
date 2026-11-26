"""
Gemini Embedding Generation Module for DigiPlus AI Service.

Generates dense 768-dimensional vector embeddings using Gemini (gemini-embedding-001)
with output_dimensionality=768 matching pgvector table schemas.
Includes batching, dimension validation, retry with exponential backoff, and rate limit handling.
"""

import logging
import re
import time
from typing import List, Optional
from app.config import settings
from app.llm import get_genai_client

logger = logging.getLogger(__name__)

# Re-exported from settings so there is a single source of truth (matches vector(768)).
EMBED_DIM: int = settings.EMBED_DIM

MAX_RATE_LIMIT_WAITS = 10
MAX_RATE_LIMIT_DELAY_SECONDS = 90.0


def rate_limit_delay(error: Exception) -> Optional[float]:
    """
    Seconds to wait if `error` is a Gemini 429 / RESOURCE_EXHAUSTED, else None.
    Uses the server's suggested retry delay when present ("retry in 42.6s" /
    "retryDelay': '42s'"), plus a small margin, capped at MAX_RATE_LIMIT_DELAY_SECONDS.
    """
    text = str(error)
    if "429" not in text and "RESOURCE_EXHAUSTED" not in text:
        return None
    match = re.search(r"retry in ([\d.]+)s", text) or re.search(r"retryDelay'?:\s*'(\d+)s", text)
    suggested = float(match.group(1)) if match else 30.0
    return min(suggested + 2.0, MAX_RATE_LIMIT_DELAY_SECONDS)


def get_gemini_client():
    """Initializes and returns the official Gemini client if API key is present."""
    return get_genai_client()


def embed_text(
    text: str,
    client = None,
    model: Optional[str] = None,
    max_retries: int = 3,
    initial_delay: float = 1.0,
) -> List[float]:
    """
    Generates a single 768-dimensional embedding vector for input text with retry logic.

    Args:
        text: Query or content string to embed.
        client: Optional pre-configured genai.Client.
        model: Model name override (defaults to settings.EMBED_MODEL).
        max_retries: Number of retry attempts on rate limit or transient errors.
        initial_delay: Initial backoff delay in seconds.

    Returns:
        List of 768 float values.
    """
    clean_text = (text or "").strip()
    if not clean_text:
        raise ValueError("Cannot generate embedding for empty text.")

    results = embed_texts(
        texts=[clean_text],
        client=client,
        model=model,
        batch_size=1,
        max_retries=max_retries,
        initial_delay=initial_delay,
    )
    if not results or len(results[0]) != EMBED_DIM:
        raise RuntimeError(f"Embedding generation failed to return a valid {EMBED_DIM}-dim vector.")
    return results[0]


def embed_texts(
    texts: List[str],
    client = None,
    model: Optional[str] = None,
    batch_size: int = 10,
    max_retries: int = 3,
    initial_delay: float = 1.0,
) -> List[List[float]]:
    """
    Generates 768-dimensional embeddings for a batch of texts with retry and exponential backoff.

    Args:
        texts: List of strings to embed.
        client: Optional genai.Client.
        model: Embedding model name (defaults to settings.EMBED_MODEL).
        batch_size: Number of texts per batch request.
        max_retries: Max retry attempts per batch.
        initial_delay: Starting delay in seconds for exponential backoff.

    Returns:
        List of 768-dim float vectors corresponding 1-to-1 with input texts.
    """
    if not texts:
        return []

    target_model = model or settings.EMBED_MODEL
    gemini_client = client or get_gemini_client()
    if gemini_client is None:
        raise RuntimeError("GEMINI_API_KEY is not configured or Gemini client unavailable.")

    from google.genai import types

    all_embeddings: List[List[float]] = []

    for i in range(0, len(texts), batch_size):
        batch = [t.strip() if t and t.strip() else " " for t in texts[i : i + batch_size]]
        delay = initial_delay
        success = False
        attempt = 0
        rate_limit_waits = 0

        while attempt < max_retries:
            attempt += 1
            try:
                response = gemini_client.models.embed_content(
                    model=target_model,
                    contents=batch if len(batch) > 1 else batch[0],
                    config=types.EmbedContentConfig(
                        output_dimensionality=EMBED_DIM
                    ),
                )

                # Extract embedding vectors from response
                batch_vectors: List[List[float]] = []
                if hasattr(response, "embeddings") and response.embeddings:
                    batch_vectors = [list(e.values) for e in response.embeddings]
                elif hasattr(response, "embedding") and response.embedding:
                    batch_vectors = [list(response.embedding.values)]
                else:
                    raise ValueError(f"Unexpected response format from {target_model}: {response}")

                # Validate dimensions
                for v in batch_vectors:
                    if len(v) != EMBED_DIM:
                        raise ValueError(f"Expected embedding dimension {EMBED_DIM}, got {len(v)}")

                all_embeddings.extend(batch_vectors)
                success = True
                break

            except Exception as e:
                rate_limit_wait = rate_limit_delay(e)
                logger.warning(
                    "Embedding attempt %d/%d for batch [%d:%d] failed: %s",
                    attempt,
                    max_retries,
                    i,
                    i + len(batch),
                    str(e)[:200],
                )
                # Rate limits (429) don't consume the retry budget: wait as long as
                # the API asks (bounded), up to MAX_RATE_LIMIT_WAITS times per batch.
                if rate_limit_wait is not None and rate_limit_waits < MAX_RATE_LIMIT_WAITS:
                    rate_limit_waits += 1
                    attempt -= 1
                    logger.info("Rate limited; waiting %.0fs before retrying", rate_limit_wait)
                    time.sleep(rate_limit_wait)
                    continue
                if attempt == max_retries:
                    raise RuntimeError(
                        f"Failed to generate embeddings after {max_retries} attempts: {e}"
                    ) from e
                time.sleep(delay)
                delay *= 2.0

        if not success:
            raise RuntimeError(f"Embedding failed for batch starting at index {i}")

    return all_embeddings
