"""
RAG Pipeline Orchestrator for DigiPlus AI Service.

Retrieval mode (settings.retrieval_mode, overridable per call):
- "vector":   pgvector cosine similarity only (embeddings-only baseline). USE_HYBRID=false.
- "fulltext": PostgreSQL full-text search only.
- "hybrid":   vector + full-text fused with Reciprocal Rank Fusion. USE_HYBRID=true (default).

USE_RERANK=true additionally reranks the top 20 candidates with Gemini down to top_k.
"""

import logging
from typing import List, Optional

from app.config import RetrievalMode, settings
from app.db.connection import get_db_connection
from app.rag.reranker import rerank_candidates
from app.rag.retriever import (
    CandidateChunk,
    hybrid_search,
    search_full_text,
    search_vector,
)

logger = logging.getLogger(__name__)

CANDIDATE_POOL = 20


def resolve_mode(mode: Optional[RetrievalMode], use_hybrid: Optional[bool]) -> RetrievalMode:
    """Explicit mode wins, then the legacy use_hybrid override, then settings."""
    if mode:
        return mode
    if use_hybrid is not None:
        return "hybrid" if use_hybrid else "vector"
    return settings.retrieval_mode


def retrieve_relevant_chunks(
    query: str,
    category: Optional[str] = None,
    top_k: int = 5,
    use_hybrid: Optional[bool] = None,
    use_rerank: Optional[bool] = None,
    conn=None,
    client=None,
    mode: Optional[RetrievalMode] = None,
    kb_source: Optional[str] = None,
) -> List[CandidateChunk]:
    """
    Retrieves the most relevant knowledge base chunks for an incident or query.

    Args:
        query: Problem description, ticket title, or keyword search query.
        category: Optional category filter.
        top_k: Final number of chunks to return (default 5).
        use_hybrid: Legacy override: True -> hybrid, False -> vector only.
        use_rerank: Override for settings.USE_RERANK.
        conn: Optional active database connection.
        client: Optional Gemini client.
        mode: Explicit retrieval mode ("vector" | "fulltext" | "hybrid").
        kb_source: Restrict to kb_articles.source (defaults to settings.KB_SOURCE_FILTER).

    Returns:
        List of CandidateChunk instances ranked by relevance.
    """
    clean_query = (query or "").strip()
    if not clean_query:
        return []

    retrieval_mode = resolve_mode(mode, use_hybrid)
    rerank_flag = settings.USE_RERANK if use_rerank is None else use_rerank
    pool_size = CANDIDATE_POOL if rerank_flag else top_k

    db_conn = conn or get_db_connection()
    if db_conn is None:
        logger.warning("Database unavailable for retrieval.")
        return []

    try:
        logger.info("Retrieval mode=%s rerank=%s", retrieval_mode, rerank_flag)
        if retrieval_mode == "vector":
            candidates = search_vector(
                conn=db_conn, query=clean_query, category=category,
                top_k=pool_size, client=client, kb_source=kb_source,
            )
        elif retrieval_mode == "fulltext":
            candidates = search_full_text(
                conn=db_conn, query=clean_query, category=category,
                top_k=pool_size, kb_source=kb_source,
            )
        else:
            candidates = hybrid_search(
                conn=db_conn, query=clean_query, category=category,
                top_k=CANDIDATE_POOL, client=client, kb_source=kb_source,
            )

        if rerank_flag:
            return rerank_candidates(
                query=clean_query,
                candidates=candidates,
                top_k=top_k,
                client=client,
            )
        return candidates[:top_k]
    finally:
        if conn is None and db_conn:
            db_conn.close()
