"""
Production middleware for the AI service: structured logging with request ids, and
per-client rate limiting for the expensive endpoints.
"""

import json
import logging
import threading
import time
import uuid
from collections import deque
from contextvars import ContextVar
from typing import Deque, Dict, Optional, Tuple

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
access_logger = logging.getLogger("ai_service.access")


# ------------------------------------------------------------------ logging

class JsonFormatter(logging.Formatter):
    """One JSON object per line: easy to search in Render/Railway/Fly log viewers."""

    RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", (), None)).keys()) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for key, value in vars(record).items():
            if key not in self.RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


def configure_logging(fmt: str = "text", level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s [%(request_id)s]: %(message)s"))
    handler.addFilter(RequestIdFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    # Quieter third-party request logs; our access log covers requests.
    for noisy in ("httpx", "uvicorn.access", "google_genai.models"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ------------------------------------------------------------------ rate limiting

class SlidingWindowLimiter:
    """In-memory sliding-window limiter (per process). Good enough for a single instance."""

    def __init__(self, clock=time.monotonic):
        self._hits: Dict[Tuple[str, str], Deque[float]] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def check(self, bucket: str, client: str, limit: int, window_seconds: float = 60.0) -> Optional[int]:
        """Records a hit. Returns None if allowed, else seconds until the next slot frees up."""
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault((bucket, client), deque())
            while hits and now - hits[0] >= window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(window_seconds - (now - hits[0])) + 1)
            hits.append(now)
            if len(self._hits) > 10_000:  # bound memory: drop idle clients
                for key in [k for k, v in self._hits.items() if not v]:
                    del self._hits[key]
            return None


def client_key(request: Request, trust_forwarded: bool) -> str:
    if trust_forwarded:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Assigns a request id, applies rate limits, and writes one access-log line per request."""

    def __init__(self, app, limits: Dict[str, int], trust_forwarded: bool = False, limiter: Optional[SlidingWindowLimiter] = None):
        super().__init__(app)
        self.limits = limits  # path -> requests per minute
        self.trust_forwarded = trust_forwarded
        self.limiter = limiter or SlidingWindowLimiter()

    async def dispatch(self, request: Request, call_next) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        token = request_id_var.set(request_id)
        start = time.perf_counter()
        client = client_key(request, self.trust_forwarded)
        try:
            limit = self.limits.get(request.url.path)
            if limit and request.method != "OPTIONS":
                retry_after = self.limiter.check(request.url.path, client, limit)
                if retry_after is not None:
                    response: Response = JSONResponse(
                        {"detail": f"Rate limit exceeded ({limit}/minute). Try again in {retry_after}s."},
                        status_code=429,
                        headers={"Retry-After": str(retry_after)},
                    )
                    self._log(request, response.status_code, start, client)
                    response.headers["X-Request-ID"] = request_id
                    return response
            response = await call_next(request)
            self._log(request, response.status_code, start, client)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            request_id_var.reset(token)

    @staticmethod
    def _log(request: Request, status: int, start: float, client: str) -> None:
        access_logger.info(
            "%s %s -> %d", request.method, request.url.path, status,
            extra={"method": request.method, "path": request.url.path, "status": status,
                   "duration_ms": round((time.perf_counter() - start) * 1000, 1), "client": client},
        )
