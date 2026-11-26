"""
Minimal psycopg2 stand-ins for offline unit tests.

FakeConnection records every SQL statement and parameters; results are served from a
handler function that inspects the SQL, so tests can assert on the queries that ran
without touching a real database.
"""

from typing import Any, Callable, List, Optional, Tuple


class FakeCursor:
    def __init__(self, conn: "FakeConnection"):
        self.conn = conn
        self._rows: List[Any] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.conn.executed.append((sql, params))
        result = self.conn.handler(sql, params) if self.conn.handler else None
        if isinstance(result, Exception):
            raise result
        self._rows = list(result or [])

    def fetchall(self) -> List[Any]:
        rows, self._rows = self._rows, []
        return rows

    def fetchone(self) -> Optional[Any]:
        return self._rows.pop(0) if self._rows else None

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        return None


class FakeConnection:
    def __init__(self, handler: Optional[Callable[[str, Any], Any]] = None):
        self.handler = handler
        self.executed: List[Tuple[str, Any]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self, cursor_factory=None) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True

    def sql_matching(self, needle: str) -> List[Tuple[str, Any]]:
        return [(s, p) for s, p in self.executed if needle in s]
