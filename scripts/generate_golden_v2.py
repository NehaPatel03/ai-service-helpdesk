"""
Generates a harder held-out golden set (eval/golden_set_v2.jsonl) by rewriting each v1
golden ticket as a realistic end-user report with Gemini.

Why: v1 golden tickets reuse the distinctive vocabulary of their KB article titles
(error strings, product names), so every retrieval configuration scores ~100% and the
evaluation cannot tell them apart. v2 keeps the same expected KB article and reference
resolution but describes symptoms in plain language, with banned terms enforced in code.

Every 4th ticket is "underspecified": vaguer, missing details, so several articles in
the same category are plausible.

The output is a DRAFT. eval/golden_set_v2.meta.json is written with "reviewed": false;
eval/run.py refuses to use v2 until a human has reviewed eval/golden_v2_review.csv and
set "reviewed": true.

Usage (repo root):  python scripts/generate_golden_v2.py [--rpm 10] [--limit N]
"""

import argparse
import csv
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / "ai-service"))
sys.path.insert(0, str(ROOT / "eval"))

GOLDEN_V1 = ROOT / "eval" / "golden_set.jsonl"
GOLDEN_V2 = ROOT / "eval" / "golden_set_v2.jsonl"
META_V2 = ROOT / "eval" / "golden_set_v2.meta.json"
PARTIAL_V2 = ROOT / "eval" / "golden_set_v2.partial.jsonl"
REVIEW_CSV = ROOT / "eval" / "golden_v2_review.csv"
KB_PATH = ROOT / "data" / "seed" / "kb_articles.jsonl"
TICKETS_PATH = ROOT / "data" / "seed" / "tickets.jsonl"
PROMPT_PATH = ROOT / "eval" / "prompts" / "rewrite_golden.txt"

V2_ID_OFFSET = 1000          # v1 1001..1060 -> v2 2001..2060
MAX_ATTEMPTS = 3
MAX_JACCARD = 0.5            # vs. any indexed ticket and vs. the original golden ticket
UNDERSPECIFIED_EVERY = 4

# Everyday words an employee would naturally use even if they appear in a KB title.
EVERYDAY_WORDS: Set[str] = {
    "email", "emails", "mail", "printer", "printers", "print", "printing", "password", "passwords",
    "account", "accounts", "login", "log", "vpn", "wifi", "wi-fi", "internet", "network", "laptop",
    "laptops", "computer", "computers", "phone", "phones", "slow", "error", "errors", "server",
    "servers", "app", "apps", "application", "applications", "file", "files", "label", "labels",
    "invoice", "invoices", "screen", "website", "web", "page", "pages", "meeting", "meetings",
    "calendar", "keyboard", "mouse", "monitor", "camera", "audio", "video", "call", "calls",
    "install", "installing", "installation", "update", "updates", "software", "database",
    "connection", "connect", "connecting", "access", "user", "users", "shared", "drive", "drives",
    "remote", "office", "home",
    # common symptom words a user would naturally use
    "drop", "drops", "dropping", "dropped", "crash", "crashes", "crashing", "freeze", "freezes", "freezing",
    "frozen", "fail", "fails", "failing", "failed", "failure", "failures", "stuck", "offline", "slowness",
    "down", "outage", "lost", "loss", "blocked", "locked", "missing", "broken", "issue", "issues",
    "problem", "problems", "intermittent", "high",
    "and", "the", "for", "with", "from", "after", "not", "on", "in",
    "of", "to", "a", "an", "&", "/", "-",
}
STOPWORDS: Set[str] = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "is", "are", "was", "it",
    "my", "our", "we", "i", "me", "this", "that", "be", "at", "by", "from", "as", "but", "not",
    "can", "cannot", "can't", "when", "every", "all", "any", "have", "has", "had", "been", "keeps",
}

STYLES = [
    "a frustrated non-technical employee, short sentences",
    "a team lead reporting on behalf of their team, focused on business impact",
    "a polite new hire who is unsure what is wrong",
    "a busy manager writing from their phone, terse",
    "an office administrator describing exactly what they see on screen",
]
PERSONAS = ["an employee", "a team lead", "a new hire", "a manager", "an office administrator"]
UNDERSPECIFIED_STYLE = (
    "vague and incomplete: mention only one or two symptoms, leave out where or when it happens, "
    "and do not mention which system is involved if a non-technical person would not know"
)


def tokenize(text: str) -> List[str]:
    return re.findall(r"[a-z0-9][a-z0-9\-\.]*[a-z0-9]|[a-z0-9]", text.lower())


