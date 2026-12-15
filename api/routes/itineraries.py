from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy.orm import Session

from api.ownership import AnonymousOwner
from src.services.trip_service import _require_trip
from db.repositories.itinerary_repository import retrieve
from db.session import get_db
from src.schemas.itinerary import GenerationRequest, GenerationResult
from src.services.itinerary_service import generate_trip

router = APIRouter(prefix="/trips/{trip_id}/itineraries", tags=["Itineraries"])
DatabaseSession = Annotated[Session, Depends(get_db)]


@router.post("")
def create(trip_id: UUID, db: DatabaseSession, owner: AnonymousOwner, request: GenerationRequest | None = None) -> GenerationResult:
    with db.begin():
        _require_trip(db, trip_id, owner=owner)
    return generate_trip(db, trip_id, request or GenerationRequest())


@router.get("")
def latest(trip_id: UUID, db: DatabaseSession, owner: AnonymousOwner) -> GenerationResult:
    _require_trip(db, trip_id, owner=owner)
    result = retrieve(db, trip_id)
    if result is None:
        raise HTTPException(404, "Itinerary not found.")
    return result


@router.get("/{version}")
def by_version(trip_id: UUID, version: Annotated[int, Path(ge=1)], db: DatabaseSession, owner: AnonymousOwner) -> GenerationResult:
    _require_trip(db, trip_id, owner=owner)
    result = retrieve(db, trip_id, version)
    if result is None:
        raise HTTPException(404, "Itinerary version not found.")
    return result
