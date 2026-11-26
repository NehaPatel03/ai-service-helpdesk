"""
DigiPlus AI Service - FastAPI Application.

Provides endpoints for:
- Health checks: GET /health
- Ticket Analysis: POST /analyze-ticket
- Knowledge & Incident Search: GET /search
- Indexing & Embedding: POST /index
"""

import asyncio
import logging
import secrets
from typing import List, Literal, Optional
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db.connection import check_db_health, get_db_connection
from app.agent.agent import run_incident_agent
from app.insights import build_trace, cited_details
from app.insights import router as insights_router
from app.middleware import ObservabilityMiddleware, configure_logging
from app.rag.pipeline import retrieve_relevant_chunks
from app.rag.indexer import index_all_articles, index_tickets
from app.schemas import (
    AnalysisResponse,
    AnalyzeTicketRequest,
    HealthResponse,
    IndexRequest,
    IndexResponse,
    SearchResponse,
    SearchResultItem,
    TicketInput,
)

# Logging: LOG_FORMAT=json in production (one JSON object per line, with request ids)
configure_logging(settings.LOG_FORMAT, settings.LOG_LEVEL)
logger = logging.getLogger("ai_service")

# Initialize FastAPI app
app = FastAPI(
    title="DigiPlus AI Service",
    description="Python FastAPI service providing Tool-Using LLM Agent, Hybrid Retrieval, and Incident Diagnostics.",
    version=settings.APP_VERSION,
)

# CORS: only the configured origins (the Next.js app calls this service server-side).
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Request-ID"],
)

# Request ids, access logs and per-client rate limits on the expensive endpoints.
app.add_middleware(
    ObservabilityMiddleware,
    limits={
        path: limit
        for path, limit in {
            "/analyze-ticket": settings.RATE_LIMIT_ANALYZE_PER_MIN,
            "/search": settings.RATE_LIMIT_SEARCH_PER_MIN,
            "/feedback": settings.RATE_LIMIT_FEEDBACK_PER_MIN,
        }.items()
        if limit > 0
    },
    trust_forwarded=settings.TRUST_FORWARDED_FOR,
)

app.include_router(insights_router)


@app.get("/")
async def root():
    """Root endpoint welcoming visitors and directing to documentation and active endpoints."""
    return {
        "service": "DigiPlus AI Microservice",
        "version": settings.APP_VERSION,
        "status": "online",
        "endpoints": {
            "health": "/health",
            "docs": "/docs",
            "redoc": "/redoc",
            "search": "/search",
            "analyze_ticket": "/analyze-ticket (POST)",
            "index_kb": "/index (POST)",
            "feedback": "/feedback (POST)",
            "latest_analysis": "/analyses/latest?ticket_id=N",
            "analytics": "/analytics",
        },
        "frontend": "http://localhost:3000",
    }


@app.get("/health", response_model=HealthResponse)
def health_check():
    """Health check endpoint reporting API status, database reachability, and active models."""
    db_status = check_db_health()
    return HealthResponse(
        status="ok",
        version=settings.APP_VERSION,
        database=db_status,
        model=settings.GEMINI_MODEL,
        embed_model=settings.EMBED_MODEL,
        embed_dim=settings.EMBED_DIM,
    )


@app.post("/analyze-ticket", response_model=AnalysisResponse)
async def analyze_ticket(request: AnalyzeTicketRequest):
    """
    Analyzes an incident ticket using the Phase 3 Tool-Using Gemini Agent.
    Executes function calling across search_similar_tickets, search_kb, get_ticket_history,
    and suggest_assignee, validating grounded references, recording rolling conversation memory,
    and persisting telemetry logs to PostgreSQL.
    """
    ticket = request.ticket
    logger.info("Executing Phase 3 AI Agent for Ticket #%d: '%s' [%s / %s]", ticket.id, ticket.title, ticket.category, ticket.priority)

    try:
        # The agent is blocking (Gemini + DB calls): run it in the threadpool so the event loop
        # stays responsive, and bound the whole run. A timed-out run keeps going in its thread
        # and still logs to agent_runs; the caller gets the fallback answer.
        analysis, trace = await asyncio.wait_for(
            run_in_threadpool(run_incident_agent, ticket),
            timeout=settings.ANALYZE_TIMEOUT_SECONDS,
        )

        tool_calls = [c.model_dump() for c in trace.tool_calls]
        kb_details, related_details = cited_details(tool_calls, analysis.kb_sources, analysis.related_ticket_ids)

        # Build clean numbered remediation guide
        steps_text = "\n".join(f"{i+1}. {s}" for i, s in enumerate(analysis.suggested_steps))
        if not steps_text:
            steps_text = "1. Apply standard technical runbook\n2. Verify system recovery"

        return AnalysisResponse(
            summary=f"Incident Analysis: {analysis.root_cause[:120]}...",
            suggestedCategory=ticket.category,
            suggestedPriority=ticket.priority,
            possibleCause=analysis.root_cause,
            suggestedSolution=steps_text,
            relevantArticleIds=analysis.kb_sources,
            keyTroubleshootingSteps=analysis.suggested_steps or ["Inspect service logs", "Execute diagnostic checklist"],
            confidence=analysis.confidence,
            engine="gemini_agent" if not trace.used_fallback else "heuristic_fallback",
            root_cause=analysis.root_cause,
            suggested_steps=analysis.suggested_steps,
            related_ticket_ids=analysis.related_ticket_ids,
            kb_sources=analysis.kb_sources,
            steps_count=trace.steps_count,
            grounding_valid=trace.grounding.is_valid,
            agent_run_id=trace.agent_run_id,
            valid_schema=trace.valid_schema,
            status=trace.status,
            latency_ms=trace.latency_ms,
            tokens_in=trace.tokens_in,
            tokens_out=trace.tokens_out,
            trace=build_trace(tool_calls),
            kb_source_details=kb_details,
            related_ticket_details=related_details,
        )
    except asyncio.TimeoutError:
        logger.error("Agent run for ticket #%d exceeded %.0fs; returning fallback", ticket.id, settings.ANALYZE_TIMEOUT_SECONDS)
        fallback = generate_fallback_analysis(ticket)
        fallback.status = "timeout"
        return fallback
    except Exception as e:
        logger.error("Error running Phase 3 incident agent: %s", e, exc_info=True)
        return generate_fallback_analysis(ticket)


