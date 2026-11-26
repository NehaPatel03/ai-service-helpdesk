"""
Per-run agent context.

Tools exposed to Gemini have model-facing signatures (query, category). Values the
model should not control — such as which ticket is being analysed — are passed through
a ContextVar set by the agent loop for the duration of one run.
"""

from contextvars import ContextVar
from typing import Optional

current_ticket_id: ContextVar[Optional[int]] = ContextVar("current_ticket_id", default=None)
