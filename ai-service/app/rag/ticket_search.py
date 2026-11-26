"""
Related-ticket retrieval using the same hybrid approach as KB search:
pgvector cosine similarity over tickets.embedding plus PostgreSQL full-text search
over title/description/resolution, fused with Reciprocal Rank Fusion.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from psycopg2.extras import RealDictCursor

from app.config import RetrievalMode, settings
from app.rag.embeddings import embed_text
from app.rag.retriever import OR_TSQUERY_SQL, rrf

logger = logging.getLogger(__name__)

CANDIDATE_POOL = 20
TICKET_TSV_SQL = (
    "to_tsvector('english', coalesce(t.title,'') || ' ' || coalesce(t.description,'') "
    "|| ' ' || coalesce(t.resolution,''))"
)
TICKET_COLUMNS = "t.id, t.title, t.description, t.category, t.priority, t.status, t.resolution"


def _ticket_filter_sql(category: Optional[str], exclude_ticket_id: Optional[int]) -> Tuple[str, List[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if category and category.strip() and category.strip() not in ("All", "Other"):
        clauses.append("t.category ILIKE %s")
        params.append(f"%{category.strip()}%")
    if exclude_ticket_id:
        clauses.append("t.id <> %s")
        params.append(int(exclude_ticket_id))
    return "".join(f" AND {c}" for c in clauses), params


def _vector_ranking(conn, query: str, filter_sql: str, filter_params: List[Any], client=None) -> List[Dict[str, Any]]:
    try:
        query_vector = embed_text(query, client=client)
    except Exception as e:
        logger.warning("Ticket vector search skipped (embedding failed): %s", e)
        return []
    sql = f"""
        SELECT {TICKET_COLUMNS}, 1.0 - (t.embedding <=> %s::vector) AS similarity
        FROM tickets t
        WHERE t.embedding IS NOT NULL{filter_sql}
        ORDER BY t.embedding <=> %s::vector ASC
        LIMIT %s;
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, [query_vector, *filter_params, query_vector, CANDIDATE_POOL])
        return [dict(r) for r in cur.fetchall()]


