"""Small durable execution status records for FastAPI background work."""
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from db.models.itinerary_run import ItineraryRun
from src.core.exceptions import TripStateConflictError
from src.services import trip_service

RUN_TIMEOUT = timedelta(minutes=12)


def start(db, trip_id, owner) -> UUID:
    with db.begin():
        trip_service._require_trip(db, trip_id, owner=owner, for_update=True)
        now = datetime.now(UTC)
        active = db.scalar(select(ItineraryRun.id).where(
            ItineraryRun.trip_id == trip_id, ItineraryRun.status.in_(("queued", "running")),
            ItineraryRun.updated_at >= now - RUN_TIMEOUT,
        ).limit(1))
        if active is not None:
            raise TripStateConflictError("A run is already active for this trip.")
        row = ItineraryRun(trip_id=trip_id, status="queued", stages=[], updated_at=now)
        db.add(row)
        db.flush()
        return row.id


def execute(sessions, run_id, work) -> None:
    with sessions.begin() as db:
        row = db.get(ItineraryRun, run_id, with_for_update=True)
        if row is None or row.status != "queued":
            return
        row.status = "running"
        row.updated_at = datetime.now(UTC)

    def progress(stage):
        with sessions.begin() as db:
            row = db.get(ItineraryRun, run_id)
            if row is not None:
                row.stages = [*row.stages, stage]
                row.updated_at = datetime.now(UTC)

    try:
        with sessions() as db:
            outcome = work(db, progress)
        status = "failed" if outcome["status"] == "generation_failed" else "completed"
    except TripStateConflictError as exc:
        outcome = {"status": exc.code, "detail": str(exc)}
        status = "failed"
    except Exception:
        outcome = {"status": "execution_failed", "detail": "The operation could not be completed."}
        status = "failed"
    with sessions.begin() as db:
        row = db.get(ItineraryRun, run_id)
        if row is not None:
            row.status = status
            row.outcome = outcome
            row.updated_at = datetime.now(UTC)


def read(db, trip_id, run_id, owner):
    trip_service._require_trip(db, trip_id, owner=owner)
    row = db.get(ItineraryRun, run_id)
    if row is None or row.trip_id != trip_id:
        return None
    status, outcome = row.status, row.outcome
    if status in {"queued", "running"} and datetime.now(UTC) - row.updated_at > RUN_TIMEOUT:
        status = "failed"
        outcome = {"status": "interrupted", "detail": "The run stopped reporting progress."}
    return {"id": row.id, "status": status, "stages": row.stages, "outcome": outcome}