def generate_fallback_analysis(ticket: TicketInput) -> AnalysisResponse:
    """Keyword heuristic used only if the agent itself raises. Cites no sources (nothing was retrieved)."""
    title_lower = f"{ticket.title} {ticket.description}".lower()

    if "vpn" in title_lower or "anyconnect" in title_lower or "globalprotect" in title_lower:
        return AnalysisResponse(
            summary=f"VPN Gateway connectivity degradation affecting {ticket.title}.",
            suggestedCategory="VPN and access",
            suggestedPriority="High",
            possibleCause="SSL tunnel handshake timeout, MTU fragmentation mismatch, or stale client authentication tokens.",
            suggestedSolution="1. Verify client reachability to gateway on port 443\n2. Clear saved credentials in VPN preferences\n3. Disable IPv6 binding and adjust MTU to 1360",
            relevantArticleIds=[],
            keyTroubleshootingSteps=[
                "Check %LOCALAPPDATA%\\Palo Alto Networks\\GlobalProtect\\PanGPS.log",
                "Disable IPv6 on active Wi-Fi adapter via PowerShell",
                "Switch client gateway selection to secondary failover gateway"
            ],
            confidence="low",
            engine="heuristic_fallback",
        )
    elif "postgres" in title_lower or "rds" in title_lower or "connection pool" in title_lower or "deadlock" in title_lower:
        return AnalysisResponse(
            summary=f"Database resource saturation identified in {ticket.title}.",
            suggestedCategory="database",
            suggestedPriority="Urgent",
            possibleCause="Connection pool exhaustion (max_connections reached) caused by unindexed long-running queries or connection leaks.",
            suggestedSolution="1. Inspect active transactions via pg_stat_activity\n2. Terminate blocking backend queries with pg_terminate_backend\n3. Configure PgBouncer pool multiplexing and verify application connection pooling",
            relevantArticleIds=[],
            keyTroubleshootingSteps=[
                "Query pg_stat_activity for queries running longer than 60 seconds",
                "Kill locking long-running transactions via pg_terminate_backend",
                "Check CloudWatch DatabaseConnections metric over the past 2 hours"
            ],
            confidence="low",
            engine="heuristic_fallback",
        )
    elif "dns" in title_lower or "nxdomain" in title_lower or "servfail" in title_lower:
        return AnalysisResponse(
            summary=f"Domain name resolution failure affecting {ticket.title}.",
            suggestedCategory="network",
            suggestedPriority="High",
            possibleCause="Internal DNS forwarder timeout, cache corruption, or root hints reachability failure.",
            suggestedSolution="1. Verify DNS resolver responds on UDP port 53\n2. Flush resolver cache on server and client\n3. Restart DNS server service and verify forward lookup zones",
            relevantArticleIds=[],
            keyTroubleshootingSteps=[
                "Execute nslookup against authoritative domain controller",
                "Flush client DNS cache via ipconfig /flushdns",
                "Restart named or Windows DNS server service"
            ],
            confidence="low",
            engine="heuristic_fallback",
        )
    elif "lockout" in title_lower or "badpwdcount" in title_lower or "password" in title_lower:
        return AnalysisResponse(
            summary=f"Account authentication failure and lockout cycle for {ticket.title}.",
            suggestedCategory="account and password",
            suggestedPriority="Medium",
            possibleCause="Active Directory BadPwdCount loop triggered by mobile device Wi-Fi profile or legacy scheduled task.",
            suggestedSolution="1. Check Security Event ID 4740 on PDC for caller computer\n2. Clear stored stale credentials in Windows Credential Manager\n3. Unlock account via Unlock-ADAccount",
            relevantArticleIds=[],
            keyTroubleshootingSteps=[
                "Query PDC Security log for Event ID 4740",
                "Purge cached network credentials on caller device",
                "Unlock account in Active Directory Users and Computers"
            ],
            confidence="low",
            engine="heuristic_fallback",
        )
    else:
        return AnalysisResponse(
            summary=f"Incident assessment for {ticket.title}.",
            suggestedCategory=ticket.category if ticket.category != "Other" else "Software",
            suggestedPriority=ticket.priority,
            possibleCause="Service configuration mismatch, process termination, or network resource constraint.",
            suggestedSolution="1. Check service diagnostic logs\n2. Verify resource consumption (CPU/Memory/Disk)\n3. Restart affected service and confirm operational status",
            relevantArticleIds=[],
            keyTroubleshootingSteps=[
                "Inspect error logs in system event viewer or container stdout",
                "Confirm network reachability and authorization permissions",
                "Apply standard remediation runbook and verify resolution"
            ],
            confidence="low",
            engine="heuristic_fallback",
        )


