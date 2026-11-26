"""
Offline tests for the Phase 3 completion work:
- full-text OR semantics, KB source filter, embeddings-only mode
- hybrid related-ticket search excluding the analysed ticket
- tool timeouts, forced final answer, valid_schema / schema_retried bookkeeping
- grounding (article vs chunk ids, self-citation), agent_run_id propagation
- ticket history events, memory persistence SQL, non-destructive seed loading
"""

import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.agent import agent as agent_module
from app.agent.context import current_ticket_id
from app.agent.grounding import verify_grounding
from app.agent.schemas import Analysis
from app.config import Settings, settings
from app.main import generate_fallback_analysis
from app.rag import ticket_search
from app.rag.retriever import rrf, search_full_text, search_vector
from app.schemas import TicketInput

from fakes import FakeConnection

ROOT = Path(__file__).resolve().parents[2]


def _ticket(tid: int = 7) -> TicketInput:
    return TicketInput(id=tid, title="VPN drops every hour", description="GlobalProtect disconnects hourly.", category="VPN & Access", priority="High")


def _analysis_json(**overrides) -> str:
    data = {"root_cause": "Gateway idle timeout", "confidence": "medium", "suggested_steps": ["Raise idle timeout"],
            "related_ticket_ids": [], "kb_sources": []}
    data.update(overrides)
    return json.dumps(data)


class _Resp:
    def __init__(self, function_calls=None, text="", tin=10, tout=5):
        self.function_calls = function_calls
        self.text = text
        self.candidates = [MagicMock(content=MagicMock())]
        self.usage_metadata = MagicMock(prompt_token_count=tin, candidates_token_count=tout)


class _FC:
    def __init__(self, name, args):
        self.name, self.args = name, args