def _fulltext_ranking(conn, query: str, filter_sql: str, filter_params: List[Any]) -> List[Dict[str, Any]]:
    sql = f"""
        SELECT {TICKET_COLUMNS}, ts_rank_cd({TICKET_TSV_SQL}, tsq.q) AS text_rank
        FROM tickets t, {OR_TSQUERY_SQL}
        WHERE {TICKET_TSV_SQL} @@ tsq.q{filter_sql}
        ORDER BY text_rank DESC, t.id DESC
        LIMIT %s;
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, [query, *filter_params, CANDIDATE_POOL])
        return [dict(r) for r in cur.fetchall()]


def similar_to_ticket(conn, ticket_id: int, top_k: int = 4, client=None) -> Optional[List[Dict[str, Any]]]:
    """
    Tickets similar to an existing ticket, for the "Similar incidents" panel.

    Uses the ticket's stored embedding (no Gemini call) fused with full-text search over
    its title/description. A ticket without an embedding (e.g. just created in the UI) is
    embedded once and saved. Returns None if the ticket does not exist.
    """
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, title, description, embedding::text AS embedding FROM tickets WHERE id = %s;", (ticket_id,))
        current = cur.fetchone()
    if current is None:
        return None

    vector = current["embedding"]
    if vector is None:
        try:
            from app.rag.indexer import ticket_embedding_text

            values = embed_text(ticket_embedding_text(current["title"], current["description"]), client=client)
            vector = f"[{','.join(str(v) for v in values)}]"
            with conn.cursor() as cur:
                cur.execute("UPDATE tickets SET embedding = %s::vector WHERE id = %s;", (vector, ticket_id))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.warning("Could not embed ticket #%d for similarity: %s", ticket_id, e)
            vector = None

    filter_sql, filter_params = _ticket_filter_sql(None, ticket_id)
    vector_ids: List[int] = []
    if vector is not None:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT t.id FROM tickets t
                WHERE t.embedding IS NOT NULL{filter_sql}
                ORDER BY t.embedding <=> %s::vector ASC LIMIT %s;
            """, [*filter_params, vector, CANDIDATE_POOL])
            vector_ids = [int(r[0]) for r in cur.fetchall()]
    query = f"{current['title']} {current['description']}"
    text_ids = [int(r["id"]) for r in _fulltext_ranking(conn, query, filter_sql, filter_params)]

    fused = rrf([vector_ids, text_ids])[:top_k]
    if not fused:
        return []
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        similarity_sql = "1.0 - (t.embedding <=> %s::vector)" if vector is not None else "NULL"
        params: List[Any] = ([vector] if vector is not None else []) + [fused]
        cur.execute(f"""
            SELECT {TICKET_COLUMNS}, t.created_at,
                   CASE WHEN t.embedding IS NULL THEN NULL ELSE {similarity_sql} END AS similarity
            FROM tickets t WHERE t.id = ANY(%s);
        """, params)
        rows = {int(r["id"]): r for r in cur.fetchall()}

    results = []
    for tid in fused:
        r = rows.get(tid)
        if r is None:
            continue
        results.append({
            "id": tid,
            "title": r["title"],
            "category": r["category"],
            "priority": r["priority"],
            "status": r["status"],
            "resolution": r["resolution"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "similarity_score": round(float(r["similarity"]), 3) if r["similarity"] is not None else None,
            "matched_by": "+".join(m for m, ids in (("vector", vector_ids), ("full_text", text_ids)) if tid in ids),
        })
    return results


def search_tickets(
    conn,
    query: str,
    category: Optional[str] = None,
    top_k: int = 5,
    exclude_ticket_id: Optional[int] = None,
    mode: Optional[RetrievalMode] = None,
    client=None,
) -> List[Dict[str, Any]]:
    """
    Finds historical tickets related to `query`.

    Returns dicts with ticket_id, title, description (truncated), category, priority,
    status, resolution, similarity_score (cosine similarity when the ticket was found by
    vector search, else None), rrf_score and matched_by.
    """
    clean_query = (query or "").strip()
    if not clean_query:
        return []

    retrieval_mode = mode or settings.retrieval_mode
    filter_sql, filter_params = _ticket_filter_sql(category, exclude_ticket_id)

    vector_rows = _vector_ranking(conn, clean_query, filter_sql, filter_params, client) if retrieval_mode in ("vector", "hybrid") else []
    text_rows = _fulltext_ranking(conn, clean_query, filter_sql, filter_params) if retrieval_mode in ("fulltext", "hybrid") else []

    rows_by_id: Dict[int, Dict[str, Any]] = {}
    matched_by: Dict[int, List[str]] = {}
    for row in vector_rows:
        rows_by_id[int(row["id"])] = row
        matched_by.setdefault(int(row["id"]), []).append("vector")
    for row in text_rows:
        rows_by_id.setdefault(int(row["id"]), row)
        matched_by.setdefault(int(row["id"]), []).append("full_text")

    fused_ids = rrf([[int(r["id"]) for r in vector_rows], [int(r["id"]) for r in text_rows]])
    similarity = {int(r["id"]): float(r["similarity"]) for r in vector_rows if r.get("similarity") is not None}

    results: List[Dict[str, Any]] = []
    for rank, tid in enumerate(fused_ids[:top_k], start=1):
        row = rows_by_id[tid]
        results.append({
            "ticket_id": tid,
            "title": row["title"],
            "description": (row["description"] or "")[:250],
            "category": row["category"],
            "priority": row["priority"],
            "status": row["status"],
            "resolution": row["resolution"] or "No resolution recorded",
            "similarity_score": round(similarity[tid], 3) if tid in similarity else None,
            "rank": rank,
            "matched_by": "+".join(matched_by[tid]),
        })
    return results
