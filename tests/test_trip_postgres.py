import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from src.core.exceptions import TripNotFoundError, TripStateConflictError
from db.models.trip import Trip
from db.session import create_database_engine
from db.repositories import trip_repository
from src.schemas.trip import TripDraftCreate, TripDraftUpdate
from src.services import trip_service

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.fixture
def postgres_database():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to run PostgreSQL integration tests.")

    schema = f"traveller_test_{uuid4().hex}"
    engine = create_database_engine(SecretStr(url))
    assert engine is not None
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        try:
            yield engine, schema
        finally:
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        engine.dispose()


def migration_config(connection, schema):
    # The schema identifier is generated from UUID.hex above. No user input is interpolated.
    connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
    config = Config(str(ALEMBIC_INI))
    config.attributes["connection"] = connection
    return config


@pytest.fixture
def postgres_sessions(postgres_database):
    engine, schema = postgres_database
    with engine.begin() as connection:
        command.upgrade(migration_config(connection, schema), "head")
    test_engine = engine.execution_options(schema_translate_map={None: schema})
    return sessionmaker(bind=test_engine)


@pytest.fixture
def requirements():
    return TripDraftCreate.model_validate({"requirements": {
        "destination": "Goa",
        "origin": "Delhi",
        "travel_dates": {"precision": "month", "year": 2027, "month": 1},
        "duration_days": 5,
        "travellers": 2,
        "budget": {"amount": "12345678901234567890.12345678901234567890"},
        "transport": {
            "return_required": True,
            "intercity": {"outbound": {"mode": "own_car"}, "return": {"mode": "own_car"}},
            "vehicle": {"fuel_type": "petrol", "mileage_km_per_litre": "15.50", "use_locally": True},
        },
        "existing_bookings": [],
        "preferences": {"interests": ["Museums"]},
        "hard_constraints": ["No overnight buses"],
    }})


def test_trip_round_trip_and_crud(postgres_sessions, requirements):
    with postgres_sessions() as db:
        first = trip_service.create_trip(db, requirements)
        second = trip_service.create_trip(
            db, TripDraftCreate(requirements=requirements.requirements.model_copy(update={"destination": "Pune"}))
        )

    with postgres_sessions() as db:
        persisted = trip_service.get_trip(db, first.id)
        assert persisted == first
        assert str(persisted.requirements.budget.amount) == str(requirements.requirements.budget.amount)
        assert persisted.created_at.utcoffset() == timedelta(0)
        assert persisted.updated_at.utcoffset() == timedelta(0)
        assert persisted.requirements.preferences.interests == ["Museums"]
        assert persisted.requirements.hard_constraints == ["No overnight buses"]
        page = trip_service.list_trips(db, limit=1, offset=1)
        assert page.total == 2 and page.items == [second]

    with postgres_sessions() as db:
        with pytest.raises(TripStateConflictError) as error:
            trip_service.confirm_trip(db, first.id)
        assert error.value.code == "constraints_need_review"
        trip_service.update_trip(db, first.id, TripDraftUpdate.model_validate({"requirements": {"hard_constraints": []}}))
        confirmed = trip_service.confirm_trip(db, first.id)
        assert confirmed.status == "confirmed"
    with postgres_sessions() as db:
        updated = trip_service.update_trip(
            db, first.id,
            TripDraftUpdate.model_validate({"requirements": {
                "transport": {"vehicle": {"fuel_price_inr_per_litre": "102.25"}},
            }}),
        )

    assert updated.status == "draft"
    assert updated.requirements.transport.vehicle.mileage_km_per_litre == Decimal("15.50")
    assert updated.requirements.transport.vehicle.fuel_price_inr_per_litre == Decimal("102.25")
    assert updated.created_at == first.created_at
    assert updated.updated_at >= confirmed.updated_at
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
        db.add(Trip(status="draft", destination="Jaipur", requirements={}, duration_days=15))

    monkeypatch.setattr(trip_repository, "create_trip", create_with_invalid_row)
    with postgres_sessions() as db:
        with pytest.raises(IntegrityError) as failure:
            trip_service.create_trip(db, requirements)
        assert failure.value.orig.diag.constraint_name == "ck_trips_duration"
        assert not db.in_transaction()
        assert db.scalar(select(func.count()).select_from(Trip)) == 0

    with postgres_sessions() as db:
        assert trip_service.list_trips(db, limit=10, offset=0).total == 0


