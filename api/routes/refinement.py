from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.orm import Session

from api.ownership import AnonymousOwner
from db.repositories import itinerary_repository
from db.session import get_db
from src.planning.schedule import validate
from src.research.executor import AccommodationPage
from src.schemas.itinerary import GenerationResult
from src.schemas.refinement import Allocation, Expenses, Refinement, RefinementResult, Restoration
from src.services import refinement, trip_service

router = APIRouter(prefix="/trips/{trip_id}", tags=["Refinement"])
DatabaseSession = Annotated[Session, Depends(get_db)]


class VersionSummary(BaseModel):
    version: int
    created_at: AwareDatetime


@router.post("/refinement")
def modify(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession, action: Refinement) -> RefinementResult:
    return refinement.refine(db, trip_id, owner, action)


@router.patch("/expenses")
def update_expenses(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession, action: Expenses) -> RefinementResult:
    return refinement.refine(db, trip_id, owner, action)


@router.patch("/allocations")
def update_allocations(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession, action: Allocation) -> RefinementResult:
    return refinement.refine(db, trip_id, owner, action)


@router.post("/accommodation-options")
def accommodation_options(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession) -> AccommodationPage:
    return refinement.discover(db, trip_id, owner)


@router.get("/itineraries/history")
def history(
    trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[VersionSummary]:
    trip_service._require_trip(db, trip_id, owner=owner)
    return [VersionSummary.model_validate(row) for row in itinerary_repository.history(db, trip_id, limit, offset)]


@router.post("/itineraries/restore")
def restore(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession, action: Restoration) -> GenerationResult:
    with db.begin():
        trip, _ = refinement.current_version(db, trip_id, owner, action.expected_version, lock=True)
        previous = itinerary_repository.retrieve(db, trip_id, action.version)
        if not previous or not previous.itinerary:
            raise HTTPException(404, "Itinerary version not found.")
        issues = [*previous.itinerary.issues, *validate(previous.itinerary)]
        if any(issue.blocking for issue in issues):
            raise HTTPException(409, "That version cannot be restored under current validation rules.")
        trip_service._update(db, trip, {
            **trip_service._requirements_columns(previous.itinerary.requirements), "status": "confirmed",
        })
        return itinerary_repository.save(db, trip_id, previous.model_copy(update={"usage": {}, "latency_seconds": 0}))
