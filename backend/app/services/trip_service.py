from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from backend.app.core.exceptions import TripNotFoundError
from backend.app.db.models.trip import Trip
from backend.app.repositories import trip_repository
from backend.app.schemas.trip import TripCreate, TripListResponse, TripResponse, TripUpdate


def _require_trip(db: Session, trip_id: UUID, *, for_update: bool = False) -> Trip:
    trip = trip_repository.get_trip(db, trip_id, for_update=for_update)
    if trip is None:
        raise TripNotFoundError(trip_id)
    return trip


def create_trip(db: Session, requirements: TripCreate) -> TripResponse:
    with db.begin():
        now = datetime.now(UTC)
        trip = Trip(
            **requirements.model_dump(),
            id=uuid4(),
            created_at=now,
            updated_at=now,
        )
        trip_repository.create_trip(db, trip)
        response = TripResponse.model_validate(trip)
    return response


def get_trip(db: Session, trip_id: UUID) -> TripResponse:
    return TripResponse.model_validate(_require_trip(db, trip_id))


def list_trips(db: Session, limit: int, offset: int) -> TripListResponse:
    trips, total = trip_repository.list_trips(db, limit, offset)
    return TripListResponse(
        items=[TripResponse.model_validate(trip) for trip in trips],
        total=total,
        limit=limit,
        offset=offset,
    )


def update_trip(db: Session, trip_id: UUID, changes: TripUpdate) -> TripResponse:
    with db.begin():
        trip = _require_trip(db, trip_id, for_update=True)
        current = TripResponse.model_validate(trip)
        updates = changes.model_dump(exclude_unset=True)
        if not updates:
            return current

        merged = current.model_dump()
        merged.update(updates, updated_at=datetime.now(UTC))
        response = TripResponse.model_validate(merged)
        trip_repository.update_trip(
            db, trip, response.model_dump(include={*updates, "updated_at"})
        )
    return response


def delete_trip(db: Session, trip_id: UUID) -> None:
    with db.begin():
        trip = _require_trip(db, trip_id, for_update=True)
        trip_repository.delete_trip(db, trip)
