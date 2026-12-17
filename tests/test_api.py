from datetime import datetime, timedelta
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.core.config import settings
from db.session import get_db
from api.main import app
from db.repositories import trip_repository
from db.models.trip import Trip

TRIPS = f"{settings.api_prefix}/trips"


@pytest.fixture
def db(monkeypatch):
    session = MagicMock(spec=Session)
    trips = {}

    def update_trip(db, trip, changes):
        for field, value in changes.items():
            setattr(trip, field, value)

    monkeypatch.setattr(trip_repository, "create_trip", lambda db, trip: trips.update({trip.id: trip}))
    monkeypatch.setattr(trip_repository, "get_trip", lambda db, trip_id, **kwargs: trips.get(trip_id))
    monkeypatch.setattr(
        trip_repository, "list_trips",
        lambda db, limit, offset, *, owner=None: (
            [row for row in trips.values() if row.owner_digest == owner][offset:offset + limit],
            sum(row.owner_digest == owner for row in trips.values()),
        ),
    )
    monkeypatch.setattr(trip_repository, "update_trip", update_trip)
    monkeypatch.setattr(trip_repository, "delete_trip", lambda db, trip: trips.pop(trip.id))
    return session


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    with TestClient(app, base_url="https://testserver", headers={"X-Traveller-CSRF": "1"}) as test_client:
        yield test_client


@pytest.fixture
def trip_payload():
    return {"requirements": {
        "origin": "Delhi",
        "destination": "Goa",
        "travel_dates": {"precision": "exact", "start_date": "2027-01-10"},
        "duration_days": 5,
        "travellers": 2,
        "budget": {"amount": "1200.25"},
        "transport": {"return_required": True, "intercity": {"outbound": {"mode": "train"}}},
        "existing_bookings": [],
    }}


@pytest.fixture
def trip(client, trip_payload):
    response = client.post(TRIPS, json=trip_payload)
    assert response.status_code == 201
    return response.json()


