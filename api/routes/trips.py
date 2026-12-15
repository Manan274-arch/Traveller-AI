from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from api.ownership import AnonymousOwner
from db.session import get_db
from src.schemas.trip import (
    TripDraftCreate,
    TripDraftResponse,
    TripDraftUpdate,
    TripRequirementsListResponse,
    TripRequirementsResponse,
)
from src.services import trip_service

router = APIRouter(prefix="/trips", tags=["Trips"])
DatabaseSession = Annotated[Session, Depends(get_db)]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_trip(requirements: TripDraftCreate, db: DatabaseSession, owner: AnonymousOwner) -> TripDraftResponse:
    return trip_service.create_trip(db, requirements, owner=owner)


@router.get("")
def list_trips(
    db: DatabaseSession,
    owner: AnonymousOwner,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TripRequirementsListResponse:
    return trip_service.list_trips(db, limit, offset, owner=owner)


@router.get("/{trip_id}")
def get_trip(trip_id: UUID, db: DatabaseSession, owner: AnonymousOwner) -> TripRequirementsResponse:
    return trip_service.get_trip(db, trip_id, owner=owner)


@router.patch("/{trip_id}")
def update_trip(trip_id: UUID, changes: TripDraftUpdate, db: DatabaseSession, owner: AnonymousOwner) -> TripRequirementsResponse:
    return trip_service.update_trip(db, trip_id, changes, owner=owner)


@router.post("/{trip_id}/confirm")
def confirm_trip(trip_id: UUID, db: DatabaseSession, owner: AnonymousOwner) -> TripRequirementsResponse:
    return trip_service.confirm_trip(db, trip_id, owner=owner)


@router.post("/{trip_id}/review")
def review_legacy_trip(
    trip_id: UUID, requirements: TripDraftCreate, db: DatabaseSession, owner: AnonymousOwner
) -> TripRequirementsResponse:
    return trip_service.review_legacy_trip(db, trip_id, requirements, owner=owner)


@router.delete("/{trip_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_trip(trip_id: UUID, db: DatabaseSession, owner: AnonymousOwner) -> Response:
    trip_service.delete_trip(db, trip_id, owner=owner)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
