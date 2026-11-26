"""Offline tests for the Phase 4 evaluation harness (eval/harness, eval/run.py)."""

import csv
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.agent.schemas import AgentExecutionTrace, Analysis, ToolCallRecord
from app.rag.retriever import CandidateChunk
from harness import runner
from harness.dataset import GoldenTicket, check_no_leakage, load_golden, map_expected_articles, smoke_subset
from harness.llm_steps import generate_answer, judge_answer
from harness.metered_client import QuotaExhaustedError, RateLimiter, ThrottledClient, metered, reset_quota_state
from harness.metrics import hit_rank, reciprocal_rank, summarize
from harness.report import export_judgments_csv, render_markdown

from fakes import FakeConnection

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = GoldenTicket(1001, "VPN drops", "GlobalProtect disconnects hourly", 17, "Raise gateway idle timeout")


@pytest.fixture(autouse=True)
def _reset_quota():
    reset_quota_state()
    yield
    reset_quota_state()


def _resp(text="", tin=10, tout=4):
    return MagicMock(text=text, usage_metadata=MagicMock(prompt_token_count=tin, candidates_token_count=tout))


def _analysis_json(**kw):
    d = {"root_cause": "idle timeout", "confidence": "high", "suggested_steps": ["1. Raise timeout", "Verify"],
         "related_ticket_ids": [], "kb_sources": [17]}
    d.update(kw)
    return json.dumps(d)


# ------------------------------------------------------------------ metrics

def test_hit_rank_dedupes_articles_and_respects_k():
    assert hit_rank([3, 3, 9, 4], 4) == 3  # duplicate chunk of article 3 does not consume a rank
    assert hit_rank([1, 2, 3, 4, 5, 6], 6, k=5) is None
    assert reciprocal_rank(2) == 0.5 and reciprocal_rank(None) == 0.0


def test_summarize_computes_rates_from_records():
    def rec(rank, verdict, unsupported, valid=True, fallback=False, cited=(17,)):
        return {"config": "c", "completed": True, "hit_rank": rank, "expected_db_article_id": 17, "cited_kb_ids": list(cited),
                "schema_valid": valid, "used_fallback": fallback, "grounding_valid": True, "latency_ms": 1000,
                "tokens_in": 100, "tokens_out": 20, "llm_calls": 2,
                "judge": {"verdict": verdict, "steps_total": 4, "steps_unsupported": unsupported}}

    records = [rec(1, "correct", 0), rec(2, "partially_correct", 1), rec(None, "wrong", 4, valid=False, fallback=True, cited=()),
               {"config": "c", "completed": False}]
    s = summarize(records)
    assert s["n"] == 3
    assert s["recall_at_5"] == pytest.approx(2 / 3)
    assert s["mrr"] == pytest.approx((1 + 0.5 + 0) / 3)
    assert s["correct_rate"] == pytest.approx(1 / 3)
    assert s["hallucination_rate"] == pytest.approx(5 / 12)
    assert s["schema_valid_rate"] == pytest.approx(2 / 3)
    assert s["citation_accuracy"] == pytest.approx(2 / 3)
    assert s["fallback_count"] == 1


# ------------------------------------------------------------------ dataset

def test_golden_set_and_smoke_subset():
    golden = load_golden(ROOT / "eval" / "golden_set.jsonl")
    assert len(golden) == 60
    smoke = smoke_subset(golden)
    assert len(smoke) == 10 and len({g.ticket_id for g in smoke}) == 10
    assert smoke == smoke_subset(golden)  # deterministic
    assert smoke[0].ticket_id == 1001 and smoke[1].ticket_id == 1007


def test_map_expected_articles_and_missing():
    conn = FakeConnection(lambda sql, p: [("seed-kb-17", 98)])
    assert map_expected_articles(conn, [GOLDEN]) == {17: 98}
    with pytest.raises(RuntimeError, match="not found"):
        map_expected_articles(FakeConnection(lambda sql, p: []), [GOLDEN])


