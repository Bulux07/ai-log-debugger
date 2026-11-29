from sqlalchemy import func, select

from db import SessionLocal
from models import Analysis, ErrorEvent


def count_rows(model):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model))

LOG = (
    "2026-11-25 10:01:05 ERROR connection refused by db\n"
    "2026-11-25 10:01:07 ERROR connection refused by db\n"
    "2026-11-25 10:01:09 ERROR connection refused by db\n"
    "2026-11-25 10:02:00 ERROR request timed out\n"
)


# ---------- health and the API key check ----------
# sends pretend requests to the API and checks what comes back,
# but it also checks what the API did.

def test_health_needs_no_key(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_analyze_without_key_is_401(client, gemini):
    response = client.post("/analyze", json={"log_text": LOG})
    assert response.status_code == 401


def test_analyze_with_wrong_key_is_401(client, gemini):
    response = client.post(
        "/analyze", json={"log_text": LOG}, headers={"X-API-Key": "wrong"}
    )
    assert response.status_code == 401
    assert gemini.calls == 0  # rejected before Gemini was ever called


# ---------- a successful analysis ----------


def test_analyze_returns_summary_and_saves_rows(client, auth_headers, gemini):
    response = client.post("/analyze", json={"log_text": LOG}, headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == gemini.summary
    assert body["input_chars"] == len(LOG)
    assert body["model"] == "test-model"
    assert gemini.calls == 1

    # Look inside the test database: was everything really saved?
    with SessionLocal() as db:
        analysis = db.get(Analysis, body["id"])
        assert analysis.status == "success"
        assert analysis.summary == gemini.summary
        assert len(analysis.error_events) == 2  # connection refused (x3) + timeout
        by_category = {e.category: e for e in analysis.error_events}
        assert by_category["connection"].repeat_count == 3
        assert by_category["timeout"].repeat_count == 1
        assert by_category["connection"].severity == "ERROR"


# ---------- requests that get rejected (nothing should be saved) ----------


def test_empty_log_is_400_and_not_saved(client, auth_headers, gemini):
    response = client.post(
        "/analyze", json={"log_text": "   \n  "}, headers=auth_headers
    )
    assert response.status_code == 400
    assert count_rows(Analysis) == 0
    assert gemini.calls == 0


def test_oversized_log_is_413_and_not_saved(client, auth_headers, gemini):
    too_big = "A" * 100_001  # one character over MAX_LOG_CHARS
    response = client.post("/analyze", json={"log_text": too_big}, headers=auth_headers)
    assert response.status_code == 413
    assert count_rows(Analysis) == 0
    assert gemini.calls == 0


def test_log_exactly_at_the_limit_is_accepted(client, auth_headers, gemini):
    at_limit = "A" * 100_000
    response = client.post("/analyze", json={"log_text": at_limit}, headers=auth_headers)
    assert response.status_code == 200


def test_missing_log_text_is_422(client, auth_headers, gemini):
    response = client.post("/analyze", json={}, headers=auth_headers)
    assert response.status_code == 422


# ---------- Gemini fails: the attempt is still recorded ----------


def test_gemini_failure_is_502_but_saved_as_failed(client, auth_headers, gemini):
    gemini.error = "Gemini API error 503: overloaded"

    response = client.post("/analyze", json={"log_text": LOG}, headers=auth_headers)

    assert response.status_code == 502
    assert "503" in response.json()["detail"]

    with SessionLocal() as db:
        analysis = db.scalars(select(Analysis)).one()  # exactly one row
        assert analysis.status == "failed"
        assert analysis.summary is None
        # Error extraction doesn't need Gemini, so the events were still saved.
        assert len(analysis.error_events) == 2


# ---------- file upload ----------


def test_file_upload_saves_the_filename(client, auth_headers, gemini):
    response = client.post(
        "/analyze/file",
        files={"file": ("app.log", LOG, "text/plain")},
        headers=auth_headers,
    )
    assert response.status_code == 200

    with SessionLocal() as db:
        analysis = db.get(Analysis, response.json()["id"])
        assert analysis.filename == "app.log"
        assert len(analysis.error_events) == 2


def test_file_upload_without_key_is_401(client, gemini):
    response = client.post(
        "/analyze/file", files={"file": ("app.log", LOG, "text/plain")}
    )
    assert response.status_code == 401
    assert count_rows(Analysis) == 0