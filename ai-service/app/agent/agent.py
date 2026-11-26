"""
Multi-Step Tool-Using Agent Loop for Incident Investigation.

Orchestrates Google Gemini function-calling, tool execution with timeouts, multi-turn
reasoning, Pydantic output validation with one retry, grounding verification,
conversation memory and telemetry logging.
"""

import contextvars
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from google.genai import types as genai_types
from pydantic import ValidationError

from app.agent.context import current_ticket_id
from app.agent.grounding import (
    extract_tool_grounded_ids,
    sanitize_grounded_analysis,
    verify_grounding,
)
from app.agent.logger import log_agent_run
from app.agent.memory import (
    compose_rolling_summary,
    get_ticket_memory,
    update_ticket_memory,
)
from app.agent.schemas import (
    AgentExecutionTrace,
    Analysis,
    ToolCallRecord,
)
from app.agent.tools import ALL_TOOLS, TOOL_REGISTRY
from app.config import settings
from app.llm import get_genai_client
from app.schemas import TicketInput

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts"

# Shared pool for tool execution so each call can be bounded by a timeout.
# A timed-out tool thread cannot be killed; it finishes in the background and its
# result is discarded.
_TOOL_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agent-tool")


def _load_prompt(filename: str) -> str:
    path = PROMPTS_DIR / filename
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    return ""


SYSTEM_PROMPT_TEMPLATE = _load_prompt("system.txt")
RETRY_PROMPT_TEMPLATE = _load_prompt("retry.txt")
USER_PROMPT_TEMPLATE = _load_prompt("user.txt")


def _clean_json_text(text: str) -> str:
    """Strips markdown code blocks and whitespace from JSON response strings."""
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    return cleaned


def _response_text(response: Any) -> str:
    try:
        return response.text or ""
    except Exception:
        return ""


def generate_fallback_analysis_pydantic(ticket: TicketInput) -> Analysis:
    """
    Deterministic baseline Analysis used when Gemini is unavailable or the run fails.
    It never cites KB articles or tickets, because no evidence was retrieved.
    """
    title_lower = f"{ticket.title} {ticket.description}".lower()

    if "vpn" in title_lower or "anyconnect" in title_lower or "globalprotect" in title_lower:
        return Analysis(
            root_cause="SSL/TLS VPN gateway timeout, MTU fragmentation mismatch, or stale client authentication tokens.",
            confidence="low",
            suggested_steps=[
                "Check the VPN client logs for handshake timeouts",
                "Disable IPv6 on the active adapter and retry the connection",
                "Reset tunnel MTU to 1360 and clear saved credentials in client preferences",
            ],
        )
    elif "postgres" in title_lower or "rds" in title_lower or "connection pool" in title_lower:
        return Analysis(
            root_cause="PostgreSQL client connection pool saturation (max_connections exhausted) caused by unclosed transaction leaks.",
            confidence="low",
            suggested_steps=[
                "Query pg_stat_activity for idle-in-transaction connections exceeding 60s",
                "Terminate locking backend queries via pg_terminate_backend(pid)",
                "Increase the PgBouncer pool ceiling and verify application connection pooling",
            ],
        )
    elif "dns" in title_lower or "nxdomain" in title_lower:
        return Analysis(
            root_cause="DNS forwarder resolution failure, internal resolver cache corruption, or root hints timeout.",
            confidence="low",
            suggested_steps=[
                "Run nslookup against the authoritative domain controller",
                "Flush the client resolver cache via ipconfig /flushdns",
                "Restart the DNS server service and verify forward lookup zones",
            ],
        )
    return Analysis(
        root_cause="Service configuration constraint or unhandled exception in a backend application component.",
        confidence="low",
        suggested_steps=[
            "Inspect error logs in the system event viewer or service stdout",
            "Verify service resource consumption (CPU/Memory/Disk)",
            "Restart the affected service and confirm operational status",
        ],
    )


def _build_user_prompt(ticket: TicketInput, memory: Optional[str]) -> str:
    memory_section = ""
    if memory:
        memory_section = f"\n\nPrior Investigation Context for Ticket #{ticket.id}:\n{memory}\n"
    template = USER_PROMPT_TEMPLATE or (
        "Investigate Incident Ticket #{id}:\n- Title: {title}\n- Description: {description}\n"
        "- Category: {category}\n- Priority: {priority}{memory_section}"
    )
    return (
        template.replace("{id}", str(ticket.id))
        .replace("{title}", ticket.title)
        .replace("{description}", ticket.description)
        .replace("{category}", ticket.category)
        .replace("{priority}", ticket.priority)
        .replace("{memory_section}", memory_section)
    )