def test_leakage_check_aborts():
    check_no_leakage(FakeConnection(lambda sql, p: []), [GOLDEN])
    with pytest.raises(RuntimeError, match="leakage"):
        check_no_leakage(FakeConnection(lambda sql, p: [(5, "VPN drops")]), [GOLDEN])


# ------------------------------------------------------------------ throttled client

def test_rate_limiter_paces_requests():
    t = {"now": 0.0}
    sleeps = []
    limiter = RateLimiter(60, clock=lambda: t["now"], sleep=sleeps.append)  # 1 request / second
    assert limiter.acquire() == 0
    assert limiter.acquire() == pytest.approx(1.0)
    assert limiter.acquire(3) == pytest.approx(2.0)  # starts after the previous slot


def test_throttled_client_meters_and_waits_out_429():
    inner = MagicMock()
    inner.models.generate_content.side_effect = [RuntimeError("429 RESOURCE_EXHAUSTED retry in 3s"), _resp("{}", 50, 7)]
    sleeps = []
    client = ThrottledClient(inner, generate_rpm=0, embed_rpm=0, sleep=sleeps.append)
    with metered() as meter:
        client.models.generate_content(model="m", contents="x")
    assert sleeps == [5.0]
    assert meter.generate_calls == 1 and meter.tokens_in == 50 and meter.tokens_out == 7
    assert meter.wait_seconds == 5.0 and meter.models == {"m"}


def test_throttled_client_stops_after_quota_exhausted():
    inner = MagicMock()
    inner.models.generate_content.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED retry in 1s")
    client = ThrottledClient(inner, generate_rpm=0, embed_rpm=0, max_rate_limit_waits=2, sleep=lambda s: None)
    with metered() as meter:
        with pytest.raises(QuotaExhaustedError):
            client.models.generate_content(model="m", contents="x")
    assert meter.quota_exhausted
    calls = inner.models.generate_content.call_count
    with pytest.raises(QuotaExhaustedError):
        client.models.generate_content(model="m", contents="y")
    assert inner.models.generate_content.call_count == calls  # no further API calls once exhausted


def test_throttled_client_retries_transient_503():
    inner = MagicMock()
    inner.models.generate_content.side_effect = [RuntimeError("503 UNAVAILABLE high demand"), _resp("{}")]
    sleeps = []
    client = ThrottledClient(inner, generate_rpm=0, embed_rpm=0, sleep=sleeps.append)
    with metered() as meter:
        client.models.generate_content(model="m", contents="x")
    assert sleeps == [5.0] and meter.errors == []


def test_swallowed_api_error_makes_item_degraded_not_scored():
    """Reranker falls back to RRF on a persistent error: the item must not be scored."""
    inner = MagicMock()
    # rerank call fails (non-transient), the answer call succeeds
    inner.models.generate_content.side_effect = [RuntimeError("400 INVALID_ARGUMENT"), _resp(_analysis_json())]
    client = ThrottledClient(inner, generate_rpm=0, embed_rpm=0, sleep=lambda s: None)

    def fake_retrieve(*args, **kwargs):
        try:  # what the reranker does: call Gemini, swallow the error, fall back
            client.models.generate_content(model="m", contents="rerank")
        except Exception:
            pass
        return [_chunk(17)]

    with patch("harness.runner.retrieve_relevant_chunks", side_effect=fake_retrieve):
        with pytest.raises(runner.DegradedResult, match="INVALID_ARGUMENT"):
            runner.evaluate_item(client, "m", "j", GOLDEN, "hybrid_rerank", 17)


def test_is_degraded_detects_fallback_methods():
    assert runner.is_degraded({"retrieval_methods": ["hybrid_rrf_fallback"]})
    assert not runner.is_degraded({"retrieval_methods": ["gemini_rerank", "rrf_fill"]})


def test_throttled_client_caches_identical_embeddings():
    inner = MagicMock()
    client = ThrottledClient(inner, generate_rpm=0, embed_rpm=0)
    cfg = MagicMock(output_dimensionality=768)
    with metered() as meter:
        client.models.embed_content(model="e", contents="vpn", config=cfg)
        client.models.embed_content(model="e", contents="vpn", config=cfg)
    assert inner.models.embed_content.call_count == 1 and meter.embed_requests == 1


