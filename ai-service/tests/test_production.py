"""Offline tests for Phase 5 production basics and the similar-tickets endpoint."""

import json
import logging
import time
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import main as main_module
from app.config import Settings, settings
from app.middleware import JsonFormatter, ObservabilityMiddleware, SlidingWindowLimiter, request_id_var

from fakes import FakeConnection


def _app(limits, trust_forwarded=False):
    app = FastAPI()
    app.add_middleware(ObservabilityMiddleware, limits=limits, trust_forwarded=trust_forwarded)

    @app.get("/limited")
    def limited():
        return {"ok": True, "request_id": request_id_var.get()}

    @app.get("/open")
    def open_endpoint():
        return {"ok": True}

    return app


def test_rate_limit_returns_429_with_retry_after():
    client = TestClient(_app({"/limited": 2}))
    assert client.get("/limited").status_code == 200
    assert client.get("/limited").status_code == 200
    blocked = client.get("/limited")
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) >= 1
    assert all(client.get("/open").status_code == 200 for _ in range(5))  # unlimited path


def test_rate_limit_is_per_client_when_trusting_proxy():
    client = TestClient(_app({"/limited": 1}, trust_forwarded=True))
    assert client.get("/limited", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert client.get("/limited", headers={"X-Forwarded-For": "2.2.2.2, 10.0.0.1"}).status_code == 200
    assert client.get("/limited", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 429


def test_sliding_window_frees_slots():
    t = {"now": 0.0}
    limiter = SlidingWindowLimiter(clock=lambda: t["now"])
    assert limiter.check("b", "c", 1) is None
    assert limiter.check("b", "c", 1) is not None
    t["now"] = 61.0
    assert limiter.check("b", "c", 1) is None


def test_request_id_is_propagated_and_returned():
    client = TestClient(_app({}))
    res = client.get("/limited", headers={"X-Request-ID": "abc123"})
    assert res.headers["X-Request-ID"] == "abc123" and res.json()["request_id"] == "abc123"
    assert len(client.get("/limited").headers["X-Request-ID"]) == 12


def test_json_formatter_includes_extras_and_request_id():
    record = logging.LogRecord("ai_service.access", logging.INFO, __file__, 1, "GET %s -> %d", ("/x", 200), None)
    record.duration_ms = 12.5
    token = request_id_var.set("rid-1")
    try:
        payload = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert payload["msg"] == "GET /x -> 200" and payload["request_id"] == "rid-1" and payload["duration_ms"] == 12.5


def test_cors_allows_only_configured_origins():
    client = TestClient(main_module.app)
    allowed = client.options("/search", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"
    denied = client.options("/search", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in denied.headers
    assert Settings(CORS_ORIGINS="https://a.app, https://b.app", _env_file=None).cors_origins == ["https://a.app", "https://b.app"]


def test_index_requires_admin_token_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", "s3cret")
    client = TestClient(main_module.app)
    assert client.post("/index", json={}).status_code == 401
    assert client.post("/index", json={}, headers={"X-Admin-Token": "wrong"}).status_code == 401
    ok = client.post("/index", json={}, headers={"X-Admin-Token": "s3cret"})
    assert ok.status_code == 200 and ok.json()["success"] is False  # offline DB, but authorised


def test_analyze_timeout_returns_fallback(monkeypatch):
    monkeypatch.setattr(settings, "ANALYZE_TIMEOUT_SECONDS", 0.2)

    def slow_agent(ticket):
        time.sleep(1.0)

    monkeypatch.setattr(main_module, "run_incident_agent", slow_agent)
    client = TestClient(main_module.app)
    start = time.time()
    res = client.post("/analyze-ticket", json={"ticket": {"id": 1, "title": "VPN down again", "description": "Cannot connect"}})
    assert res.status_code == 200 and time.time() - start < 0.9
    body = res.json()
    assert body["status"] == "timeout" and body["engine"] == "heuristic_fallback" and body["relevantArticleIds"] == []


def test_similar_tickets_endpoint_uses_stored_embedding():
    vector = "[" + ",".join(["0.1"] * settings.EMBED_DIM) + "]"

    def handler(sql, params):
        if "embedding::text" in sql:
            return [{"id": 5, "title": "VPN drops", "description": "hourly", "embedding": vector}]
        if sql.strip().startswith("SELECT t.id FROM tickets t"):
            return [(9,), (12,)]
        if "ts_rank_cd" in sql:
            return [{"id": 12, "title": "x", "description": "", "category": "", "priority": "", "status": "", "resolution": None, "text_rank": 0.3}]
        if "WHERE t.id = ANY" in sql:
            import datetime as dt
            row = {"title": "t", "category": "Network", "priority": "High", "status": "Resolved", "resolution": "fixed",
                   "created_at": dt.datetime(2026, 1, 1), "similarity": 0.81}
            return [{"id": 9, **row}, {"id": 12, **row, "similarity": 0.7}]
        return []

    conn = FakeConnection(handler)
    with patch("app.insights.get_db_connection", return_value=conn), \
         patch("app.rag.ticket_search.embed_text") as mock_embed:
        res = TestClient(main_module.app).get("/tickets/5/similar?limit=2")
    body = res.json()
    assert res.status_code == 200 and [r["id"] for r in body["results"]] == [12, 9]  # 12 is in both rankings
    assert body["results"][0]["matched_by"] == "vector+full_text" and body["results"][1]["similarity_score"] == 0.81
    mock_embed.assert_not_called()  # stored embedding reused: no Gemini call per page view
    assert all("t.id <> %s" in sql for sql, _ in conn.executed if "FROM tickets t" in sql and "ANY" not in sql)


def test_similar_tickets_404():
    with patch("app.insights.get_db_connection", return_value=FakeConnection(lambda sql, p: [])):
        assert TestClient(main_module.app).get("/tickets/999/similar").status_code == 404
