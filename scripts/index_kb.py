"""
CLI Script: Index knowledge-base chunks and ticket embeddings into Neon PostgreSQL + pgvector.

Usage:
    python scripts/index_kb.py                 # KB chunks + tickets missing an embedding
    python scripts/index_kb.py --skip-tickets  # KB chunks only
    python scripts/index_kb.py --reembed-tickets  # re-embed every ticket
"""

import argparse
import sys
from pathlib import Path

# Add ai-service to sys.path
sys.path.insert(0, str(Path(__file__).parent.parent / "ai-service"))

from app.db.connection import get_db_connection  # noqa: E402
from app.rag.indexer import index_all_articles, index_tickets  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Index KB articles and tickets into pgvector.")
    parser.add_argument("--batch-size", type=int, default=10, help="Embedding batch size.")
    parser.add_argument("--skip-kb", action="store_true", help="Do not re-index KB chunks.")
    parser.add_argument("--skip-tickets", action="store_true", help="Do not embed tickets.")
    parser.add_argument("--reembed-tickets", action="store_true", help="Re-embed all tickets, not only missing ones.")
    args = parser.parse_args()

    conn = get_db_connection()
    if conn is None:
        print("Error: Could not connect to PostgreSQL. Check DATABASE_URL in .env.local", file=sys.stderr)
        sys.exit(1)

    try:
        if not args.skip_kb:
            print("Indexing knowledge base chunks...")
            result = index_all_articles(conn=conn, batch_size=args.batch_size)
            print(f"  Articles indexed: {result['articles_indexed']}")
            print(f"  Chunks created:   {result['chunks_created']}")
            print(f"  Embedding dim:    {result['embed_dim']}")
            print(f"  Time elapsed:     {result['duration_seconds']}s")
        if not args.skip_tickets:
            print("Embedding tickets...")
            t = index_tickets(conn=conn, batch_size=max(args.batch_size, 20), only_missing=not args.reembed_tickets)
            print(f"  Tickets embedded: {t['tickets_indexed']}")
            print(f"  Time elapsed:     {t['duration_seconds']}s")
        print("Done.")
    except Exception as e:
        print(f"Indexing failed: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