def test_root_and_health(client):
    root = client.get("/")
    assert root.status_code == 200
    assert root.json() == {"name": settings.app_name, "version": settings.app_version}
    health = client.get(f"{settings.api_prefix}/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}


def test_create_destination_only_draft(client):
    response = client.post(TRIPS, json={"requirements": {"destination": "Jaipur"}})
    assert response.status_code == 201
    data = response.json()
    assert UUID(data["id"]).version == 4
    assert data["status"] == "draft"
    assert data["requirements"]["destination"] == "Jaipur"
    assert data["requirements"]["origin"] is None
    assert data["requirements"]["travellers"] is None
    assert data["requirements"]["budget"] is None
    assert datetime.fromisoformat(data["created_at"]).utcoffset() == timedelta(0)
    assert data["created_at"] == data["updated_at"]
    assert client.get(f"{TRIPS}/{data['id']}").json() == data


def test_retrieve_complete_draft(client, trip):
    response = client.get(f"{TRIPS}/{trip['id']}")
    assert response.status_code == 200
    assert response.json() == trip
    assert trip["requirements"]["budget"] == {
        "amount": "1200.25", "currency": "INR", "reserve_rate": None,
    }


def test_paginated_listing(client, trip):
    second_response = client.post(TRIPS, json={"requirements": {"destination": "Pune"}})
    assert second_response.status_code == 201
    for offset, items in enumerate(([trip], [second_response.json()], [])):
        page = client.get(TRIPS, params={"limit": 1, "offset": offset})
        assert page.status_code == 200
        assert page.json() == {"items": items, "total": 2, "limit": 1, "offset": offset}


def test_nested_patch_preserves_unchanged_requirements(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    response = client.patch(url, json={"requirements": {
        "duration_days": 7, "preferences": {"interests": ["Museums"]},
        "budget": {"reserve_rate": "0.10"},
    }})
    assert response.status_code == 200
    updated = response.json()
    assert updated["requirements"] == {
        **trip["requirements"],
        "duration_days": 7,
        "budget": {"amount": "1200.25", "currency": "INR", "reserve_rate": "0.10"},
        "preferences": {**trip["requirements"]["preferences"], "interests": ["Museums"]},
    }
    assert updated["created_at"] == trip["created_at"]
    assert client.get(url).json() == updated
    assert client.patch(url, json={}).json() == updated


def test_explicit_null_and_list_replacement(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    response = client.patch(url, json={"requirements": {"travel_dates": None, "existing_bookings": None}})
    assert response.status_code == 200
    assert response.json()["requirements"]["travel_dates"] is None
    assert response.json()["requirements"]["existing_bookings"] is None
    response = client.patch(url, json={"requirements": {"existing_bookings": []}})
    assert response.json()["requirements"]["existing_bookings"] == []
    assert client.patch(url, json={"requirements": {"destination": None}}).status_code == 422
    assert client.get(url).json() == response.json()


def test_confirmation_and_reconfirmation_after_edit(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    response = client.post(f"{url}/confirm")
    assert response.status_code == 200
    confirmed = response.json()
    assert confirmed["status"] == "confirmed"
    assert client.post(f"{url}/confirm").json() == confirmed
    assert client.patch(url, json={"requirements": {"travellers": 2}}).json() == confirmed
    updated = client.patch(url, json={"requirements": {"travellers": 3}}).json()
    assert updated["status"] == "draft"
    assert updated["requirements"]["travellers"] == 3
    assert client.post(f"{url}/confirm").json()["status"] == "confirmed"


def test_incomplete_confirmation_returns_actionable_errors(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    client.patch(url, json={"requirements": {"origin": None, "existing_bookings": None}})
    response = client.post(f"{url}/confirm")
    assert response.status_code == 422
    assert {tuple(item["loc"]) for item in response.json()["detail"]} == {
        ("requirements", "origin"), ("requirements", "existing_bookings"),
    }
    assert client.get(url).json()["status"] == "draft"


def test_merged_validation_error_does_not_write(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    draft = client.patch(url, json={"requirements": {
        "transport": {"intercity": {"return": {"mode": "train"}}},
    }}).json()
    response = client.patch(url, json={"requirements": {"transport": {"return_required": False}}})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["requirements", "transport"]
    assert client.get(url).json() == draft


def test_legacy_review_preserves_original_snapshot(client, db, trip_payload):
    now = datetime.now().astimezone()
    legacy = Trip(
        id=uuid4(), created_at=now, updated_at=now, status="legacy_needs_review",
        origin="Delhi", destination="Goa", duration_days=5, travellers=2,
        additional_destinations=["Pune"], total_budget="555.1234", currency="USD",
        travel_preferences=[], hard_constraints=[],
    )
    client.get(TRIPS)
    legacy.owner_digest = _client_owner(client)
    trip_repository.create_trip(db, legacy)
    url = f"{TRIPS}/{legacy.id}"
    original = client.get(url).json()
    assert original["status"] == "legacy_needs_review"
    assert original["legacy_requirements"]["currency"] == "USD"
    assert original["legacy_requirements"]["additional_destinations"] == ["Pune"]
    assert client.get(TRIPS).json()["items"] == [original]
    assert client.patch(url, json={}).status_code == 409
    assert client.post(f"{url}/confirm").status_code == 409
    reviewed = client.post(f"{url}/review", json=trip_payload)
    assert reviewed.status_code == 200
    assert reviewed.json()["id"] == original["id"]
    assert reviewed.json()["status"] == "draft"
    assert legacy.legacy_snapshot == original["legacy_requirements"]
    assert client.post(f"{url}/review", json=trip_payload).status_code == 409
    assert client.post(f"{url}/confirm").json()["status"] == "confirmed"


def test_delete_trip(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    response = client.delete(url)
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    ("trip_id", "expected_status"), [(str(uuid4()), 404), ("not-a-uuid", 422)]
)
def test_invalid_trip_lookup(client, method, trip_id, expected_status):
    kwargs = {"json": {"requirements": {"destination": "Pune"}}} if method == "PATCH" else {}
    assert client.request(method, f"{TRIPS}/{trip_id}", **kwargs).status_code == expected_status


@pytest.mark.parametrize("action", ["confirm", "review"])
def test_missing_trip_actions(client, action, trip_payload):
    assert client.post(f"{TRIPS}/{uuid4()}/{action}", json=trip_payload).status_code == 404


@pytest.mark.parametrize("invalid_fields", [
    {"origin": " "},
    {"duration_days": 0},
    {"duration_days": 15},
    {"budget": {"amount": "0"}},
    {"budget": {"amount": "1000", "currency": "USD"}},
    {"travellers": 0},
    {"travel_dates": {"precision": "exact", "start_date": "not-a-date"}},
    {"additional_destinations": ["Jaipur"]},
])
def test_invalid_create_payload(client, trip_payload, invalid_fields):
    trip_payload["requirements"].update(invalid_fields)
    assert client.post(TRIPS, json=trip_payload).status_code == 422
    assert client.get(TRIPS).json()["total"] == 0


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": "invalid"}])
def test_invalid_pagination(client, params):
    assert client.get(TRIPS, params=params).status_code == 422


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE"])
def test_cors_preflight(client, method):
    origin = settings.cors_origins[0]
    response = client.options(
        TRIPS,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def test_cors_rejects_unlisted_origin(client):
    response = client.options(
        TRIPS,
        headers={
            "Origin": f"https://{uuid4()}.invalid",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_database_failure_is_sanitized(client, db, trip_payload):
    db.begin.side_effect = OperationalError(None, None, RuntimeError("private details"))
    response = client.post(TRIPS, json=trip_payload)
    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable."}


def test_request_validation_does_not_echo_sensitive_input(client):
    private = "private request value"
    response = client.post(TRIPS, json={
        "requirements": {"destination": "Jaipur", "travel_dates": {"precision": private}}
    })
    assert response.status_code == 422
    assert private not in response.text
    assert response.json()["detail"][0]["type"] == "union_tag_invalid"


def test_corrupt_stored_requirements_return_sanitized_error(client, db, trip):
    row = trip_repository.get_trip(db, UUID(trip["id"]))
    row.requirements = {"budget": "private stored value"}
    response = client.get(f"{TRIPS}/{trip['id']}")
    assert response.status_code == 500
    assert response.json() == {"detail": "Stored trip requirements cannot be read."}


def test_legacy_review_accepts_original_array_values_from_revision_0001(client, db):
    now = datetime.now().astimezone()
    row = Trip(
        id=uuid4(), created_at=now, updated_at=now, status="legacy_needs_review",
        origin=" Delhi ", destination="Goa", duration_days=5, travellers=2,
        additional_destinations=[{"name": "Pune"}], total_budget="500", currency="USD",
        travel_preferences=["  "], hard_constraints=[],
    )
    client.get(TRIPS)
    row.owner_digest = _client_owner(client)
    trip_repository.create_trip(db, row)
    response = client.get(f"{TRIPS}/{row.id}")
    assert response.status_code == 200
    original = response.json()["legacy_requirements"]
    assert original["origin"] == " Delhi "
    assert original["additional_destinations"] == [{"name": "Pune"}]
    assert original["travel_preferences"] == ["  "]
    reviewed = client.post(f"{TRIPS}/{row.id}/review", json={"requirements": {"destination": "Goa"}})
    assert reviewed.status_code == 200
    assert row.legacy_snapshot == original


def _client_owner(client):
    from hashlib import sha256
    return sha256(client.cookies["__Host-traveller_session"].encode()).hexdigest()


def test_anonymous_ownership_and_csrf(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    with TestClient(app, base_url="https://testserver") as stranger:
        assert stranger.get(url).status_code == 404
        assert stranger.get(TRIPS).json()["total"] == 0
        assert stranger.get(f"{url}/itineraries").status_code == 404
        assert stranger.patch(url, json={}).status_code == 403
        assert stranger.delete(url, headers={"X-Traveller-CSRF": "1"}).status_code == 404
    assert client.patch(url, json={}, headers={"Origin": "https://untrusted.example"}).status_code == 403
    assert client.get(url).json() == trip


def test_unowned_trip_is_hidden(client, db):
    row = Trip(id=uuid4())
    trip_repository.create_trip(db, row)
    assert client.get(f"{TRIPS}/{row.id}").status_code == 404
    assert client.get(TRIPS).json()["total"] == 0


def test_session_cookie_attributes(client):
    response = client.get(TRIPS)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("__Host-traveller_session=")
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    assert client.cookies["__Host-traveller_session"] not in response.text