def _execute_tool(name: str, args: Dict[str, Any], step: int) -> Tuple[ToolCallRecord, Dict[str, Any]]:
    """Runs one tool with a timeout. Returns the trace record and the function response payload."""
    tool_func = TOOL_REGISTRY.get(name)
    if not tool_func:
        err = f"Tool '{name}' is not recognized."
        logger.warning(err)
        return ToolCallRecord(step=step, tool_name=name, args=args, error=err), {"error": err}

    start = time.time()
    ctx = contextvars.copy_context()  # carry current_ticket_id into the worker thread
    future = _TOOL_EXECUTOR.submit(ctx.run, tool_func, **args)
    try:
        result = future.result(timeout=settings.TOOL_TIMEOUT_SECONDS)
        record = ToolCallRecord(
            step=step, tool_name=name, args=args, result=result,
            latency_ms=int((time.time() - start) * 1000),
        )
        return record, {"result": result}
    except FutureTimeoutError:
        err = f"Tool '{name}' timed out after {settings.TOOL_TIMEOUT_SECONDS:g}s"
        logger.error(err)
    except Exception as exec_err:
        err = str(exec_err)
        logger.error("Error executing %s: %s", name, err)
    record = ToolCallRecord(
        step=step, tool_name=name, args=args,
        latency_ms=int((time.time() - start) * 1000), error=err,
    )
    return record, {"error": err}


def run_incident_agent(
    ticket: TicketInput,
    max_steps: int = 5,
    client: Optional[Any] = None,
    persist: bool = True,
) -> Tuple[Analysis, AgentExecutionTrace]:
    """
    Executes the multi-step tool-using Gemini Agent loop to investigate an incident ticket.

    Steps 1..max_steps-1 may call tools; the final step disables tools so the model must
    answer. If no valid Analysis is produced the deterministic fallback is returned and
    the run is marked used_fallback / valid_schema=False.

    Args:
        ticket: TicketInput incident details.
        max_steps: Maximum model turns (default 5).
        client: Optional pre-configured Google GenAI client (for testing/dependency injection).
        persist: When False (evaluation runs) nothing is written to the database: no
            conversation memory read/update and no agent_runs row.

    Returns:
        Tuple of (Analysis, AgentExecutionTrace). trace.agent_run_id is set when the run
        was persisted to agent_runs.
    """
    start_time = time.time()
    trace = AgentExecutionTrace(ticket_id=ticket.id, status="success")
    ticket_token = current_ticket_id.set(ticket.id)

    try:
        previous_memory = get_ticket_memory(ticket.id) if persist else None
        system_prompt = SYSTEM_PROMPT_TEMPLATE or "You are a Senior IT Service Desk AI Troubleshooting Agent."
        user_prompt = _build_user_prompt(ticket, previous_memory)

        if client is None:
            client = get_genai_client()

        final_analysis: Optional[Analysis] = None

        if client is None:
            logger.info("No GEMINI_API_KEY configured; using heuristic fallback analysis.")
            trace.status = "fallback"
            trace.used_fallback = True
            trace.error = "GEMINI_API_KEY not configured"
            final_analysis = generate_fallback_analysis_pydantic(ticket)
        else:
            final_analysis = _run_loop(client, ticket, system_prompt, user_prompt, max_steps, trace)

        # Grounding verification against evidence returned by tools in this run
        grounded_tickets, grounded_kb = extract_tool_grounded_ids(trace.tool_calls)
        trace.grounding = verify_grounding(final_analysis, grounded_tickets, grounded_kb, current_ticket_id=ticket.id)
        sanitized = sanitize_grounded_analysis(final_analysis, trace.grounding)
        trace.final_analysis = sanitized
        trace.latency_ms = int((time.time() - start_time) * 1000)

        # Conversation memory persists only for successful model-generated analyses
        if persist and not trace.used_fallback and trace.status == "success":
            update_ticket_memory(ticket.id, compose_rolling_summary(previous_memory, sanitized))

        if persist:
            trace.agent_run_id = log_agent_run(trace, ticket.model_dump())
        return sanitized, trace
    finally:
        current_ticket_id.reset(ticket_token)


