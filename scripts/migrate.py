"""
SQL migration runner for Neon PostgreSQL.

Applies files from db/migrations/ in filename order and records each one in a
`schema_migrations` table. Dry-run by default: nothing is executed unless --apply
is passed.

Migrations 001 and 002 were applied by hand before this runner existed. They are
idempotent (IF NOT EXISTS everywhere), so applying them again is a no-op; use
--baseline 002 to record them as applied without executing them.

Usage:
    python scripts/migrate.py                    # list applied / pending (no changes)
    python scripts/migrate.py --baseline 002     # record 001..002 as applied (no SQL run)
    python scripts/migrate.py --apply            # apply all pending migrations
"""

import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ai-service"))

from app.db.connection import get_db_connection  # noqa: E402

MIGRATIONS_DIR = ROOT / "db" / "migrations"

TRACKING_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    filename TEXT PRIMARY KEY,
    checksum TEXT NOT NULL,
    applied_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
"""


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tracking_exists(cur) -> bool:
    cur.execute("SELECT to_regclass('public.schema_migrations') IS NOT NULL;")
    return bool(cur.fetchone()[0])


def applied_migrations(cur) -> dict:
    if not tracking_exists(cur):
        return {}
    cur.execute("SELECT filename, checksum FROM schema_migrations;")
    return dict(cur.fetchall())


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply SQL migrations to PostgreSQL.")
    parser.add_argument("--apply", action="store_true", help="Execute pending migrations.")
    parser.add_argument("--baseline", metavar="PREFIX", help="Record migrations up to PREFIX (e.g. 002) as applied without running them.")
    args = parser.parse_args()

    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    conn = get_db_connection()
    if conn is None:
        print("Could not connect to PostgreSQL. Check DATABASE_URL.", file=sys.stderr)
        return 1

    try:
        with conn.cursor() as cur:
            done = applied_migrations(cur)

        for f in files:
            if f.name in done and done[f.name] != checksum(f):
                print(f"WARNING: {f.name} changed after it was applied (checksum mismatch).")

        pending = [f for f in files if f.name not in done]
        print("Applied:", ", ".join(sorted(done)) or "(none)")
        print("Pending:", ", ".join(f.name for f in pending) or "(none)")

        if args.baseline:
            to_mark = [f for f in pending if f.name[: len(args.baseline)] <= args.baseline]
            with conn.cursor() as cur:
                cur.execute(TRACKING_DDL)
                for f in to_mark:
                    cur.execute(
                        "INSERT INTO schema_migrations (filename, checksum) VALUES (%s, %s) ON CONFLICT DO NOTHING;",
                        (f.name, checksum(f)),
                    )
            conn.commit()
            print("Baselined:", ", ".join(f.name for f in to_mark) or "(none)")
            pending = [f for f in pending if f not in to_mark]

        if not args.apply:
            if pending:
                print("Dry run: re-run with --apply to execute pending migrations.")
            return 0

        for f in pending:
            print(f"Applying {f.name} ...")
            with conn.cursor() as cur:
                cur.execute(TRACKING_DDL)
                cur.execute(f.read_text(encoding="utf-8"))
                cur.execute(
                    "INSERT INTO schema_migrations (filename, checksum) VALUES (%s, %s);",
                    (f.name, checksum(f)),
                )
            conn.commit()  # one transaction per migration file
            print(f"  ok")
        return 0
    except Exception as e:
        conn.rollback()
        print(f"Migration failed and was rolled back: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
