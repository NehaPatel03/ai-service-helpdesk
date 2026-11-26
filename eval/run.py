"""
DigiPlus evaluation harness (Phase 4).

Compares four configurations on the held-out golden set:
  embeddings_only, hybrid, hybrid_rerank, full_agent

Usage (from the repository root):
  python eval/run.py --smoke                 # 10 fixed tickets, all configs (CI)
  python eval/run.py --all                   # all 60 golden tickets, all configs
  python eval/run.py --resume eval/results/<ts>.json   # continue after a quota stop
Options: --configs hybrid,full_agent  --limit N  --rpm 10  --no-judge  --export-judgments 20

Outputs:
  eval/results/<timestamp>.json      raw per-item results (written after every item)
  eval/results/<timestamp>.md        report for this run
  eval/results/<timestamp>_judgments.csv   sample of judgments for manual review
  EVAL_RESULTS.md                    updated only by a complete --all run (or --update-report)
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # settings read .env.local from the working directory
sys.path.insert(0, str(ROOT / "ai-service"))
sys.path.insert(0, str(ROOT / "eval"))

from app.config import settings  # noqa: E402
from app.db.connection import get_db_connection  # noqa: E402
from app.llm import get_genai_client, set_client_override  # noqa: E402

from harness.dataset import check_no_leakage, corpus_stats, load_golden, map_expected_articles, smoke_subset  # noqa: E402
from harness.metered_client import ThrottledClient  # noqa: E402
from harness.metrics import summarize_all  # noqa: E402
from harness.report import export_judgments_csv, render_markdown  # noqa: E402
from harness.runner import CONFIGS, TOP_K, QuotaStop, evaluate_item, is_degraded  # noqa: E402

GOLDEN_PATH = ROOT / "eval" / "golden_set.jsonl"
RESULTS_DIR = ROOT / "eval" / "results"
KB_SOURCE = "seed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _save(doc: dict, path: Path, attempts: int = 10) -> None:
    """Atomic write. On Windows the target can be briefly locked (antivirus, indexer,
    an editor preview), so the replace is retried before giving up."""
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
    for attempt in range(attempts):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.5 * (attempt + 1))


def golden_review_status(path: Path) -> str:
    """'original' for the v1 set (no meta file), else 'reviewed' / 'unreviewed' from <name>.meta.json."""
    meta = path.with_suffix(".meta.json")
    if not meta.exists():
        return "original"
    return "reviewed" if json.loads(meta.read_text(encoding="utf-8")).get("reviewed") is True else "unreviewed"


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run the DigiPlus evaluation harness.")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--all", action="store_true", help="Evaluate all golden tickets.")
    mode.add_argument("--smoke", action="store_true", help="Evaluate a fixed 10-ticket subset.")
    p.add_argument("--resume", type=Path, help="Continue an interrupted run from its results JSON.")
    p.add_argument("--configs", default=",".join(CONFIGS), help="Comma-separated configs to run.")
    p.add_argument("--limit", type=int, help="Evaluate only the first N tickets of the selected set.")
    p.add_argument("--rpm", type=float, default=10, help="Max Gemini generate requests per minute.")
    p.add_argument("--embed-rpm", type=float, default=90, help="Max embedding requests per minute.")
    p.add_argument("--no-judge", action="store_true", help="Skip LLM-as-judge (retrieval/operational metrics only).")
    p.add_argument("--judge-model", default=os.getenv("EVAL_JUDGE_MODEL") or None, help="Judge model (default: GEMINI_MODEL).")
    p.add_argument("--export-judgments", type=int, default=20, help="Rows in the manual-review CSV.")
    p.add_argument("--update-report", action="store_true", help="Write EVAL_RESULTS.md even for partial/smoke runs.")
    p.add_argument("--golden", type=Path, default=GOLDEN_PATH,
                   help="Golden set JSONL (default eval/golden_set.jsonl; harder set: eval/golden_set_v2.jsonl).")
    p.add_argument("--allow-unreviewed", action="store_true",
                   help="Use a golden set whose .meta.json is not marked reviewed (results are flagged).")
    args = p.parse_args(argv)
    if not (args.all or args.smoke or args.resume):
        p.error("one of --all, --smoke or --resume is required")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    if not settings.GEMINI_API_KEY:
        print("GEMINI_API_KEY is not set; the evaluation needs live Gemini access.", file=sys.stderr)
        return 1

    # Evaluation settings: seed corpus only, a single model (no silent fallbacks).
    settings.KB_SOURCE_FILTER = KB_SOURCE
    settings.GEMINI_FALLBACK_MODELS = ""
    answer_model = settings.GEMINI_MODEL
    judge_model = args.judge_model or settings.GEMINI_MODEL

    if args.resume:
        results_path = args.resume.resolve()
        doc = json.loads(results_path.read_text(encoding="utf-8"))
        configs = doc["configs"]
        ticket_ids = doc["ticket_ids"]
        print(f"Resuming {results_path} ({sum(1 for r in doc['records'] if r.get('completed'))} items done)")
    else:
        configs = [c.strip() for c in args.configs.split(",") if c.strip()]
        unknown = [c for c in configs if c not in CONFIGS]
        if unknown:
            print(f"Unknown configs: {unknown}. Choose from {list(CONFIGS)}", file=sys.stderr)
            return 1
        doc = None

    golden_path = (ROOT / doc["run"]["golden_set"]) if doc and doc["run"].get("golden_set") else args.golden.resolve()
    review_status = golden_review_status(golden_path)
    if review_status == "unreviewed" and not args.allow_unreviewed:
        print(f"{golden_path.name} has not been reviewed (see {golden_path.with_suffix('.meta.json').name}). "
              "Review it and set \"reviewed\": true, or pass --allow-unreviewed.", file=sys.stderr)
        return 1
    golden = load_golden(golden_path)
    by_id = {g.ticket_id: g for g in golden}

    conn = get_db_connection()
    if conn is None:
        print("Could not connect to PostgreSQL (DATABASE_URL).", file=sys.stderr)
        return 1
    try:
        check_no_leakage(conn, golden)
        expected_map = map_expected_articles(conn, golden)
        stats = corpus_stats(conn, KB_SOURCE)
    finally:
        conn.close()

    if doc is None:
        selected = smoke_subset(golden) if args.smoke else golden
        if args.limit:
            selected = selected[: args.limit]
        ticket_ids = [g.ticket_id for g in selected]
        started = _now()
        results_path = RESULTS_DIR / f"{started.replace(':', '').replace('+0000', 'Z')}.json"
        doc = {
            "run": {
                "mode": "smoke" if args.smoke else "all" if not args.limit else "partial",
                "started_at": started,
                "finished_at": None,
                "answer_model": answer_model,
                "judge_model": judge_model if not args.no_judge else None,
                "embed_model": settings.EMBED_MODEL,
                "embed_dim": settings.EMBED_DIM,
                "kb_source": KB_SOURCE,
                "top_k": TOP_K,
                "rpm": args.rpm,
                "judge": not args.no_judge,
                "golden_set": str(golden_path.relative_to(ROOT)).replace("\\", "/"),
                "golden_review_status": review_status,
            },
            "dataset": {"golden_total": len(golden), "tickets_evaluated": len(ticket_ids), **stats},
            "configs": configs,
            "config_labels": {c: CONFIGS[c]["label"] for c in configs},
            "ticket_ids": ticket_ids,
            "golden_lookup": {str(g.ticket_id): {"title": g.title, "reference_resolution": g.reference_resolution}
                              for g in golden if g.ticket_id in ticket_ids},
            "records": [],
        }
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        _save(doc, results_path)

    client = ThrottledClient(get_genai_client(), generate_rpm=args.rpm, embed_rpm=args.embed_rpm)
    set_client_override(client)
    judge_enabled = doc["run"]["judge"]

    # Keep only cleanly completed items; failed or degraded ones are retried.
    doc["records"] = [r for r in doc["records"] if r.get("completed") and not is_degraded(r)]
    done = {(r["ticket_id"], r["config"]) for r in doc["records"]}
    total = len(ticket_ids) * len(configs)
    print(f"Evaluating {len(ticket_ids)} tickets x {len(configs)} configs -> {results_path}")

    try:
        for tid in ticket_ids:
            g = by_id[tid]
            for config in configs:
                if (tid, config) in done:
                    continue
                try:
                    record = evaluate_item(client, answer_model, judge_model, g, config,
                                           expected_map[g.expected_kb_article_id], judge=judge_enabled)
                except QuotaStop:
                    raise
                except Exception as e:  # unexpected error: keep it visible, don't score it
                    record = {"ticket_id": tid, "config": config, "completed": False, "error": f"{type(e).__name__}: {e}"[:500]}
                doc["records"].append(record)
                _save(doc, results_path)
                n_done = sum(1 for r in doc["records"] if r.get("completed"))
                verdict = (record.get("judge") or {}).get("verdict", "-")
                print(f"  [{n_done}/{total}] ticket {tid} {config}: hit_rank={record.get('hit_rank')} "
                      f"schema_valid={record.get('schema_valid')} verdict={verdict}"
                      + (f" ERROR {record['error']}" if not record.get("completed") else ""))
    except QuotaStop as e:
        _save(doc, results_path)
        print(f"\nStopped: Gemini quota exhausted ({str(e)[:160]}).", file=sys.stderr)
        print(f"Progress saved. Resume later with:\n  python eval/run.py --resume {results_path.relative_to(ROOT)}", file=sys.stderr)
        return 2
    finally:
        set_client_override(None)

    complete = all((tid, c) in {(r["ticket_id"], r["config"]) for r in doc["records"] if r.get("completed")}
                   for tid in ticket_ids for c in configs)
    doc["run"]["finished_at"] = _now()
    doc["summary"] = summarize_all(doc["records"], configs)
    _save(doc, results_path)

    rel = str(results_path.relative_to(ROOT)).replace("\\", "/")
    report = render_markdown(doc, rel)
    results_path.with_suffix(".md").write_text(report, encoding="utf-8")
    publishable = doc["run"].get("golden_review_status", "original") != "unreviewed"
    if publishable and ((doc["run"]["mode"] == "all" and complete) or args.update_report):
        (ROOT / "EVAL_RESULTS.md").write_text(report, encoding="utf-8")
        print("Updated EVAL_RESULTS.md")
    if judge_enabled and args.export_judgments > 0:
        csv_path = results_path.with_name(results_path.stem + "_judgments.csv")
        n = export_judgments_csv(doc, csv_path, args.export_judgments)
        print(f"Exported {n} judgments to {csv_path.relative_to(ROOT)}")

    print("\n" + report)
    return 0 if complete else 3


if __name__ == "__main__":
    sys.exit(main())
