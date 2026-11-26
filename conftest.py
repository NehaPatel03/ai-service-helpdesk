"""
Root pytest configuration.

By default the test suite is fully offline: it must never write to the shared Neon
database or spend Gemini quota. Environment variables override values from
`.env.local` (pydantic-settings gives env vars precedence over dotenv files), so we
point DATABASE_URL at a closed local port and clear GEMINI_API_KEY *before* any
`app.*` module is imported.

Set RUN_INTEGRATION=1 to run against the real DATABASE_URL / GEMINI_API_KEY and to
enable tests marked `@pytest.mark.integration`.
"""

import os

import pytest

RUN_INTEGRATION = os.getenv("RUN_INTEGRATION") == "1"

if not RUN_INTEGRATION:
    os.environ["DATABASE_URL"] = "postgresql://offline:offline@127.0.0.1:1/offline_tests"
    os.environ["GEMINI_API_KEY"] = ""

# One app instance is shared by the whole session; per-client limits are tested separately
# (tests/test_production.py) with their own app, so keep the shared app's limits out of the way.
for _limit in ("RATE_LIMIT_ANALYZE_PER_MIN", "RATE_LIMIT_SEARCH_PER_MIN", "RATE_LIMIT_FEEDBACK_PER_MIN"):
    os.environ.setdefault(_limit, "10000")
os.environ.setdefault("ADMIN_TOKEN", "")


def pytest_collection_modifyitems(config, items):
    if RUN_INTEGRATION:
        return
    skip_integration = pytest.mark.skip(reason="integration test: set RUN_INTEGRATION=1 to run against live Neon/Gemini")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)