def _generate(client: Any, contents: List[Any], config: Any, trace: AgentExecutionTrace) -> Any:
    """Calls the configured model, then fallbacks; adds token usage to the trace."""
    last_err: Optional[Exception] = None
    for model in settings.gemini_models:
        try:
            response = client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as call_err:
            last_err = call_err
            logger.warning("Agent call with model %s failed: %s", model, call_err)
            continue
        trace.models_used.append(model)
        meta = getattr(response, "usage_metadata", None)
        if meta:
            trace.tokens_in += getattr(meta, "prompt_token_count", 0) or 0
            trace.tokens_out += getattr(meta, "candidates_token_count", 0) or 0
        return response
    raise RuntimeError(f"All model calls failed: {last_err}")


def _run_loop(
    client: Any,
    ticket: TicketInput,
    system_prompt: str,
    user_prompt: str,
    max_steps: int,
    trace: AgentExecutionTrace,
) -> Analysis:
    contents: List[Any] = [
        genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=user_prompt)])
    ]
    no_afc = genai_types.AutomaticFunctionCallingConfig(disable=True)
    tools_config = genai_types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=ALL_TOOLS,
        temperature=0.2,
        automatic_function_calling=no_afc,
    )
    # Tools stay declared (history contains function calls) but calling them is disabled.
    answer_config = genai_types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=ALL_TOOLS,
        temperature=0.2,
        automatic_function_calling=no_afc,
        tool_config=genai_types.ToolConfig(
            function_calling_config=genai_types.FunctionCallingConfig(mode="NONE")
        ),
    )

    try:
        for step in range(1, max_steps + 1):
            trace.steps_count = step
            is_last_step = step == max_steps
            logger.info("Agent step %d/%d for ticket #%d", step, max_steps, ticket.id)
            response = _generate(client, contents, answer_config if is_last_step else tools_config, trace)

            function_calls = getattr(response, "function_calls", None)
            if function_calls:
                if is_last_step:
                    logger.warning("Agent reached maximum step limit (%d)", max_steps)
                    trace.status = "max_steps_reached"
                    trace.error = f"No final answer after {max_steps} steps"
                    break
                if response.candidates and response.candidates[0].content:
                    contents.append(response.candidates[0].content)
                parts = []
                for func_call in function_calls:
                    fargs = dict(func_call.args or {})
                    logger.info("Agent requested tool: %s with args: %s", func_call.name, fargs)
                    record, payload = _execute_tool(func_call.name, fargs, step)
                    trace.tool_calls.append(record)
                    parts.append(genai_types.Part.from_function_response(name=func_call.name, response=payload))
                contents.append(genai_types.Content(role="user", parts=parts))
                continue

            raw_text = _response_text(response)
            try:
                analysis = Analysis.model_validate_json(_clean_json_text(raw_text))
                trace.valid_schema = True
                trace.status = "success"
                return analysis
            except (ValidationError, json.JSONDecodeError, ValueError) as val_err:
                logger.warning("Analysis validation failed; retrying once: %s", val_err)
                trace.schema_retried = True
                retry_prompt = (
                    RETRY_PROMPT_TEMPLATE
                    .replace("{error_message}", str(val_err))
                    .replace("{previous_response}", raw_text[:400])
                )
                if response.candidates and response.candidates[0].content:
                    contents.append(response.candidates[0].content)
                contents.append(genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=retry_prompt)]))
                retry_response = _generate(client, contents, answer_config, trace)
                try:
                    analysis = Analysis.model_validate_json(_clean_json_text(_response_text(retry_response)))
                    trace.valid_schema = True
                    trace.status = "success"
                    return analysis
                except Exception as retry_err:
                    logger.error("Validation retry also failed: %s", retry_err)
                    trace.status = "validation_failed"
                    trace.error = f"Schema validation failed after retry: {retry_err}"[:1000]
                    break
    except Exception as agent_err:
        logger.error("Unhandled exception during agent loop: %s", agent_err, exc_info=True)
        trace.status = "api_error"
        trace.error = str(agent_err)[:1000]

    trace.valid_schema = False
    trace.used_fallback = True
    return generate_fallback_analysis_pydantic(ticket)
