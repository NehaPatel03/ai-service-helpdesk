"""
Runs each (golden ticket, config) item and produces one result record per item.

Configs:
  embeddings_only : pgvector top-5            -> single-shot answer
  hybrid          : vector + FTS + RRF top-5  -> single-shot answer
  hybrid_rerank   : hybrid -> Gemini rerank   -> single-shot answer
  full_agent      : tool-using agent (its search_kb uses hybrid + rerank)
"""

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.agent.agent import run_incident_agent
from app.agent.schemas import Analysis
from app.rag.pipeline import retrieve_relevant_chunks
from app.schemas import TicketInput

from harness.dataset import GoldenTicket
from harness.llm_steps import MAX_EVIDENCE_CHARS, format_context, generate_answer, judge_answer
from harness.metered_client import QuotaExhaustedError, metered
from harness.metrics import hit_rank, unique_in_order

CONFIGS: Dict[str, Dict[str, Any]] = {
    "embeddings_only": {"mode": "vector", "rerank": False, "label": "Embeddings only"},
    "hybrid": {"mode": "hybrid", "rerank": False, "label": "Hybrid (vector + FTS, RRF)"},
    "hybrid_rerank": {"mode": "hybrid", "rerank": True, "label": "Hybrid + Gemini rerank"},
    "full_agent": {"mode": None, "rerank": None, "label": "Full agent (tools)"},
}
TOP_K = 5


class QuotaStop(Exception):
    """Raised to stop the run when Gemini quota is exhausted; the item is not recorded."""


class DegradedResult(Exception):
    """A Gemini call failed and was swallowed by a fallback (e.g. reranker -> RRF order).
    The item is recorded as not completed so a --resume run retries it."""


def is_degraded(record: Dict[str, Any]) -> bool:
    """True for records produced while a component silently fell back (also used on --resume)."""
    return any(str(m).endswith("_fallback") for m in record.get("retrieval_methods", []))


def _retrieval_answer(client, model, golden: GoldenTicket, cfg: Dict[str, Any]) -> Dict[str, Any]:
    chunks = retrieve_relevant_chunks(
        golden.query, top_k=TOP_K, mode=cfg["mode"], use_rerank=cfg["rerank"], client=client,
    )
    retrieved = unique_in_order(c.article_id for c in chunks)
    gen = generate_answer(client, model, golden.title, golden.description, chunks)
    analysis = gen.analysis
    cited: List[int] = []
    grounding_valid: Optional[bool] = None
    if analysis is not None:
        cited = [i for i in unique_in_order(analysis.kb_sources) if i in retrieved]
        grounding_valid = len(cited) == len(unique_in_order(analysis.kb_sources)) and not analysis.related_ticket_ids
    return {
        "retrieved_article_ids": retrieved,
        "retrieval_methods": [c.method for c in chunks],
        "analysis": analysis.model_dump() if analysis else None,
        "schema_valid": gen.schema_valid,
        "schema_retried": gen.schema_retried,
        "used_fallback": False,
        "status": "success" if gen.schema_valid else "validation_failed",
        "grounding_valid": grounding_valid,
        "cited_kb_ids": cited,
        "evidence": format_context(chunks),
        "error": gen.error if not gen.schema_valid else None,
    }


def _agent_evidence(tool_calls) -> Tuple[List[int], str]:
    articles: List[int] = []
    parts: List[str] = []
    for call in tool_calls:
        if call.error or not isinstance(call.result, list):
            continue
        for item in call.result:
            if not isinstance(item, dict):
                continue
            if call.tool_name == "search_kb" and "article_id" in item:
                articles.append(int(item["article_id"]))
                parts.append(f"[article_id={item['article_id']}] {item.get('content', '')}")
            elif call.tool_name == "search_similar_tickets" and "ticket_id" in item:
                parts.append(f"[ticket_id={item['ticket_id']}] {item.get('title', '')}. Resolution: {item.get('resolution', '')}")
    return unique_in_order(articles), "\n\n".join(parts)