class _RecordingClient:
    """Mock genai client returning queued responses and recording each config."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.configs = []
        self.models = self

    def generate_content(self, model, contents, config):
        self.configs.append(config)
        return self.responses.pop(0)


# ------------------------------------------------------------------ settings

def test_settings_models_and_retrieval_mode():
    s = Settings(GEMINI_MODEL="m1", GEMINI_FALLBACK_MODELS="m2, m1 ,,m3", USE_HYBRID=False, _env_file=None)
    assert s.gemini_models == ["m1", "m2", "m3"]
    assert s.retrieval_mode == "vector"
    assert Settings(USE_HYBRID=True, _env_file=None).retrieval_mode == "hybrid"
    assert Settings(USE_HYBRID=True, RETRIEVAL_MODE="fulltext", _env_file=None).retrieval_mode == "fulltext"


def test_rrf_matches_spec_formula():
    assert rrf([[1, 2, 3], [3, 1]]) == [1, 3, 2]


def test_rate_limit_delay_parses_gemini_429():
    from app.rag.embeddings import MAX_RATE_LIMIT_DELAY_SECONDS, rate_limit_delay

    err = RuntimeError("429 RESOURCE_EXHAUSTED ... Please retry in 42.69s. 'retryDelay': '42s'")
    assert rate_limit_delay(err) == pytest.approx(44.69)
    assert rate_limit_delay(RuntimeError("429 RESOURCE_EXHAUSTED retry in 500s")) == MAX_RATE_LIMIT_DELAY_SECONDS
    assert rate_limit_delay(RuntimeError("503 unavailable")) is None


def test_embed_texts_waits_out_rate_limit_without_using_retries(monkeypatch):
    from app.rag import embeddings

    sleeps = []
    monkeypatch.setattr(embeddings.time, "sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    class _Models:
        def embed_content(self, model, contents, config):
            calls["n"] += 1
            if calls["n"] <= 3:  # three 429s in a row, more than max_retries=2
                raise RuntimeError("429 RESOURCE_EXHAUSTED Please retry in 5s.")
            return MagicMock(embeddings=[MagicMock(values=[0.0] * settings.EMBED_DIM)])

    client = MagicMock(models=_Models())
    vectors = embeddings.embed_texts(["a"], client=client, max_retries=2)
    assert len(vectors) == 1 and sleeps == [7.0, 7.0, 7.0]


# ------------------------------------------------------------------ KB retrieval SQL

def test_full_text_uses_or_semantics_and_filters():
    conn = FakeConnection(lambda sql, p: [])
    search_full_text(conn, "VPN client times out", category="VPN & Access", kb_source="seed")
    sql, params = conn.executed[0]
    assert "replace(plainto_tsquery('english', %s)::text, ' & ', ' | ')::tsquery AS q) AS tsq" in sql
    assert "c.tsv @@ tsq.q" in sql
    assert "a.category ILIKE %s" in sql and "a.source = %s" in sql
    assert params == ["VPN client times out", "%VPN & Access%", "seed", 20]


def test_category_other_is_not_used_as_filter():
    conn = FakeConnection(lambda sql, p: [])
    search_full_text(conn, "printer offline", category="Other")
    sql, params = conn.executed[0]
    assert "a.category ILIKE" not in sql
    assert params == ["printer offline", 20]


def test_vector_search_applies_source_filter():
    conn = FakeConnection(lambda sql, p: [])
    with patch("app.rag.retriever.embed_text", return_value=[0.1] * settings.EMBED_DIM):
        search_vector(conn, "vpn", kb_source="seed", top_k=7)
    sql, params = conn.executed[0]
    assert "a.source = %s" in sql
    assert params[1] == "seed" and params[-1] == 7


# ------------------------------------------------------------------ ticket search

def _ticket_row(tid, **extra):
    row = {"id": tid, "title": f"T{tid}", "description": "d", "category": "Network", "priority": "High",
           "status": "Resolved", "resolution": f"fix {tid}"}
    row.update(extra)
    return row


def test_ticket_search_fuses_vector_and_fulltext_and_excludes_current():
    def handler(sql, params):
        if "<=>" in sql:
            return [_ticket_row(1, similarity=0.9), _ticket_row(2, similarity=0.8)]
        if "ts_rank_cd" in sql:
            return [_ticket_row(2, text_rank=0.5), _ticket_row(3, text_rank=0.4)]
        return []

    conn = FakeConnection(handler)
    with patch("app.rag.ticket_search.embed_text", return_value=[0.0] * settings.EMBED_DIM):
        results = ticket_search.search_tickets(conn, "vpn timeout", exclude_ticket_id=7, mode="hybrid")

    assert [r["ticket_id"] for r in results] == [2, 1, 3]  # 2 is in both rankings
    assert results[0]["matched_by"] == "vector+full_text"
    assert results[2]["similarity_score"] is None  # keyword-only match: no invented score
    for sql, params in conn.executed:
        assert "t.id <> %s" in sql and 7 in params


def test_ticket_search_falls_back_to_fulltext_when_embedding_fails():
    conn = FakeConnection(lambda sql, p: [_ticket_row(4, text_rank=0.3)] if "ts_rank_cd" in sql else [])
    with patch("app.rag.ticket_search.embed_text", side_effect=RuntimeError("no key")):
        results = ticket_search.search_tickets(conn, "printer jam", mode="hybrid")
    assert [r["ticket_id"] for r in results] == [4]


def test_search_similar_tickets_tool_excludes_ticket_from_context():
    from app.agent import tools

    conn = FakeConnection()
    with patch("app.agent.tools.get_db_connection", return_value=conn), \
         patch("app.agent.tools.search_tickets", return_value=[]) as mock_search:
        token = current_ticket_id.set(55)
        try:
            tools.search_similar_tickets("vpn")
        finally:
            current_ticket_id.reset(token)
    assert mock_search.call_args.kwargs["exclude_ticket_id"] == 55
    assert conn.closed


# ------------------------------------------------------------------ ticket history & memory

def test_get_ticket_history_includes_events():
    from app.agent import tools

    def handler(sql, params):
        if "FROM tickets" in sql:
            return [{"id": 3, "title": "t", "description": "d", "category": "Network", "priority": "High",
                     "status": "In Progress", "resolution": None, "created_at": "c", "updated_at": "u",
                     "ai_summary": None, "conversation_summary": "prior"}]
        if "FROM ticket_events" in sql:
            return [{"event_type": "field_change", "field": "status", "old_value": "Open",
                     "new_value": "In Progress", "comment": None, "actor": "web", "created_at": "x"}]
        return []

    with patch("app.agent.tools.get_db_connection", return_value=FakeConnection(handler)):
        res = tools.get_ticket_history(3)
    assert res["status"] == "found"
    assert res["events"][0]["new_value"] == "In Progress"
    assert res["previous_summary"] == "prior"


def test_get_ticket_history_without_events_table():
    from app.agent import tools

    def handler(sql, params):
        if "FROM tickets" in sql:
            return [{"id": 3, "title": "t", "description": "d", "category": "c", "priority": "p", "status": "Open",
                     "resolution": None, "created_at": "c", "updated_at": "u", "ai_summary": None, "conversation_summary": None}]
        if "FROM ticket_events" in sql:
            return Exception('relation "ticket_events" does not exist')
        return []

    conn = FakeConnection(handler)
    with patch("app.agent.tools.get_db_connection", return_value=conn):
        res = tools.get_ticket_history(3)
    assert res["status"] == "found" and res["events"] == []
    assert conn.sql_matching("ROLLBACK TO SAVEPOINT")


def test_memory_update_persists_trimmed_summary():
    from app.agent import memory

    conn = FakeConnection()
    with patch("app.agent.memory.get_db_connection", return_value=conn):
        assert memory.update_ticket_memory(9, "x" * 900) is True
    sql, params = conn.sql_matching("UPDATE tickets")[0]
    assert len(params[0]) == memory.MAX_MEMORY_CHARS and params[1] == 9
    assert conn.commits == 1


def test_memory_read_returns_summary():
    from app.agent import memory

    conn = FakeConnection(lambda sql, p: [{"conversation_summary": "  Root cause: DNS.  ", "ai_summary": None}])
    with patch("app.agent.memory.get_db_connection", return_value=conn):
        assert memory.get_ticket_memory(9) == "Root cause: DNS."


# ------------------------------------------------------------------ agent loop

@pytest.fixture
def no_db(monkeypatch):
    """Isolate the agent from memory/logging side effects."""
    monkeypatch.setattr(agent_module, "get_ticket_memory", lambda tid: None)
    updates = []
    monkeypatch.setattr(agent_module, "update_ticket_memory", lambda tid, s: updates.append((tid, s)) or True)
    monkeypatch.setattr(agent_module, "log_agent_run", lambda trace, inp: 42)
    return updates


def test_successful_run_sets_valid_schema_and_run_id(no_db):
    client = _RecordingClient([_Resp(text=_analysis_json())])
    analysis, trace = agent_module.run_incident_agent(_ticket(), client=client)
    assert trace.valid_schema is True and trace.schema_retried is False
    assert trace.agent_run_id == 42
    assert no_db and no_db[0][0] == 7  # memory updated on success


def test_no_api_key_fallback_is_not_schema_valid(no_db, monkeypatch):
    monkeypatch.setattr(agent_module, "get_genai_client", lambda: None)
    analysis, trace = agent_module.run_incident_agent(_ticket())
    assert trace.status == "fallback" and trace.used_fallback is True
    assert trace.valid_schema is False
    assert analysis.kb_sources == [] and analysis.related_ticket_ids == []
    assert analysis.confidence == "low"
    assert no_db == []  # fallback output never written to memory


def test_final_step_forces_answer_and_max_steps_is_not_schema_valid(no_db):
    loop = [_Resp(function_calls=[_FC("suggest_assignee", {"category": "Network"})]) for _ in range(3)]
    client = _RecordingClient(loop)
    analysis, trace = agent_module.run_incident_agent(_ticket(), max_steps=3, client=client)
    assert trace.status == "max_steps_reached"
    assert trace.valid_schema is False and trace.used_fallback is True
    assert len(trace.tool_calls) == 2  # tools ran on steps 1-2, not on the forced-answer step
    final_cfg = client.configs[-1]
    assert final_cfg.tool_config.function_calling_config.mode == "NONE"
    assert client.configs[0].tool_config is None


def test_tool_timeout_is_recorded(no_db, monkeypatch):
    def slow_tool(query, category=None):
        time.sleep(1.0)
        return []

    monkeypatch.setitem(agent_module.TOOL_REGISTRY, "search_kb", slow_tool)
    monkeypatch.setattr(settings, "TOOL_TIMEOUT_SECONDS", 0.1)
    client = _RecordingClient([
        _Resp(function_calls=[_FC("search_kb", {"query": "vpn"})]),
        _Resp(text=_analysis_json()),
    ])
    start = time.time()
    analysis, trace = agent_module.run_incident_agent(_ticket(), client=client)
    assert time.time() - start < 0.9
    assert "timed out" in trace.tool_calls[0].error
    assert trace.valid_schema is True


def test_tools_see_current_ticket_in_worker_thread(no_db, monkeypatch):
    seen = []
    monkeypatch.setitem(agent_module.TOOL_REGISTRY, "search_similar_tickets",
                        lambda query, category=None: seen.append(current_ticket_id.get()) or [])
    client = _RecordingClient([
        _Resp(function_calls=[_FC("search_similar_tickets", {"query": "vpn"})]),
        _Resp(text=_analysis_json()),
    ])
    agent_module.run_incident_agent(_ticket(31), client=client)
    assert seen == [31]
    assert current_ticket_id.get() is None  # reset after the run


def test_ungrounded_and_self_citations_are_removed(no_db, monkeypatch):
    monkeypatch.setitem(agent_module.TOOL_REGISTRY, "search_kb",
                        lambda query, category=None: [{"article_id": 4, "chunk_id": 12}])
    client = _RecordingClient([
        _Resp(function_calls=[_FC("search_kb", {"query": "vpn"})]),
        _Resp(text=_analysis_json(kb_sources=[4, 12], related_ticket_ids=[7])),
    ])
    analysis, trace = agent_module.run_incident_agent(_ticket(7), client=client)
    assert analysis.kb_sources == [4]  # 12 is a chunk id, not a returned article
    assert analysis.related_ticket_ids == []  # ticket 7 is the ticket under analysis
    assert trace.grounding.is_valid is False
    assert trace.grounding.unsupported_kb_ids == [12]


def test_verify_grounding_dedupes_ids():
    result = verify_grounding(Analysis(root_cause="x", confidence="low", kb_sources=[1, 1]), set(), {1})
    assert result.grounded_kb_ids == [1]


# ------------------------------------------------------------------ API fallback

def test_api_heuristic_fallback_cites_no_sources():
    for title in ["VPN tunnel down", "postgres connection pool exhausted", "DNS NXDOMAIN", "account lockout password", "random"]:
        res = generate_fallback_analysis(TicketInput(id=1, title=title, description="details here", category="Other"))
        assert res.relevantArticleIds == []
        assert res.engine == "heuristic_fallback"


# ------------------------------------------------------------------ seed loader

def test_load_seed_postgres_is_non_destructive():
    from load_seed import load_seed_postgres

    next_id = {"kb": 100, "t": 500}

    def handler(sql, params):
        if sql.startswith("SELECT id FROM kb_articles WHERE external_id"):
            return [(77,)] if params[0] == "seed-kb-1" else []  # article 1 already loaded once
        if sql.startswith("INSERT INTO kb_articles"):
            next_id["kb"] += 1
            return [(next_id["kb"],)]
        if sql.startswith("SELECT COUNT(*) FROM tickets"):
            return [(0,)]
        return []

    conn = FakeConnection(handler)
    result = load_seed_postgres(None, ROOT / "data/seed/kb_articles.jsonl", ROOT / "data/seed/tickets.jsonl",
                                ROOT / "eval/golden_set.jsonl", conn=conn)

    assert result["kb_updated"] == 1 and result["kb_inserted"] == 39
    assert result["tickets_inserted"] == 300
    assert result["kb_id_map"][1] == 77
    assert conn.commits == 1 and not conn.closed  # caller-owned connection left open
    for sql, params in conn.executed:
        assert "ON CONFLICT (id)" not in sql
        if sql.startswith("INSERT INTO tickets"):
            assert "(title, description" in sql  # id is never supplied
            assert params[-2] == "seed" and str(params[-1]).startswith("seed-")
        if sql.startswith("UPDATE kb_articles"):
            assert params[-1] == 77  # only the already-loaded seed article is updated
    # categories are mapped to web-app labels
    kb_inserts = conn.sql_matching("INSERT INTO kb_articles")
    assert {p[2] for _, p in kb_inserts} <= {"Network", "Email & Communication", "VPN & Access", "Hardware",
                                             "Software Installation", "Account & Password", "Database", "Performance"}


def test_load_seed_postgres_rolls_back_on_golden_leak():
    from load_seed import load_seed_postgres

    def handler(sql, params):
        if sql.startswith("INSERT INTO kb_articles"):
            return [(1,)]
        if sql.startswith("SELECT COUNT(*) FROM tickets"):
            return [(2,)]
        return []

    conn = FakeConnection(handler)
    with pytest.raises(ValueError, match="golden-set"):
        load_seed_postgres(None, ROOT / "data/seed/kb_articles.jsonl", ROOT / "data/seed/tickets.jsonl",
                           ROOT / "eval/golden_set.jsonl", conn=conn)
    assert conn.rollbacks == 1 and conn.commits == 0
