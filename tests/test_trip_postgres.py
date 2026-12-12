import os
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.app.core.exceptions import TripNotFoundError
from backend.app.db.models.trip import Trip
from backend.app.db.session import create_database_engine
from backend.app.repositories import trip_repository
from backend.app.schemas.trip import TripCreate, TripUpdate
from backend.app.services import trip_service


@pytest.fixture
def postgres_sessions():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests.")

    schema = f"traveller_test_{uuid4().hex}"
    engine = create_database_engine(SecretStr(url))
    test_engine = engine.execution_options(schema_translate_map={None: schema})
    try:
        with test_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
            Trip.__table__.create(connection)
        try:
            yield sessionmaker(bind=test_engine)
        finally:
            with test_engine.begin() as connection:
                Trip.__table__.drop(connection)
                connection.execute(DropSchema(schema))
    finally:
        engine.dispose()


@pytest.fixture
def requirements():
    return TripCreate(
        origin="Delhi",
        destination="Goa",
        additional_destinations=["Pune"],
        start_date="2027-01-10",
        duration_days=5,
        total_budget=Decimal("12345678901234567890.12345678901234567890"),
        currency="INR",
        travel_preferences=["Museums"],
        hard_constraints=["No overnight buses"],
    )


def test_trip_round_trip_and_crud(postgres_sessions, requirements):
    with postgres_sessions() as db:
        first = trip_service.create_trip(db, requirements)
        second = trip_service.create_trip(db, requirements.model_copy(update={"destination": "Pune"}))

    with postgres_sessions() as db:
        persisted = trip_service.get_trip(db, first.id)
        assert persisted == first
        assert str(persisted.total_budget) == str(requirements.total_budget)
        assert persisted.created_at.utcoffset() == timedelta(0)
        assert persisted.updated_at.utcoffset() == timedelta(0)
        assert persisted.additional_destinations == ["Pune"]
        assert persisted.travel_preferences == ["Museums"]
        assert persisted.hard_constraints == ["No overnight buses"]
        page = trip_service.list_trips(db, limit=1, offset=1)
        assert page.total == 2 and page.items == [second]

    with postgres_sessions() as db:
        updated = trip_service.update_trip(
            db, first.id, TripUpdate(start_date=None, travel_preferences=[])
        )

    assert updated == first.model_copy(
        update={"start_date": None, "travel_preferences": [], "updated_at": updated.updated_at}
    )
    assert updated.updated_at >= first.updated_at
    with postgres_sessions() as db:
        assert trip_service.get_trip(db, first.id) == updated
    with postgres_sessions() as db:
        trip_service.delete_trip(db, first.id)
    with postgres_sessions() as db:
        with pytest.raises(TripNotFoundError):
            trip_service.get_trip(db, first.id)
        assert trip_service.list_trips(db, limit=10, offset=0).items == [second]


def test_failed_commit_rolls_back_all_writes(postgres_sessions, requirements, monkeypatch):
    original_create = trip_repository.create_trip

    def create_with_invalid_row(db, trip):
        original_create(db, trip)
        db.flush()
        db.add(Trip(**requirements.model_dump(exclude={"duration_days"}), duration_days=15))

    monkeypatch.setattr(trip_repository, "create_trip", create_with_invalid_row)
    with postgres_sessions() as db:
        with pytest.raises(IntegrityError):
            trip_service.create_trip(db, requirements)
        assert not db.in_transaction()
        assert db.scalar(select(func.count()).select_from(Trip)) == 0

    with postgres_sessions() as db:
        assert trip_service.list_trips(db, limit=10, offset=0).total == 0