def _agent_answer(client, golden: GoldenTicket) -> Dict[str, Any]:
    ticket = TicketInput(id=golden.ticket_id, title=golden.title, description=golden.description)
    analysis, trace = run_incident_agent(ticket, client=client, persist=False)
    if trace.error and ("429" in trace.error or "RESOURCE_EXHAUSTED" in trace.error or "quota" in trace.error.lower()):
        raise QuotaStop(trace.error)
    retrieved, evidence = _agent_evidence(trace.tool_calls)
    return {
        "retrieved_article_ids": retrieved,
        "retrieval_methods": [t.tool_name for t in trace.tool_calls],
        "analysis": analysis.model_dump(),
        "schema_valid": trace.valid_schema,
        "schema_retried": trace.schema_retried,
        "used_fallback": trace.used_fallback,
        "status": trace.status,
        "grounding_valid": trace.grounding.is_valid,
        "cited_kb_ids": list(analysis.kb_sources),
        "evidence": evidence,
        "agent_steps": trace.steps_count,
        "tool_calls": [{"tool": t.tool_name, "args": t.args, "latency_ms": t.latency_ms, "error": t.error,
                        "results": len(t.result) if isinstance(t.result, list) else None} for t in trace.tool_calls],
        "error": trace.error,
    }


def evaluate_item(
    client: Any,
    answer_model: str,
    judge_model: str,
    golden: GoldenTicket,
    config: str,
    expected_db_article_id: int,
    judge: bool = True,
    clock: Callable[[], float] = time.perf_counter,
) -> Dict[str, Any]:
    """Evaluates one ticket under one config. Raises QuotaStop if quota ran out."""
    record: Dict[str, Any] = {
        "ticket_id": golden.ticket_id,
        "config": config,
        "expected_seed_article_id": golden.expected_kb_article_id,
        "expected_db_article_id": expected_db_article_id,
        "completed": False,
    }
    with metered() as meter:
        start = clock()
        try:
            if config == "full_agent":
                out = _agent_answer(client, golden)
            else:
                out = _retrieval_answer(client, answer_model, golden, CONFIGS[config])
        except QuotaExhaustedError as e:
            raise QuotaStop(str(e)) from e
        answer_elapsed = clock() - start
        answer_wait = meter.wait_seconds
        answer_usage = (meter.generate_calls, meter.tokens_in, meter.tokens_out, set(meter.models), meter.embed_requests)
        if meter.quota_exhausted:
            # A tool or reranker swallowed a quota error: the result is degraded, don't score it.
            raise QuotaStop("quota exhausted during answer generation")
        if meter.errors or is_degraded(out):
            raise DegradedResult("; ".join(meter.errors) or "component fell back during answer generation")

        judge_result = None
        if judge and out["analysis"] is not None:
            try:
                judge_result = judge_answer(
                    client, judge_model, golden.title, golden.description, golden.reference_resolution,
                    Analysis(**out["analysis"]), out["evidence"],
                )
            except QuotaExhaustedError as e:
                raise QuotaStop(str(e)) from e

    calls, tin, tout, models, embeds = answer_usage
    record.update(out)
    record.update({
        "hit_rank": hit_rank(out["retrieved_article_ids"], expected_db_article_id, TOP_K),
        # Answer latency excludes time spent waiting on the eval rate limiter / 429 backoff.
        "latency_ms": int(max(answer_elapsed - answer_wait, 0.0) * 1000),
        "rate_limit_wait_ms": int(answer_wait * 1000),
        "tokens_in": tin,
        "tokens_out": tout,
        "llm_calls": calls,
        "embed_requests": embeds,
        "models": sorted(models),
        "judge": judge_result.model_dump() if judge_result else None,
        "evidence_chars": len(out["evidence"]),
        # Kept (truncated exactly as the judge saw it) so judgments can be audited.
        "evidence": out["evidence"][:MAX_EVIDENCE_CHARS],
        "completed": True,
    })
    return record
