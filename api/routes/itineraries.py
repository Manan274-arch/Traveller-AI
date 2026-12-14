from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy.orm import Session

from db.repositories.itinerary_repository import retrieve
from db.session import get_db
from src.schemas.itinerary import GenerationRequest, GenerationResult
from src.services.itinerary_service import generate_trip

router = APIRouter(prefix="/trips/{trip_id}/itineraries", tags=["Itineraries"])
DatabaseSession = Annotated[Session, Depends(get_db)]


@router.post("")
def create(trip_id: UUID, db: DatabaseSession, request: GenerationRequest | None = None) -> GenerationResult:
    return generate_trip(db, trip_id, request or GenerationRequest())


@router.get("")
def latest(trip_id: UUID, db: DatabaseSession) -> GenerationResult:
    result = retrieve(db, trip_id)
    if result is None:
        raise HTTPException(404, "Itinerary not found.")
    return result


@router.get("/{version}")
def by_version(trip_id: UUID, version: Annotated[int, Path(ge=1)], db: DatabaseSession) -> GenerationResult:
    result = retrieve(db, trip_id, version)
    if result is None:
        raise HTTPException(404, "Itinerary version not found.")
    return result
