from datetime import UTC, datetime
from itertools import islice
from threading import Lock
from uuid import UUID, uuid4

from backend.app.core.exceptions import TripNotFoundError
from backend.app.schemas.trip import TripCreate, TripListResponse, TripResponse, TripUpdate

_trips: dict[UUID, TripResponse] = {}
_lock = Lock()


def _require_trip(trip_id: UUID) -> TripResponse:
    trip = _trips.get(trip_id)
    if trip is None:
        raise TripNotFoundError(trip_id)
    return trip


def create_trip(requirements: TripCreate) -> TripResponse:
    with _lock:
        now = datetime.now(UTC)
        trip = TripResponse(
            **requirements.model_dump(),
            id=uuid4(),
            created_at=now,
            updated_at=now,
        )
        _trips[trip.id] = trip
        return trip


def get_trip(trip_id: UUID) -> TripResponse:
    with _lock:
        return _require_trip(trip_id)


def list_trips(limit: int, offset: int) -> TripListResponse:
    with _lock:
        total = len(_trips)
        return TripListResponse(
            items=list(islice(_trips.values(), min(offset, total), min(offset + limit, total))),
            total=total,
            limit=limit,
            offset=offset,
        )


def update_trip(trip_id: UUID, changes: TripUpdate) -> TripResponse:
    with _lock:
        trip = _require_trip(trip_id)
        updates = changes.model_dump(exclude_unset=True)
        if not updates:
            return trip

        merged = trip.model_dump()
        merged.update(updates, updated_at=datetime.now(UTC))
        updated_trip = TripResponse.model_validate(merged)
        _trips[trip_id] = updated_trip
        return updated_trip


def delete_trip(trip_id: UUID) -> None:
    with _lock:
        try:
            del _trips[trip_id]
        except KeyError:
            raise TripNotFoundError(trip_id) from None
