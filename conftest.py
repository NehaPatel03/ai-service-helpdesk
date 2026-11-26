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


def pytest_collection_modifyitems(config, items):
    if RUN_INTEGRATION:
        return
    skip_integration = pytest.mark.skip(reason="integration test: set RUN_INTEGRATION=1 to run against live Neon/Gemini")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)
