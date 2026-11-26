"""
Rate-limited, metered wrapper around google.genai.Client for evaluation runs.

Every Gemini call made while evaluating (answer generation, judge, agent loop, the
agent's tools, reranker, embeddings) goes through one ThrottledClient installed with
app.llm.set_client_override, so that:
- requests are paced to stay under free-tier per-minute limits;
- 429 responses are waited out using the server's suggested delay;
- tokens, call counts, models and time spent waiting are attributed to the current
  (ticket, config) item via a ContextVar meter — waiting time is excluded from latency;
- once quota is exhausted the run stops cleanly instead of scoring degraded fallbacks.
"""

import json
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Set

from app.rag.embeddings import rate_limit_delay


TRANSIENT_BACKOFF_SECONDS = (5.0, 15.0, 30.0)


def is_transient_error(error: Exception) -> bool:
    """Server-side / network errors worth retrying (503 high demand, 500, 504, timeouts)."""
    text = str(error)
    markers = ("503", "UNAVAILABLE", "500 INTERNAL", "504", "DEADLINE_EXCEEDED", "timed out", "Timeout",
               "getaddrinfo", "ConnectError", "Connection reset", "Connection aborted", "RemoteProtocolError")
    return any(m in text for m in markers) or type(error).__name__ in ("ConnectError", "ConnectTimeout", "ReadTimeout", "RemoteProtocolError")


class QuotaExhaustedError(RuntimeError):
    """Raised when Gemini keeps rate-limiting after the allowed number of waits."""


@dataclass
class UsageMeter:
    generate_calls: int = 0
    embed_requests: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    wait_seconds: float = 0.0
    models: Set[str] = field(default_factory=set)
    quota_exhausted: bool = False
    errors: List[str] = field(default_factory=list)


_current_meter: ContextVar[Optional[UsageMeter]] = ContextVar("eval_usage_meter", default=None)
_global_quota_exhausted = threading.Event()


@contextmanager
def metered() -> Iterator[UsageMeter]:
    """Attribute all Gemini usage inside the block to a fresh UsageMeter."""
    meter = UsageMeter()
    token = _current_meter.set(meter)
    try:
        yield meter
    finally:
        _current_meter.reset(token)


class RateLimiter:
    """Simple thread-safe pacing: at most `rpm` request units per rolling minute."""

    def __init__(self, rpm: float, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.interval = 60.0 / rpm if rpm > 0 else 0.0
        self._next_free = 0.0
        self._lock = threading.Lock()
        self._clock = clock
        self._sleep = sleep

    def acquire(self, units: int = 1) -> float:
        """Blocks until `units` requests may be sent. Returns seconds waited."""
        if self.interval <= 0:
            return 0.0
        with self._lock:
            now = self._clock()
            start = max(now, self._next_free)
            self._next_free = start + self.interval * units
            wait = start - now
        if wait > 0:
            self._sleep(wait)
        return max(wait, 0.0)


class _Models:
    def __init__(self, owner: "ThrottledClient"):
        self._owner = owner

    def generate_content(self, model: str, contents: Any, config: Any = None) -> Any:
        return self._owner._call("generate", self._owner.inner.models.generate_content,
                                 units=1, model=model, contents=contents, config=config)

    def embed_content(self, model: str, contents: Any, config: Any = None) -> Any:
        key = (model, json.dumps(contents, sort_keys=True, default=str), getattr(config, "output_dimensionality", None))
        cached = self._owner._embed_cache.get(key)
        if cached is not None:
            return cached
        units = len(contents) if isinstance(contents, list) else 1
        response = self._owner._call("embed", self._owner.inner.models.embed_content,
                                     units=units, model=model, contents=contents, config=config)
        self._owner._embed_cache[key] = response
        return response


class ThrottledClient:
    def __init__(
        self,
        inner: Any,
        generate_rpm: float = 10,
        embed_rpm: float = 90,
        max_rate_limit_waits: int = 6,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.inner = inner
        self.models = _Models(self)
        self._limiters = {"generate": RateLimiter(generate_rpm, sleep=sleep), "embed": RateLimiter(embed_rpm, sleep=sleep)}
        self._max_waits = max_rate_limit_waits
        self._sleep = sleep
        self._embed_cache: Dict[Any, Any] = {}

    @property
    def quota_exhausted(self) -> bool:
        return _global_quota_exhausted.is_set()

    def _call(self, kind: str, fn: Callable[..., Any], units: int, **kwargs: Any) -> Any:
        meter = _current_meter.get()
        if _global_quota_exhausted.is_set():
            if meter:
                meter.quota_exhausted = True
            raise QuotaExhaustedError("Gemini quota exhausted earlier in this run")

        waits = 0
        transient_retries = 0
        while True:
            waited = self._limiters[kind].acquire(units)
            if meter:
                meter.wait_seconds += waited
            try:
                response = fn(**kwargs)
            except Exception as e:
                delay = rate_limit_delay(e)
                if delay is None:
                    if is_transient_error(e) and transient_retries < len(TRANSIENT_BACKOFF_SECONDS):
                        backoff = TRANSIENT_BACKOFF_SECONDS[transient_retries]
                        transient_retries += 1
                        self._sleep(backoff)
                        if meter:
                            meter.wait_seconds += backoff
                        continue
                    # Recorded even if the caller swallows it (reranker/tool fallbacks), so the
                    # runner can refuse to score a silently degraded result.
                    if meter:
                        meter.errors.append(f"{kind}: {str(e)[:200]}")
                    raise
                if waits >= self._max_waits:
                    _global_quota_exhausted.set()
                    if meter:
                        meter.quota_exhausted = True
                    raise QuotaExhaustedError(f"Gemini kept rate-limiting after {waits} waits: {str(e)[:200]}") from e
                waits += 1
                self._sleep(delay)
                if meter:
                    meter.wait_seconds += delay
                continue

            if meter:
                if kind == "generate":
                    meter.generate_calls += 1
                    meter.models.add(kwargs.get("model", ""))
                    usage = getattr(response, "usage_metadata", None)
                    if usage:
                        meter.tokens_in += getattr(usage, "prompt_token_count", 0) or 0
                        meter.tokens_out += getattr(usage, "candidates_token_count", 0) or 0
                else:
                    meter.embed_requests += units
            return response


def reset_quota_state() -> None:
    """Clears the process-wide quota flag (used by tests)."""
    _global_quota_exhausted.clear()
