"""Tests for the read endpoints: GET /analyses (list) and GET /analyses/{id} (detail).

These insert rows directly with add_analysis(), so each test controls exactly
what is in the database (including created_at, which the filters depend on).
"""
from datetime import datetime, timedelta, timezone

import pytest

from db import SessionLocal
from models import Analysis, ErrorEvent

DAY1 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def day(n):
    """DAY1 is day 1, so day(2) is the next day, and so on."""
    return DAY1 + timedelta(days=n - 1)


def add_analysis(status="success", created_at=None, filename=None, events=()):
    """Insert one analysis (and optional events) and return its id.

    events is a list of (category, repeat_count) pairs.
    """
    fields = {}
    if created_at is not None:  # otherwise the database fills in now()
        fields["created_at"] = created_at
    with SessionLocal() as db:
        analysis = Analysis(
            filename=filename,
            model="test-model",
            input_chars=10,
            status=status,
            latency_ms=5,
            summary="A summary" if status == "success" else None,
            error_events=[
                ErrorEvent(
                    severity="ERROR", category=cat, message=f"{cat} problem", repeat_count=n
                )
                for cat, n in events
            ],
            **fields,
        )
        db.add(analysis)
        db.commit()
        return analysis.id


def ids(response):
    return [item["id"] for item in response.json()["items"]]


# ---------- GET /analyses ----------


def test_list_without_key_is_401(client):
    assert client.get("/analyses").status_code == 401


def test_list_when_empty(client, auth_headers):
    response = client.get("/analyses", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"total": 0, "limit": 20, "offset": 0, "items": []}


def test_list_is_newest_first_by_created_at_not_by_id(client, auth_headers):
    first = add_analysis(created_at=day(1))   # id 1, oldest
    second = add_analysis(created_at=day(3))  # id 2, newest
    third = add_analysis(created_at=day(2))   # id 3, in the middle

    response = client.get("/analyses", headers=auth_headers)
    assert ids(response) == [second, third, first]


def test_list_equal_timestamps_fall_back_to_highest_id_first(client, auth_headers):
    a = add_analysis(created_at=day(1))
    b = add_analysis(created_at=day(1))
    response = client.get("/analyses", headers=auth_headers)
    assert ids(response) == [b, a]


def test_list_items_leave_out_summary_and_events(client, auth_headers):
    add_analysis(events=[("timeout", 2)])
    item = client.get("/analyses", headers=auth_headers).json()["items"][0]
    assert "summary" not in item
    assert "error_events" not in item
    assert item["status"] == "success"


# ---------- filters ----------


def test_filter_by_status(client, auth_headers):
    add_analysis(status="success")
    add_analysis(status="success")
    failed = add_analysis(status="failed")

    response = client.get("/analyses", params={"status": "failed"}, headers=auth_headers)
    assert response.json()["total"] == 1
    assert ids(response) == [failed]


def test_invalid_status_is_422(client, auth_headers):
    response = client.get("/analyses", params={"status": "banana"}, headers=auth_headers)
    assert response.status_code == 422


def test_created_after_includes_the_boundary(client, auth_headers):
    add_analysis(created_at=day(1))
    two = add_analysis(created_at=day(2))
    three = add_analysis(created_at=day(3))

    response = client.get(
        "/analyses", params={"created_after": day(2).isoformat()}, headers=auth_headers
    )
    assert ids(response) == [three, two]  # day 2 itself is included (>=)


def test_created_before_excludes_the_boundary(client, auth_headers):
    one = add_analysis(created_at=day(1))
    two = add_analysis(created_at=day(2))
    add_analysis(created_at=day(3))

    response = client.get(
        "/analyses", params={"created_before": day(3).isoformat()}, headers=auth_headers
    )
    assert ids(response) == [two, one]  # day 3 itself is excluded (<)


def test_created_after_and_before_together(client, auth_headers):
    add_analysis(created_at=day(1))
    two = add_analysis(created_at=day(2))
    add_analysis(created_at=day(3))

    response = client.get(
        "/analyses",
        params={"created_after": day(2).isoformat(), "created_before": day(3).isoformat()},
        headers=auth_headers,
    )
    assert ids(response) == [two]
    assert response.json()["total"] == 1


def test_backwards_date_range_is_400(client, auth_headers):
    response = client.get(
        "/analyses",
        params={"created_after": day(3).isoformat(), "created_before": day(2).isoformat()},
        headers=auth_headers,
    )
    assert response.status_code == 400


# ---------- pagination ----------


def test_pagination_returns_the_right_slice_and_full_total(client, auth_headers):
    for n in range(1, 6):  # ids 1..5, day 1..5
        add_analysis(created_at=day(n))

    response = client.get(
        "/analyses", params={"limit": 2, "offset": 2}, headers=auth_headers
    )
    body = response.json()
    assert ids(response) == [3, 2]  # newest first is 5,4,3,2,1; skip 2, take 2
    assert body["total"] == 5       # total counts ALL matches, not just this page
    assert body["limit"] == 2
    assert body["offset"] == 2


def test_offset_past_the_end_gives_empty_items_but_real_total(client, auth_headers):
    add_analysis()
    add_analysis()
    response = client.get("/analyses", params={"offset": 10}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 2


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"offset": -1}],
)
def test_invalid_limit_or_offset_is_422(client, auth_headers, params):
    response = client.get("/analyses", params=params, headers=auth_headers)
    assert response.status_code == 422


# ---------- GET /analyses/{id} ----------


def test_detail_without_key_is_401(client):
    assert client.get("/analyses/1").status_code == 401


def test_detail_returns_summary_and_events_most_frequent_first(client, auth_headers):
    analysis_id = add_analysis(
        filename="app.log",
        events=[("memory", 1), ("timeout", 5), ("connection", 3)],
    )

    response = client.get(f"/analyses/{analysis_id}", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == analysis_id
    assert body["filename"] == "app.log"
    assert body["summary"] == "A summary"
    assert [e["repeat_count"] for e in body["error_events"]] == [5, 3, 1]
    assert [e["category"] for e in body["error_events"]] == [
        "timeout",
        "connection",
        "memory",
    ]


def test_detail_of_a_failed_analysis_has_no_summary(client, auth_headers):
    analysis_id = add_analysis(status="failed")
    body = client.get(f"/analyses/{analysis_id}", headers=auth_headers).json()
    assert body["status"] == "failed"
    assert body["summary"] is None


def test_detail_of_unknown_id_is_404(client, auth_headers):
    assert client.get("/analyses/999", headers=auth_headers).status_code == 404


def test_detail_with_non_numeric_id_is_422(client, auth_headers):
    assert client.get("/analyses/abc", headers=auth_headers).status_code == 422