def content_tokens(text: str) -> Set[str]:
    return {t for t in tokenize(text) if t not in STOPWORDS and len(t) > 2}


def jaccard(a: str, b: str) -> float:
    ta, tb = content_tokens(a), content_tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def forbidden_terms(kb_title: str, original_title: str, original_description: str) -> Set[str]:
    """KB-title vocabulary (minus everyday words) plus technical tokens from the original ticket."""
    terms = {t for t in tokenize(kb_title) if t not in EVERYDAY_WORDS and t not in STOPWORDS and len(t) > 2}
    for token in re.findall(r"\S+", f"{original_title} {original_description}"):
        clean = token.strip(".,;:()'\"").lower()
        if not clean:
            continue
        has_digit = any(ch.isdigit() for ch in clean)
        technical = has_digit or "." in clean.strip(".") or "_" in clean or "\\" in clean or "/" in clean
        acronym = token.strip(".,;:()'\"").isupper() and len(clean) >= 3 and clean not in EVERYDAY_WORDS
        camel = re.search(r"[a-z][A-Z]", token) is not None
        if technical or acronym or camel:
            terms.add(clean)
    return terms


def find_violations(
    title: str,
    description: str,
    forbidden: Set[str],
    original_text: str,
    indexed_texts: List[str],
) -> List[str]:
    text = f"{title} {description}"
    words = set(tokenize(text))
    lowered = text.lower()
    issues = []
    hits = sorted(t for t in forbidden if t in words or (len(t) > 4 and t in lowered))
    if hits:
        issues.append(f"uses banned terms: {', '.join(hits)}")
    if not 5 <= len(title.split()) <= 12:
        issues.append(f"title has {len(title.split())} words (need 5-12)")
    if not 25 <= len(description.split()) <= 70:
        issues.append(f"description has {len(description.split())} words (need 25-70)")
    if re.search(r"\b\d{3,}\b|0x[0-9a-f]+|\b\d+\.\d+\.\d+", lowered):
        issues.append("contains codes, numbers or addresses")
    if jaccard(text, original_text) > MAX_JACCARD:
        issues.append("too similar to the original ticket")
    worst = max((jaccard(text, t) for t in indexed_texts), default=0.0)
    if worst > MAX_JACCARD:
        issues.append(f"too similar to an indexed ticket (jaccard {worst:.2f})")
    return issues


def _parse(text: str) -> Optional[Dict[str, str]]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict) and isinstance(data.get("title"), str) and isinstance(data.get("description"), str):
        return {"title": data["title"].strip(), "description": data["description"].strip()}
    return None


def rewrite_ticket(
    client: Any,
    model: str,
    golden: Dict[str, Any],
    kb_title: str,
    index: int,
    indexed_texts: List[str],
    prompt_template: str,
) -> Dict[str, Any]:
    from google.genai import types

    underspecified = index % UNDERSPECIFIED_EVERY == UNDERSPECIFIED_EVERY - 1
    style = UNDERSPECIFIED_STYLE if underspecified else STYLES[index % len(STYLES)]
    persona = PERSONAS[index % len(PERSONAS)]
    forbidden = forbidden_terms(kb_title, golden["title"], golden["description"])
    original_text = f"{golden['title']} {golden['description']}"
    config = types.GenerateContentConfig(temperature=0.7, response_mime_type="application/json")

    best: Optional[Tuple[Dict[str, str], List[str]]] = None
    feedback = ""
    attempts = 0
    for attempts in range(1, MAX_ATTEMPTS + 1):
        prompt = (prompt_template
                  .replace("{persona}", persona)
                  .replace("{title}", golden["title"])
                  .replace("{description}", golden["description"])
                  .replace("{reference_resolution}", golden["reference_resolution"])
                  .replace("{style}", style)
                  .replace("{forbidden}", ", ".join(sorted(forbidden)) or "(none)")
                  .replace("{feedback}", feedback))
        response = client.models.generate_content(model=model, contents=prompt, config=config)
        draft = _parse(getattr(response, "text", "") or "")
        if draft is None:
            feedback = "Your previous answer was not valid JSON with title and description.\n\n"
            continue
        issues = find_violations(draft["title"], draft["description"], forbidden, original_text, indexed_texts)
        if best is None or len(issues) < len(best[1]):
            best = (draft, issues)
        if not issues:
            break
        feedback = "Your previous draft broke these rules, fix them: " + "; ".join(issues) + "\n\n"

    if best is None:
        raise RuntimeError(f"No valid rewrite for ticket {golden['ticket_id']}")
    draft, issues = best
    return {
        "ticket_id": golden["ticket_id"] + V2_ID_OFFSET,
        "source_ticket_id": golden["ticket_id"],
        "title": draft["title"],
        "description": draft["description"],
        "expected_kb_article_id": golden["expected_kb_article_id"],
        "reference_resolution": golden["reference_resolution"],
        "difficulty": "underspecified" if underspecified else "rewritten",
        "needs_review": bool(issues),
        "violations": issues,
        "attempts": attempts,
    }