# ------------------------------------------------------------------ generation & judge

def test_generate_answer_retries_once_on_invalid_schema():
    client = MagicMock()
    client.models.generate_content.side_effect = [_resp(_analysis_json(confidence="extreme")), _resp(_analysis_json())]
    out = generate_answer(client, "m", "t", "d", [])
    assert out.schema_valid and out.schema_retried and out.analysis.kb_sources == [17]
    assert client.models.generate_content.call_args.kwargs["config"].temperature == 0.0


def test_generate_answer_reports_failure():
    client = MagicMock()
    client.models.generate_content.return_value = _resp("not json")
    out = generate_answer(client, "m", "t", "d", [])
    assert out.analysis is None and not out.schema_valid and "schema validation failed" in out.error


def test_judge_counts_missing_step_decisions_as_unsupported():
    client = MagicMock()
    client.models.generate_content.return_value = _resp(json.dumps(
        {"verdict": "partially_correct", "rationale": "close", "steps": [{"index": 1, "supported": True}]}))
    analysis = Analysis(root_cause="x", confidence="low", suggested_steps=["a", "b", "c"])
    res = judge_answer(client, "j", "t", "d", "ref", analysis, "evidence")
    assert res.verdict == "partially_correct"
    assert res.steps_total == 3 and res.steps_unsupported == 2 and res.unsupported_step_indexes == [2, 3]
    prompt = client.models.generate_content.call_args.kwargs["contents"]
    assert "REFERENCE RESOLUTION\nref" in prompt and "1. a" in prompt


def test_judge_invalid_output_is_an_error_not_a_verdict():
    client = MagicMock()
    client.models.generate_content.return_value = _resp('{"verdict": "great"}')
    res = judge_answer(client, "j", "t", "d", "ref", Analysis(root_cause="x", confidence="low"), "")
    assert res.verdict is None and res.error


# ------------------------------------------------------------------ runner

def _chunk(aid, cid=None):
    return CandidateChunk(chunk_id=cid or aid, article_id=aid, article_title=f"A{aid}", category="Network",
                          content=f"content {aid}", method="hybrid_rrf")


def test_evaluate_item_retrieval_config():
    client = ThrottledClient(MagicMock(), generate_rpm=0, embed_rpm=0)
    client.inner.models.generate_content.side_effect = [
        _resp(_analysis_json(kb_sources=[17, 99]), 100, 30),  # 99 was not retrieved
        _resp(json.dumps({"verdict": "correct", "rationale": "ok",
                          "steps": [{"index": 1, "supported": True}, {"index": 2, "supported": False}]}), 500, 40),
    ]
    clock = iter([0.0, 1.5])
    with patch("harness.runner.retrieve_relevant_chunks", return_value=[_chunk(5), _chunk(17), _chunk(17, 170)]) as mock_ret:
        rec = runner.evaluate_item(client, "m", "j", GOLDEN, "hybrid_rerank", 17, clock=lambda: next(clock))
    assert mock_ret.call_args.kwargs["mode"] == "hybrid" and mock_ret.call_args.kwargs["use_rerank"] is True
    assert rec["completed"] and rec["retrieved_article_ids"] == [5, 17] and rec["hit_rank"] == 2
    assert rec["cited_kb_ids"] == [17] and rec["grounding_valid"] is False
    assert rec["judge"]["verdict"] == "correct" and rec["judge"]["steps_unsupported"] == 1
    # tokens/latency are for the answer only; the judge call is excluded
    assert rec["tokens_in"] == 100 and rec["llm_calls"] == 1 and rec["latency_ms"] == 1500


