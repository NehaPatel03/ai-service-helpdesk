"""Retrieval and aggregate metrics. Pure functions over result records."""

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence

VERDICTS = ("correct", "partially_correct", "wrong")


def unique_in_order(ids: Iterable[int]) -> List[int]:
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def hit_rank(ranked_ids: Sequence[int], expected: int, k: int = 5) -> Optional[int]:
    """1-based rank of `expected` within the first k unique ids, else None."""
    for rank, i in enumerate(unique_in_order(ranked_ids)[:k], start=1):
        if i == expected:
            return rank
    return None


def recall_at_k(rank: Optional[int]) -> float:
    return 1.0 if rank is not None else 0.0


def reciprocal_rank(rank: Optional[int]) -> float:
    return 1.0 / rank if rank else 0.0


def _mean(values: List[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def _p95(values: List[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[idx]


def summarize(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregates records of ONE config. Only completed records are included."""
    done = [r for r in records if r.get("completed")]
    n = len(done)
    judged = [r for r in done if r.get("judge") and r["judge"].get("verdict") in VERDICTS]
    verdicts = [r["judge"]["verdict"] for r in judged]
    total_steps = sum(r["judge"]["steps_total"] for r in judged)
    unsupported = sum(r["judge"]["steps_unsupported"] for r in judged)

    def rate(pred) -> Optional[float]:
        return sum(1 for r in done if pred(r)) / n if n else None

    return {
        "n": n,
        "recall_at_5": _mean([recall_at_k(r["hit_rank"]) for r in done]),
        "mrr": _mean([reciprocal_rank(r["hit_rank"]) for r in done]),
        "citation_accuracy": rate(lambda r: r["expected_db_article_id"] in (r.get("cited_kb_ids") or [])),
        "judged": len(judged),
        "judge_errors": n - len(judged),
        "correct_rate": verdicts.count("correct") / len(judged) if judged else None,
        "partial_rate": verdicts.count("partially_correct") / len(judged) if judged else None,
        "wrong_rate": verdicts.count("wrong") / len(judged) if judged else None,
        "steps_total": total_steps,
        "steps_unsupported": unsupported,
        "hallucination_rate": unsupported / total_steps if total_steps else None,
        "schema_valid_rate": rate(lambda r: r.get("schema_valid") is True),
        "fallback_count": sum(1 for r in done if r.get("used_fallback")),
        "grounding_valid_rate": rate(lambda r: r.get("grounding_valid") is True),
        "avg_latency_ms": _mean([r["latency_ms"] for r in done]),
        "p95_latency_ms": _p95([r["latency_ms"] for r in done]),
        "avg_tokens_in": _mean([r["tokens_in"] for r in done]),
        "avg_tokens_out": _mean([r["tokens_out"] for r in done]),
        "avg_llm_calls": _mean([r["llm_calls"] for r in done]),
    }


def summarize_all(records: List[Dict[str, Any]], configs: List[str]) -> Dict[str, Dict[str, Any]]:
    return {c: summarize([r for r in records if r["config"] == c]) for c in configs}