def write_review_csv(rows: List[Dict[str, Any]], v1: Dict[int, Dict[str, Any]], kb: Dict[int, Dict[str, Any]], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["v2_ticket_id", "difficulty", "needs_review", "violations", "kb_article_title",
                    "original_title", "original_description", "v2_title", "v2_description",
                    "reference_resolution", "reviewer_ok (y/n)", "reviewer_notes"])
        for r in rows:
            o = v1[r["source_ticket_id"]]
            w.writerow([r["ticket_id"], r["difficulty"], "yes" if r["needs_review"] else "", "; ".join(r["violations"]),
                        kb[r["expected_kb_article_id"]]["title"], o["title"], o["description"],
                        r["title"], r["description"], r["reference_resolution"], "", ""])


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate the harder golden set v2 (draft for human review).")
    parser.add_argument("--rpm", type=float, default=10)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)

    from app.config import settings
    from app.llm import get_genai_client
    from harness.metered_client import ThrottledClient

    inner = get_genai_client()
    if inner is None:
        print("GEMINI_API_KEY is not set.", file=sys.stderr)
        return 1
    client = ThrottledClient(inner, generate_rpm=args.rpm)

    v1 = _read_jsonl(GOLDEN_V1)
    kb = {a["id"]: a for a in _read_jsonl(KB_PATH)}
    indexed_texts = [f"{t['title']} {t['description']}" for t in _read_jsonl(TICKETS_PATH)]
    template = PROMPT_PATH.read_text(encoding="utf-8")
    selected = v1[: args.limit] if args.limit else v1

    # Progress is appended to a partial file after every ticket so an interrupted run resumes.
    done: Dict[int, Dict[str, Any]] = {}
    if PARTIAL_V2.exists():
        for r in _read_jsonl(PARTIAL_V2):
            done[r["source_ticket_id"]] = r
        print(f"Resuming: {len(done)} tickets already drafted in {PARTIAL_V2.relative_to(ROOT)}")

    rows: List[Dict[str, Any]] = []
    for i, g in enumerate(selected):
        if g["ticket_id"] in done:
            rows.append(done[g["ticket_id"]])
            continue
        row = rewrite_ticket(client, settings.GEMINI_MODEL, g, kb[g["expected_kb_article_id"]]["title"], i, indexed_texts, template)
        rows.append(row)
        with open(PARTIAL_V2, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        flag = " NEEDS REVIEW: " + "; ".join(row["violations"]) if row["needs_review"] else ""
        print(f"[{i + 1}/{len(selected)}] {row['ticket_id']} ({row['difficulty']}, {row['attempts']} attempt(s)): {row['title']}{flag}")

    with open(GOLDEN_V2, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({k: r[k] for k in ("ticket_id", "source_ticket_id", "title", "description",
                                                  "expected_kb_article_id", "reference_resolution", "difficulty")}) + "\n")
    write_review_csv(rows, {g["ticket_id"]: g for g in v1}, kb, REVIEW_CSV)
    META_V2.write_text(json.dumps({
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generator": "scripts/generate_golden_v2.py",
        "model": settings.GEMINI_MODEL,
        "prompt": "eval/prompts/rewrite_golden.txt",
        "tickets": len(rows),
        "underspecified": sum(r["difficulty"] == "underspecified" for r in rows),
        "flagged_for_review": [r["ticket_id"] for r in rows if r["needs_review"]],
        "reviewed": False,
        "reviewed_by": None,
        "notes": "Set reviewed=true only after checking eval/golden_v2_review.csv; eval/run.py refuses unreviewed v2.",
    }, indent=2) + "\n", encoding="utf-8")
    if not args.limit:
        PARTIAL_V2.unlink(missing_ok=True)
    print(f"\nWrote {GOLDEN_V2.relative_to(ROOT)}, {REVIEW_CSV.relative_to(ROOT)}, {META_V2.relative_to(ROOT)}")
    print(f"Flagged for review: {sum(r['needs_review'] for r in rows)} of {len(rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