def test_evaluate_item_agent_config_uses_tool_evidence_and_no_persistence():
    trace = AgentExecutionTrace(ticket_id=1001, steps_count=2, valid_schema=True, status="success")
    trace.tool_calls = [
        ToolCallRecord(step=1, tool_name="search_similar_tickets", args={}, result=[{"ticket_id": 8, "title": "T8", "resolution": "fixed"}]),
        ToolCallRecord(step=1, tool_name="search_kb", args={}, result=[{"article_id": 4, "content": "k4"}, {"article_id": 17, "content": "k17"}]),
    ]
    analysis = Analysis(root_cause="x", confidence="high", suggested_steps=["s"], kb_sources=[17])
    client = ThrottledClient(MagicMock(), generate_rpm=0, embed_rpm=0)
    with patch("harness.runner.run_incident_agent", return_value=(analysis, trace)) as mock_agent:
        rec = runner.evaluate_item(client, "m", "j", GOLDEN, "full_agent", 17, judge=False)
    assert mock_agent.call_args.kwargs["persist"] is False
    assert rec["retrieved_article_ids"] == [4, 17] and rec["hit_rank"] == 2
    assert "[ticket_id=8]" in rec["evidence"] and "[article_id=17] k17" in rec["evidence"]
    assert rec["judge"] is None and rec["schema_valid"] is True


def test_evaluate_item_agent_quota_error_stops_run():
    trace = AgentExecutionTrace(ticket_id=1001, status="api_error", used_fallback=True,
                                error="All model calls failed: Gemini kept rate-limiting after 6 waits: 429")
    client = ThrottledClient(MagicMock(), generate_rpm=0, embed_rpm=0)
    with patch("harness.runner.run_incident_agent", return_value=(Analysis(root_cause="x", confidence="low"), trace)):
        with pytest.raises(runner.QuotaStop):
            runner.evaluate_item(client, "m", "j", GOLDEN, "full_agent", 17)


# ------------------------------------------------------------------ report & CLI

def _doc():
    rec = {"ticket_id": 1001, "config": "hybrid", "completed": True, "hit_rank": 1, "expected_db_article_id": 17,
           "cited_kb_ids": [17], "schema_valid": True, "used_fallback": False, "grounding_valid": True,
           "latency_ms": 2000, "tokens_in": 300, "tokens_out": 60, "llm_calls": 1, "evidence": "ev",
           "analysis": {"root_cause": "rc", "suggested_steps": ["a", "b"]},
           "judge": {"verdict": "correct", "rationale": "r", "steps_total": 2, "steps_unsupported": 1, "unsupported_step_indexes": [2]}}
    return {
        "run": {"mode": "smoke", "started_at": "s", "finished_at": "f", "answer_model": "m", "judge_model": "j",
                "embed_model": "e", "embed_dim": 768, "kb_source": "seed", "top_k": 5},
        "dataset": {"golden_total": 60, "tickets_evaluated": 1, "kb_articles_searchable": 40, "tickets_searchable": 351},
        "configs": ["hybrid"], "config_labels": {"hybrid": "Hybrid"},
        "golden_lookup": {"1001": {"title": "VPN drops", "reference_resolution": "ref"}},
        "records": [rec, {"ticket_id": 1002, "config": "hybrid", "completed": False, "error": "boom"}],
    }


def test_render_markdown_uses_computed_values_only():
    md = render_markdown(_doc(), "eval/results/x.json")
    assert "| Hybrid | 1 | 100.0% | 1.000 | 100.0% | 0.0% | 0.0% | 50.0% | 100.0% | 2.00 | 300 / 60 |" in md
    assert "not scored: 1" in md and "`smoke` run" in md


def test_export_judgments_csv(tmp_path):
    path = tmp_path / "j.csv"
    assert export_judgments_csv(_doc(), path, n=20) == 1
    rows = list(csv.reader(open(path, encoding="utf-8")))
    assert rows[0][-2:] == ["human_verdict", "human_notes"]
    assert rows[1][0] == "1001" and rows[1][6] == "correct" and rows[1][8] == "2"


def test_cli_requires_a_mode():
    import run as eval_run

    with pytest.raises(SystemExit):
        eval_run.parse_args([])
    assert eval_run.parse_args(["--smoke"]).smoke