def test_upgrade_preserves_legacy_and_review_archives_original(postgres_database):
    engine, schema = postgres_database
    trip_id = uuid4()
    with engine.begin() as connection:
        config = migration_config(connection, schema)
        command.upgrade(config, "0001")
        connection.execute(text("""
            INSERT INTO trips (
                id, origin, destination, additional_destinations, start_date, duration_days,
                total_budget, currency, travellers, travel_preferences, hard_constraints
            ) VALUES (
                :id, 'Delhi', 'Goa', '["Pune"]'::jsonb, '2027-01-10', 5,
                555.1234, 'USD', 2, '["Museums"]'::jsonb, '["No overnight buses"]'::jsonb
            )
        """), {"id": trip_id})
        before = dict(connection.execute(text("SELECT * FROM trips WHERE id = :id"), {"id": trip_id}).mappings().one())
        command.upgrade(config, "0002")
        after = connection.execute(text("SELECT * FROM trips WHERE id = :id"), {"id": trip_id}).mappings().one()
        assert {name: after[name] for name in before} == before
        assert after["status"] == "legacy_needs_review"
        assert after["requirements"] is None
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0002"
        command.upgrade(config, "head")
        assert connection.scalar(text("SELECT owner_digest FROM trips WHERE id = :id"),
                                 {"id": trip_id}) is None

    test_engine = engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(bind=test_engine)
    with sessions() as db:
        legacy = trip_service.get_trip(db, trip_id)
        original = legacy.legacy_requirements.model_dump(mode="json")
        assert original["currency"] == "USD"
        assert original["additional_destinations"] == ["Pune"]
    with sessions() as db:
        reviewed = trip_service.review_legacy_trip(db, trip_id, TripDraftCreate(
            requirements={"destination": "Goa"},
        ))
        assert reviewed.id == trip_id and reviewed.status == "draft"
        assert reviewed.requirements.budget is None
        assert reviewed.requirements.travellers is None
    with sessions() as db:
        assert db.get(Trip, trip_id).legacy_snapshot == original

    with pytest.raises(DBAPIError, match="Cannot downgrade"):
        with engine.begin() as connection:
            command.downgrade(migration_config(connection, schema), "0001")
    with sessions() as db:
        assert db.get(Trip, trip_id).legacy_snapshot == original


def test_database_rejects_non_inr_native_trip(postgres_sessions):
    with postgres_sessions() as db:
        with pytest.raises(IntegrityError) as failure:
            with db.begin():
                db.add(Trip(status="draft", destination="Jaipur", requirements={},
                            total_budget=Decimal("100"), currency="USD"))
        assert failure.value.orig.diag.constraint_name == "ck_trips_requirements_contract"


def test_downgrade_without_typed_trips_keeps_legacy_rows(postgres_database):
    engine, schema = postgres_database
    with engine.begin() as connection:
        config = migration_config(connection, schema)
        command.upgrade(config, "0001")
        connection.execute(text("""
            INSERT INTO trips (id, origin, destination, duration_days, total_budget, currency)
            VALUES (:id, 'Delhi', 'Goa', 5, 123.45, 'USD')
        """), {"id": uuid4()})
        before = dict(connection.execute(text("SELECT * FROM trips")).mappings().one())
        command.upgrade(config, "0002")
        command.downgrade(config, "0001")
        assert dict(connection.execute(text("SELECT * FROM trips")).mappings().one()) == before
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0001"
