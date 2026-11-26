"""
Phase 6 API: analysis display details, user feedback and analytics.

Endpoints (mounted in app.main):
  POST /feedback                       thumbs up/down on an agent run
  GET  /analyses/latest?ticket_id=N    most recent agent analysis for a ticket (for page reloads)
  GET  /analytics                      counts, schema-valid rate, feedback summary
"""

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Query
from psycopg2.extras import RealDictCursor

from app.db.connection import get_db_connection
from app.rag.ticket_search import similar_to_ticket
from app.schemas import (
    AnalysisResponse,
    AnalyticsResponse,
    CitedArticle,
    FeedbackRequest,
    FeedbackResponse,
    RelatedTicket,
    ToolTraceItem,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# agent_runs rows written by the automated test suite before tests were isolated from
# the shared database (titles come from ai-service/tests fixtures). They are excluded
# from analytics instead of being deleted. Runs with no linked ticket are excluded too.
TEST_RUN_TITLES = (
    "VPN connection failed on remote client",
    "PostgreSQL connection pool exhausted",
    "DNS resolution failure",
    "Stuck in loop",
    "API Crash Simulation",
    "Schema Retry Test",
    "Unrecoverable Schema Test",
    "Telemetry Test",
)
REAL_RUN_FILTER = "ticket_id IS NOT NULL AND COALESCE(input::json->>'title', '') <> ALL(%s)"


# ------------------------------------------------------------------ display helpers

def build_trace(tool_calls: List[Dict[str, Any]]) -> List[ToolTraceItem]:
    items = []
    for c in tool_calls or []:
        result = c.get("result")
        count = len(result) if isinstance(result, list) else (1 if isinstance(result, dict) and result.get("status") == "found" else None)
        items.append(ToolTraceItem(
            step=int(c.get("step") or 0),
            tool=str(c.get("tool_name") or c.get("tool") or ""),
            args=c.get("args") or {},
            latency_ms=int(c.get("latency_ms") or 0),
            result_count=count,
            error=c.get("error"),
        ))
    return items


def cited_details(
    tool_calls: List[Dict[str, Any]], kb_ids: List[int], ticket_ids: List[int]
) -> Tuple[List[CitedArticle], List[RelatedTicket]]:
    """Titles for cited KB articles / related tickets, taken from the tool results of the same run."""
    kb_titles: Dict[int, str] = {}
    tickets: Dict[int, Dict[str, Any]] = {}
    for c in tool_calls or []:
        result = c.get("result")
        name = c.get("tool_name") or c.get("tool")
        if name == "search_kb" and isinstance(result, list):
            for r in result:
                if isinstance(r, dict) and "article_id" in r:
                    kb_titles.setdefault(int(r["article_id"]), str(r.get("title") or ""))
        elif name == "search_similar_tickets" and isinstance(result, list):
            for r in result:
                if isinstance(r, dict) and "ticket_id" in r:
                    tickets.setdefault(int(r["ticket_id"]), r)
        elif name == "get_ticket_history" and isinstance(result, dict) and "ticket_id" in result:
            tickets.setdefault(int(result["ticket_id"]), {"title": result.get("title"), "status": result.get("current_status")})
    articles = [CitedArticle(id=i, title=kb_titles.get(i, f"KB article {i}")) for i in kb_ids]
    related = [
        RelatedTicket(
            id=i,
            title=str(tickets.get(i, {}).get("title") or f"Ticket #{i}"),
            status=tickets.get(i, {}).get("status"),
            similarity_score=tickets.get(i, {}).get("similarity_score"),
        )
        for i in ticket_ids
    ]
    return articles, related


def _rate(numerator: Optional[int], denominator: int) -> Optional[float]:
    return (numerator or 0) / denominator if denominator else None


# ------------------------------------------------------------------ endpoints

@router.post("/feedback", response_model=FeedbackResponse, status_code=201)
def submit_feedback(request: FeedbackRequest):
    """Records thumbs up/down for an agent run."""
    conn = get_db_connection()
    if conn is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM agent_runs WHERE id = %s;", (request.agent_run_id,))
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail=f"Agent run {request.agent_run_id} not found")
            cur.execute(
                "INSERT INTO feedback (agent_run_id, helpful, comment) VALUES (%s, %s, %s) RETURNING id;",
                (request.agent_run_id, request.helpful, (request.comment or "").strip() or None),
            )
            feedback_id = cur.fetchone()[0]
        conn.commit()
        return FeedbackResponse(id=feedback_id, agent_run_id=request.agent_run_id, helpful=request.helpful)
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        logger.error("Failed to store feedback: %s", e)
        raise HTTPException(status_code=500, detail="Could not store feedback") from e
    finally:
        conn.close()


