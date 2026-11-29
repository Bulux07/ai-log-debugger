"""Shared test setup. Pytest runs this file before it imports any test file.

Three jobs:
  1. Force safe fake keys, so tests never use (or need) your real ones.
  2. Point the app at the TEST database, never the real one.
  3. Provide fixtures: a migrated database, a fake Gemini, and an API client.
"""
import os
from pathlib import Path

# ---- 1. Fake keys (assigned, not setdefault: your real .env values must lose) ----
os.environ["GEMINI_API_KEY"] = "test-gemini-key"
os.environ["API_KEY"] = "test-api-key"
os.environ["GEMINI_MODEL"] = "test-model"
os.environ["MAX_LOG_CHARS"] = "100000"

# ---- 2. Test database ----
# Loading .env makes TEST_DATABASE_URL available on your laptop. It never
# overrides values that are already set. In GitHub Actions there is no .env;
# the workflow sets TEST_DATABASE_URL directly.
from dotenv import load_dotenv  # noqa: E402

load_dotenv()

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
if TEST_DATABASE_URL:
    # db.py and the Alembic migration both read DATABASE_URL, so now they use the test DB.
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


# ---- 3. Fixtures ----


@pytest.fixture(scope="session")
def migrated_db():
    """Once per test run: check we are on the test database, then build the tables."""
    from db import engine

    name = engine.url.database or ""
    # Safety guard: refuse to touch anything that isn't clearly a test database.
    assert name.endswith("_test"), (
        f"Refusing to run: database is '{name}', not a *_test database. "
        "Set TEST_DATABASE_URL in .env."
    )

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")  # also tests that the migration works
    return engine


@pytest.fixture
def clean_db(migrated_db):
    """Before each test: empty both tables so tests can't affect each other."""
    with migrated_db.begin() as conn:
        conn.execute(
            text("TRUNCATE analyses, error_events RESTART IDENTITY CASCADE")
        )
    return migrated_db


@pytest.fixture
def client(clean_db):
    """A pretend HTTP client that calls the app directly, no server needed."""
    import api

    return TestClient(api.app)


@pytest.fixture
def auth_headers():
    return {"X-API-Key": os.environ["API_KEY"]}


@pytest.fixture
def gemini(monkeypatch):
    """Replace the real Gemini call with a fake. Change .summary or .error per test."""
    import api

    class FakeGemini:
        summary = "Fake summary: the database refused connections."
        error = None  # set to a string to make the fake fail
        calls = 0

    fake = FakeGemini()

    def fake_analyze_text(raw_text):
        fake.calls += 1
        if fake.error:
            raise RuntimeError(fake.error)
        return fake.summary

    # api.py does `from analyzer import analyze_text`, so patch the name inside api.
    monkeypatch.setattr(api, "analyze_text", fake_analyze_text)
    return fake