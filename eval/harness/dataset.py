"""
Golden-set loading, seed-id -> database-id mapping, and leakage checks.

The golden set references KB articles by their seed ids (1..40). load_seed.py stores
those articles with external_id "seed-kb-<n>" and database-assigned ids, so every
expected id is mapped through external_id before scoring.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

SMOKE_SIZE = 10


@dataclass(frozen=True)
class GoldenTicket:
    ticket_id: int
    title: str
    description: str
    expected_kb_article_id: int  # seed id
    reference_resolution: str

    @property
    def query(self) -> str:
        return f"{self.title}\n{self.description}"


def load_golden(path: Path) -> List[GoldenTicket]:
    tickets: List[GoldenTicket] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            g = json.loads(line)
            tickets.append(GoldenTicket(
                ticket_id=int(g["ticket_id"]),
                title=g["title"],
                description=g["description"],
                expected_kb_article_id=int(g["expected_kb_article_id"]),
                reference_resolution=g["reference_resolution"],
            ))
    return sorted(tickets, key=lambda t: t.ticket_id)


def smoke_subset(tickets: List[GoldenTicket], size: int = SMOKE_SIZE) -> List[GoldenTicket]:
    """Deterministic, evenly spaced subset (every len/size-th ticket by id)."""
    if len(tickets) <= size:
        return list(tickets)
    step = len(tickets) / size
    return [tickets[int(i * step)] for i in range(size)]


def map_expected_articles(conn, tickets: List[GoldenTicket]) -> Dict[int, int]:
    """Returns {seed_article_id: db_article_id}. Raises if any expected article is missing."""
    seed_ids = sorted({t.expected_kb_article_id for t in tickets})
    ext_ids = [f"seed-kb-{i}" for i in seed_ids]
    with conn.cursor() as cur:
        cur.execute("SELECT external_id, id FROM kb_articles WHERE external_id = ANY(%s);", (ext_ids,))
        rows = cur.fetchall()
    mapping = {int(ext.split("-")[-1]): int(db_id) for ext, db_id in rows}
    missing = [i for i in seed_ids if i not in mapping]
    if missing:
        raise RuntimeError(f"Expected KB articles not found in database (run scripts/load_seed.py): seed ids {missing}")
    return mapping


def check_no_leakage(conn, tickets: List[GoldenTicket]) -> None:
    """Aborts if any golden ticket is present in the searchable tickets table."""
    ext_ids = [f"seed-{t.ticket_id}" for t in tickets]
    titles = [t.title.strip().lower() for t in tickets]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, title FROM tickets WHERE external_id = ANY(%s) OR lower(trim(title)) = ANY(%s) LIMIT 5;",
            (ext_ids, titles),
        )
        leaked = cur.fetchall()
    if leaked:
        raise RuntimeError(f"Golden-set leakage: {len(leaked)}+ golden tickets found in tickets table, e.g. {leaked[:3]}")


def corpus_stats(conn, kb_source: Optional[str]) -> Dict[str, int]:
    with conn.cursor() as cur:
        if kb_source:
            cur.execute("SELECT COUNT(*) FROM kb_articles WHERE source = %s;", (kb_source,))
        else:
            cur.execute("SELECT COUNT(*) FROM kb_articles;")
        kb = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*), COUNT(embedding) FROM tickets;")
        tickets, embedded = cur.fetchone()
    return {"kb_articles_searchable": int(kb), "tickets_searchable": int(tickets), "tickets_embedded": int(embedded)}