@app.get("/search", response_model=SearchResponse)
def search(
    query: str = Query(..., min_length=2, description="Search query string"),
    category: Optional[str] = Query(None, description="Optional category filter"),
    top_k: int = Query(5, ge=1, le=20, description="Number of results to return"),
    mode: Optional[Literal["vector", "fulltext", "hybrid"]] = Query(None, description="Retrieval mode override"),
    rerank: Optional[bool] = Query(None, description="Override USE_RERANK"),
):
    """
    Search knowledge-base runbooks (default: pgvector + full-text fused with RRF, then Gemini rerank).
    """
    logger.info("Search requested: query='%s', category=%s, top_k=%d, mode=%s, rerank=%s", query, category, top_k, mode, rerank)

    effective_mode = mode or settings.retrieval_mode
    effective_rerank = settings.USE_RERANK if rerank is None else rerank
    candidates = retrieve_relevant_chunks(
        query=query,
        category=category,
        top_k=top_k,
        mode=effective_mode,
        use_rerank=effective_rerank,
    )

    results: List[SearchResultItem] = [
        SearchResultItem(
            chunk_id=c.chunk_id,
            article_id=c.article_id,
            title=c.article_title,
            category=c.category,
            chunk_index=c.chunk_index,
            content=c.content,
            score=c.score,
            method=c.method,
            rank=c.rank,
            source_type="kb",
        )
        for c in candidates
    ]

    return SearchResponse(
        query=query,
        category=category,
        count=len(results),
        results=results,
        use_hybrid=effective_mode == "hybrid",
        use_rerank=effective_rerank,
        retrieval_mode=effective_mode,
    )


@app.post("/index", response_model=IndexResponse)
def index_data(request: IndexRequest, x_admin_token: Optional[str] = Header(None)):
    """
    Indexes knowledge-base articles and chunks with embeddings into PostgreSQL pgvector,
    and embeds tickets missing an embedding. Requires X-Admin-Token when ADMIN_TOKEN is set.
    """
    if settings.ADMIN_TOKEN and not secrets.compare_digest(x_admin_token or "", settings.ADMIN_TOKEN):
        raise HTTPException(status_code=401, detail="Missing or invalid X-Admin-Token")
    logger.info("Indexing requested (reindex_all=%s)", request.reindex_all)

    conn = get_db_connection()
    if conn is None:
        return IndexResponse(
            success=False,
            articles_indexed=0,
            chunks_created=0,
            tickets_indexed=0,
            message="PostgreSQL database offline. Please configure DATABASE_URL in .env.local",
        )

    try:
        index_result = index_all_articles(conn=conn)
        ticket_result = index_tickets(conn=conn, only_missing=not request.reindex_all)
        ticket_count = ticket_result["tickets_indexed"]

        return IndexResponse(
            success=True,
            articles_indexed=index_result["articles_indexed"],
            chunks_created=index_result["chunks_created"],
            tickets_indexed=ticket_count,
            message=(
                f"Indexed {index_result['articles_indexed']} articles into {index_result['chunks_created']} chunks "
                f"and embedded {ticket_count} tickets in {index_result['duration_seconds'] + ticket_result['duration_seconds']:.2f}s."
            ),
        )
    except Exception as e:
        logger.error("Error during indexing: %s", e)
        return IndexResponse(
            success=False,
            articles_indexed=0,
            chunks_created=0,
            tickets_indexed=0,
            message=f"Indexing error: {str(e)}",
        )
    finally:
        conn.close()
