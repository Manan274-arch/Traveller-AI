from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db.models.trip import Trip


def create_trip(db: Session, trip: Trip) -> None:
    db.add(trip)


def get_trip(db: Session, trip_id: UUID, *, for_update: bool = False) -> Trip | None:
    return db.get(Trip, trip_id, with_for_update=for_update)


def list_trips(db: Session, limit: int, offset: int) -> tuple[list[Trip], int]:
    total = db.scalar(select(func.count()).select_from(Trip)) or 0
    if offset >= total:
        return [], total

    statement = select(Trip).order_by(Trip.created_at, Trip.id).offset(offset).limit(limit)
    return list(db.scalars(statement)), total


def update_trip(db: Session, trip: Trip, changes: dict[str, object]) -> None:
    for field, value in changes.items():
        setattr(trip, field, value)
    db.flush()


def delete_trip(db: Session, trip: Trip) -> None:
    db.delete(trip)