@router.get("/analyses/latest", response_model=AnalysisResponse)
def latest_analysis(ticket_id: int = Query(..., gt=0)):
    """Most recent agent analysis for a ticket, so the UI can show it after a reload."""
    conn = get_db_connection()
    if conn is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, output, tool_calls, status, used_fallback, valid_schema, grounding_valid,
                       steps_count, latency_ms, tokens_in, tokens_out, created_at
                FROM agent_runs
                WHERE ticket_id = %s AND output IS NOT NULL
                ORDER BY id DESC LIMIT 1;
            """, (ticket_id,))
            row = cur.fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="No analysis for this ticket yet")

    output = row["output"] if isinstance(row["output"], dict) else json.loads(row["output"])
    tool_calls = row["tool_calls"] if isinstance(row["tool_calls"], list) else json.loads(row["tool_calls"] or "[]")
    steps = output.get("suggested_steps") or []
    articles, related = cited_details(tool_calls, output.get("kb_sources") or [], output.get("related_ticket_ids") or [])
    return AnalysisResponse(
        summary=f"Incident Analysis: {output.get('root_cause', '')[:120]}",
        suggestedCategory="",
        suggestedPriority="",
        possibleCause=output.get("root_cause", ""),
        suggestedSolution="\n".join(f"{i + 1}. {s}" for i, s in enumerate(steps)),
        relevantArticleIds=output.get("kb_sources") or [],
        keyTroubleshootingSteps=steps,
        confidence=output.get("confidence", "low"),
        engine="heuristic_fallback" if row["used_fallback"] else "gemini_agent",
        root_cause=output.get("root_cause"),
        suggested_steps=steps,
        related_ticket_ids=output.get("related_ticket_ids") or [],
        kb_sources=output.get("kb_sources") or [],
        steps_count=row["steps_count"],
        grounding_valid=row["grounding_valid"],
        valid_schema=row["valid_schema"],
        agent_run_id=row["id"],
        status=row["status"],
        latency_ms=row["latency_ms"],
        tokens_in=row["tokens_in"],
        tokens_out=row["tokens_out"],
        trace=build_trace(tool_calls),
        kb_source_details=articles,
        related_ticket_details=related,
        created_at=row["created_at"].isoformat() if row["created_at"] else None,
    )


@router.get("/tickets/{ticket_id}/similar")
def similar_tickets(ticket_id: int, limit: int = Query(4, ge=1, le=10)):
    """Similar historical tickets (hybrid: stored pgvector embedding + full-text, RRF)."""
    conn = get_db_connection()
    if conn is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        results = similar_to_ticket(conn, ticket_id, top_k=limit)
    finally:
        conn.close()
    if results is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return {"ticket_id": ticket_id, "count": len(results), "results": results}


@router.get("/analytics", response_model=AnalyticsResponse)
def analytics():
    """Aggregate analysis and feedback metrics over real (non-test) agent runs."""
    conn = get_db_connection()
    if conn is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    titles = list(TEST_RUN_TITLES)
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"""
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE created_at >= now() - interval '7 days') AS last7,
                       COUNT(*) FILTER (WHERE valid_schema) AS valid,
                       COUNT(*) FILTER (WHERE grounding_valid) AS grounded,
                       COUNT(*) FILTER (WHERE used_fallback) AS fallback,
                       AVG(latency_ms) AS avg_latency, AVG(tokens_in) AS avg_in, AVG(tokens_out) AS avg_out
                FROM agent_runs WHERE {REAL_RUN_FILTER};
            """, (titles,))
            agg = cur.fetchone()
            cur.execute(f"SELECT COUNT(*) AS n FROM agent_runs WHERE NOT ({REAL_RUN_FILTER});", (titles,))
            excluded = cur.fetchone()["n"]
            cur.execute(f"""
                SELECT status, COUNT(*) AS n FROM agent_runs WHERE {REAL_RUN_FILTER} GROUP BY status ORDER BY n DESC;
            """, (titles,))
            statuses = {r["status"] or "unknown": int(r["n"]) for r in cur.fetchall()}
            cur.execute(f"""
                SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS day, COUNT(*) AS n,
                       COUNT(*) FILTER (WHERE valid_schema) AS valid
                FROM agent_runs
                WHERE {REAL_RUN_FILTER} AND created_at >= now() - interval '14 days'
                GROUP BY 1 ORDER BY 1;
            """, (titles,))
            daily = [{"day": r["day"], "analyses": int(r["n"]), "schema_valid": int(r["valid"])} for r in cur.fetchall()]
            cur.execute(f"""
                SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE f.helpful) AS helpful
                FROM feedback f JOIN agent_runs ON agent_runs.id = f.agent_run_id
                WHERE {REAL_RUN_FILTER};
            """, (titles,))
            fb = cur.fetchone()
    finally:
        conn.close()

    total = int(agg["total"] or 0)
    fb_total = int(fb["total"] or 0)
    fb_helpful = int(fb["helpful"] or 0)
    return AnalyticsResponse(
        total_analyses=total,
        analyses_last_7_days=int(agg["last7"] or 0),
        schema_valid_rate=_rate(agg["valid"], total),
        grounding_valid_rate=_rate(agg["grounded"], total),
        fallback_rate=_rate(agg["fallback"], total),
        avg_latency_ms=float(agg["avg_latency"]) if agg["avg_latency"] is not None else None,
        avg_tokens_in=float(agg["avg_in"]) if agg["avg_in"] is not None else None,
        avg_tokens_out=float(agg["avg_out"]) if agg["avg_out"] is not None else None,
        feedback_total=fb_total,
        feedback_helpful=fb_helpful,
        feedback_not_helpful=fb_total - fb_helpful,
        helpful_rate=_rate(fb_helpful, fb_total),
        status_breakdown=statuses,
        daily=daily,
        excluded_test_runs=int(excluded or 0),
    )
