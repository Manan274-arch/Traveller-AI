from datetime import datetime, timedelta
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.db.session import get_db
from backend.app.main import app
from backend.app.repositories import trip_repository
from backend.app.schemas.trip import TripCreate, TripUpdate
from backend.app.services import trip_service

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
        lambda db, limit, offset: (list(trips.values())[offset:offset + limit], len(trips)),
    )
    monkeypatch.setattr(trip_repository, "update_trip", update_trip)
    monkeypatch.setattr(trip_repository, "delete_trip", lambda db, trip: trips.pop(trip.id))
    return session


@pytest.fixture
def client(monkeypatch, db):
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def trip_payload():
    return {
        "origin": "Delhi",
        "destination": "Goa",
        "start_date": "2027-01-10",
        "duration_days": 5,
        "total_budget": "1200.25",
        "currency": "inr",
        "hard_constraints": ["No overnight buses"],
    }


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


def test_create_trip(trip, trip_payload):
    assert UUID(trip["id"]).version == 4
    assert trip["origin"] == trip_payload["origin"]
    assert trip["destination"] == trip_payload["destination"]
    assert trip["total_budget"] == "1200.25"
    assert trip["currency"] == "INR"
    assert trip["travellers"] == 1
    assert trip["additional_destinations"] == []
    assert datetime.fromisoformat(trip["created_at"]).utcoffset() == timedelta(0)
    assert trip["created_at"] == trip["updated_at"]


def test_retrieve_trip(client, trip):
    response = client.get(f"{TRIPS}/{trip['id']}")
    assert response.status_code == 200
    assert response.json() == trip


def test_paginated_listing(client, trip, trip_payload):
    second_response = client.post(TRIPS, json={**trip_payload, "destination": "Pune"})
    assert second_response.status_code == 201
    for offset, items in enumerate(([trip], [second_response.json()], [])):
        page = client.get(TRIPS, params={"limit": 1, "offset": offset})
        assert page.status_code == 200
        assert page.json() == {"items": items, "total": 2, "limit": 1, "offset": offset}


def test_partial_update_preserves_omitted_fields(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    response = client.patch(url, json={"duration_days": 7, "travel_preferences": ["Museums"]})
    assert response.status_code == 200
    updated = response.json()
    assert datetime.fromisoformat(updated["updated_at"]) >= datetime.fromisoformat(
        trip["updated_at"]
    )
    assert updated == {
        **trip,
        "duration_days": 7,
        "travel_preferences": ["Museums"],
        "updated_at": updated["updated_at"],
    }
    assert client.get(url).json() == updated
    assert client.patch(url, json={}).json() == updated


def test_explicit_null_handling(client, trip):
    url = f"{TRIPS}/{trip['id']}"
    response = client.patch(url, json={"start_date": None})
    assert response.status_code == 200
    assert response.json()["start_date"] is None
    for field in ("destination", "additional_destinations", "total_budget"):
        assert client.patch(url, json={field: None}).status_code == 422
    assert client.get(url).json() == response.json()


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
    kwargs = {"json": {"destination": "Pune"}} if method == "PATCH" else {}
    response = client.request(method, f"{TRIPS}/{trip_id}", **kwargs)
    assert response.status_code == expected_status


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {"origin": " "},
        {"duration_days": 0},
        {"duration_days": 15},
        {"total_budget": "0"},
        {"currency": "US"},
        {"travellers": 0},
        {"start_date": "not-a-date"},
        {"unknown_field": True},
    ],
)
def test_invalid_create_payload(client, trip_payload, invalid_fields):
    assert client.post(TRIPS, json={**trip_payload, **invalid_fields}).status_code == 422
    assert client.get(TRIPS).json()["total"] == 0


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": "invalid"}]
)
def test_invalid_pagination(client, params):
    assert client.get(TRIPS, params=params).status_code == 422


def test_service_validates_merged_trip_before_saving(db, trip_payload):
    original = trip_service.create_trip(db, TripCreate.model_validate(trip_payload))
    # Bypass PATCH field validation to exercise the service's merged-record check.
    invalid_changes = TripUpdate.model_construct(duration_days=15)
    with pytest.raises(ValidationError, match="duration_days"):
        trip_service.update_trip(db, original.id, invalid_changes)
    assert trip_service.get_trip(db, original.id) == original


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


def test_database_failure_is_sanitized(client, db):
    db.begin.side_effect = OperationalError(None, None, RuntimeError("private details"))
    response = client.post(
        TRIPS,
        json={
            "origin": "Delhi",
            "destination": "Goa",
            "duration_days": 5,
            "total_budget": "25",
            "currency": "INR",
        },
    )
    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable."}
