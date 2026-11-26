"""
Pydantic Request and Response Schemas for DigiPlus AI Service.
"""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


# ==============================================================================
# Health Check Schemas
# ==============================================================================
class HealthResponse(BaseModel):
    status: str = "ok"
    version: str
    database: str
    model: str
    embed_model: str
    embed_dim: int


# ==============================================================================
# Ticket & Analysis Schemas
# ==============================================================================
class TicketInput(BaseModel):
    id: int
    title: str = Field(..., min_length=3)
    description: str = Field(..., min_length=5)
    category: str = "Other"
    priority: str = "Medium"


class AnalyzeTicketRequest(BaseModel):
    ticket: TicketInput


class ToolTraceItem(BaseModel):
    """One tool call made by the agent, summarised for display."""
    step: int
    tool: str
    args: Dict[str, Any] = Field(default_factory=dict)
    latency_ms: int = 0
    result_count: Optional[int] = None
    error: Optional[str] = None


class CitedArticle(BaseModel):
    id: int
    title: str


class RelatedTicket(BaseModel):
    id: int
    title: str
    status: Optional[str] = None
    similarity_score: Optional[float] = None


class AnalysisResponse(BaseModel):
    summary: str
    suggestedCategory: str
    suggestedPriority: str
    possibleCause: str
    suggestedSolution: str
    relevantArticleIds: List[int] = Field(default_factory=list)
    keyTroubleshootingSteps: List[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "high"
    engine: str = "gemini_agent"

    # Phase 3 Structured Output Fields
    root_cause: Optional[str] = None
    suggested_steps: List[str] = Field(default_factory=list)
    related_ticket_ids: List[int] = Field(default_factory=list)
    kb_sources: List[int] = Field(default_factory=list)
    steps_count: Optional[int] = None
    grounding_valid: Optional[bool] = None
    valid_schema: Optional[bool] = None
    agent_run_id: Optional[int] = None

    # Phase 6 display fields
    status: Optional[str] = None
    latency_ms: Optional[int] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    trace: List[ToolTraceItem] = Field(default_factory=list)
    kb_source_details: List[CitedArticle] = Field(default_factory=list)
    related_ticket_details: List[RelatedTicket] = Field(default_factory=list)
    created_at: Optional[str] = None


class FeedbackRequest(BaseModel):
    agent_run_id: int = Field(..., gt=0)
    helpful: bool
    comment: Optional[str] = Field(None, max_length=1000)


class FeedbackResponse(BaseModel):
    id: int
    agent_run_id: int
    helpful: bool


class AnalyticsResponse(BaseModel):
    total_analyses: int
    analyses_last_7_days: int
    schema_valid_rate: Optional[float]
    grounding_valid_rate: Optional[float]
    fallback_rate: Optional[float]
    avg_latency_ms: Optional[float]
    avg_tokens_in: Optional[float]
    avg_tokens_out: Optional[float]
    feedback_total: int
    feedback_helpful: int
    feedback_not_helpful: int
    helpful_rate: Optional[float]
    status_breakdown: Dict[str, int] = Field(default_factory=dict)
    daily: List[Dict[str, Any]] = Field(default_factory=list)
    excluded_test_runs: int = 0


# ==============================================================================
# Retrieval & Search Schemas
# ==============================================================================
class SearchResultItem(BaseModel):
    chunk_id: int
    article_id: int
    title: str
    category: str = "General"
    chunk_index: int = 0
    content: str
    score: float
    method: str = "hybrid"
    rank: Optional[int] = None
    source_type: str = "kb"


class SearchResponse(BaseModel):
    query: str
    category: Optional[str] = None
    count: int
    results: List[SearchResultItem]
    use_hybrid: bool = True
    use_rerank: bool = True
    retrieval_mode: str = "hybrid"


# ==============================================================================
# Indexing Schemas
# ==============================================================================
class IndexRequest(BaseModel):
    reindex_all: bool = False


class IndexResponse(BaseModel):
    success: bool
    articles_indexed: int
    chunks_created: int
    tickets_indexed: int  # tickets embedded during this call
    message: str
