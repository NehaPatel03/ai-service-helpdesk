"""Offline tests for Phase 6 endpoints: /feedback, /analyses/latest, /analytics and display helpers."""

import datetime as dt
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import insights
from app.main import app

from fakes import FakeConnection

client = TestClient(app)

TOOL_CALLS = [
    {"step": 1, "tool_name": "search_kb", "args": {"query": "vpn"}, "latency_ms": 120,
     "result": [{"article_id": 17, "title": "VPN timeouts"}, {"article_id": 4, "title": "Wi-Fi"}], "error": None},
    {"step": 1, "tool_name": "search_similar_tickets", "args": {"query": "vpn"}, "latency_ms": 80,
     "result": [{"ticket_id": 73, "title": "VPN drops", "status": "Resolved", "similarity_score": 0.73}], "error": None},
    {"step": 2, "tool_name": "suggest_assignee", "args": {"category": "Network"}, "latency_ms": 1, "result": {"team": "NOC"}, "error": None},
    {"step": 2, "tool_name": "search_kb", "args": {"query": "x"}, "latency_ms": 15000, "result": None, "error": "timed out"},
]


def test_build_trace_and_cited_details():
    trace = insights.build_trace(TOOL_CALLS)
    assert [t.tool for t in trace] == ["search_kb", "search_similar_tickets", "suggest_assignee", "search_kb"]
    assert trace[0].result_count == 2 and trace[2].result_count is None and trace[3].error == "timed out"
    articles, related = insights.cited_details(TOOL_CALLS, [17, 99], [73])
    assert [(a.id, a.title) for a in articles] == [(17, "VPN timeouts"), (99, "KB article 99")]
    assert related[0].title == "VPN drops" and related[0].similarity_score == 0.73


def test_feedback_validates_and_stores():
    def handler(sql, params):
        if sql.startswith("SELECT 1 FROM agent_runs"):
            return [(1,)]
        if sql.startswith("INSERT INTO feedback"):
            return [(5,)]
        return []

    conn = FakeConnection(handler)
    with patch("app.insights.get_db_connection", return_value=conn):
        res = client.post("/feedback", json={"agent_run_id": 43, "helpful": True, "comment": "  spot on "})
    assert res.status_code == 201 and res.json() == {"id": 5, "agent_run_id": 43, "helpful": True}
    insert = conn.sql_matching("INSERT INTO feedback")[0]
    assert insert[1] == (43, True, "spot on") and conn.commits == 1


def test_feedback_unknown_run_is_404_and_bad_payload_422():
    conn = FakeConnection(lambda sql, p: [])
    with patch("app.insights.get_db_connection", return_value=conn):
        assert client.post("/feedback", json={"agent_run_id": 999, "helpful": False}).status_code == 404
    assert conn.commits == 0
    assert client.post("/feedback", json={"agent_run_id": 0, "helpful": True}).status_code == 422
    assert client.post("/feedback", json={"agent_run_id": 3}).status_code == 422


def test_latest_analysis_returns_structured_output_and_trace():
    row = {
        "id": 43, "status": "success", "used_fallback": False, "valid_schema": True, "grounding_valid": True,
        "steps_count": 2, "latency_ms": 16973, "tokens_in": 4680, "tokens_out": 302,
        "created_at": dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc),
        "output": {"root_cause": "MTU blackhole", "confidence": "high", "suggested_steps": ["Clamp MSS"],
                   "related_ticket_ids": [73], "kb_sources": [17]},
        "tool_calls": TOOL_CALLS,
    }
    with patch("app.insights.get_db_connection", return_value=FakeConnection(lambda sql, p: [row])):
        res = client.get("/analyses/latest?ticket_id=61")
    body = res.json()
    assert res.status_code == 200
    assert body["agent_run_id"] == 43 and body["root_cause"] == "MTU blackhole" and body["confidence"] == "high"
    assert body["kb_source_details"] == [{"id": 17, "title": "VPN timeouts"}]
    assert body["related_ticket_details"][0]["id"] == 73 and len(body["trace"]) == 4
    assert body["engine"] == "gemini_agent"


def test_latest_analysis_404_when_never_analysed():
    with patch("app.insights.get_db_connection", return_value=FakeConnection(lambda sql, p: [])):
        assert client.get("/analyses/latest?ticket_id=5").status_code == 404


def test_analytics_excludes_test_runs_and_computes_rates():
    def handler(sql, params):
        if "AS total," in sql and "avg_latency" in sql:
            return [{"total": 4, "last7": 3, "valid": 3, "grounded": 4, "fallback": 1,
                     "avg_latency": 12000.0, "avg_in": 4000.0, "avg_out": 300.0}]
        if "WHERE NOT (" in sql:
            return [{"n": 34}]
        if "GROUP BY status" in sql:
            return [{"status": "success", "n": 3}, {"status": "api_error", "n": 1}]
        if "date_trunc" in sql:
            return [{"day": "2026-11-26", "n": 4, "valid": 3}]
        if "FROM feedback" in sql:
            return [{"total": 2, "helpful": 1}]
        return []

    conn = FakeConnection(handler)
    with patch("app.insights.get_db_connection", return_value=conn):
        body = client.get("/analytics").json()
    assert body["total_analyses"] == 4 and body["schema_valid_rate"] == 0.75 and body["fallback_rate"] == 0.25
    assert body["helpful_rate"] == 0.5 and body["feedback_not_helpful"] == 1
    assert body["excluded_test_runs"] == 34 and body["status_breakdown"] == {"success": 3, "api_error": 1}
    for sql, params in conn.executed:
        assert "ticket_id IS NOT NULL" in sql
        assert list(insights.TEST_RUN_TITLES) in [p for p in params if isinstance(p, list)]


def test_analytics_503_when_db_down():
    with patch("app.insights.get_db_connection", return_value=None):
        assert client.get("/analytics").status_code == 503
