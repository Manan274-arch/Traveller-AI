import asyncio
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from api.ownership import AnonymousOwner
from db.session import get_db
from src.schemas.itinerary import GenerationRequest
from src.research.executor import public_city_name
from src.research.geography import normalized
from src.schemas.refinement import Refinement
from src.schemas.trip import TripDraftUpdate, TripRequirementsResponse
from src.services import itinerary_runs, itinerary_service, refinement, trip_service

router = APIRouter(prefix="/trips/{trip_id}/runs", tags=["Progress"])
DatabaseSession = Annotated[Session, Depends(get_db)]


class RunStatus(BaseModel):
    id: UUID
    status: Literal["queued", "running", "completed", "failed"]
    stages: list[str]
    outcome: dict | None


def _submit(trip_id, owner, db, background, work):
    sessions = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    run_id = itinerary_runs.start(db, trip_id, owner)
    background.add_task(itinerary_runs.execute, sessions, run_id, work)
    return RunStatus(id=run_id, status="queued", stages=[], outcome=None)


@router.post("/generation", status_code=202)
def generate(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession, background: BackgroundTasks,
             request: GenerationRequest | None = None) -> RunStatus:
    def work(session, progress):
        result = itinerary_service.generate_trip(session, trip_id, request or GenerationRequest(),
                                                 progress=progress, owner=owner)
        outcome = result.model_dump(mode="json", exclude={"itinerary", "destination_resolution"})
        if result.destination_resolution:
            outcome["destination_resolution"] = {
                "status": result.destination_resolution.status,
                "candidates": [
                    location.model_dump(include={"city", "region", "county"})
                    for location in result.destination_resolution.candidates
                ],
            }
        return outcome
    return _submit(trip_id, owner, db, background, work)


@router.post("/refinement", status_code=202)
def modify(trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession, background: BackgroundTasks,
           action: Refinement) -> RunStatus:
    def work(session, progress):
        outcome = refinement.refine(session, trip_id, owner, action, progress=progress)
        return {"status": outcome.status, "detail": outcome.detail,
                "version": outcome.result.version if outcome.result else None}
    return _submit(trip_id, owner, db, background, work)


def _read(db, trip_id, run_id, owner):
    result = itinerary_runs.read(db, trip_id, run_id, owner)
    if result is None:
        raise HTTPException(404, "Run not found.")
    return result


@router.get("/{run_id}")
def status(trip_id: UUID, run_id: UUID, owner: AnonymousOwner, db: DatabaseSession) -> RunStatus:
    return RunStatus.model_validate(_read(db, trip_id, run_id, owner))


@router.get("/{run_id}/events")
def events(
    trip_id: UUID, run_id: UUID, owner: AnonymousOwner, db: DatabaseSession, request: Request,
    last_event_id: Annotated[int, Header(ge=0)] = 0,
) -> StreamingResponse:
    sessions = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    with db.begin():
        _read(db, trip_id, run_id, owner)

    def poll():
        try:
            with sessions() as session:
                return _read(session, trip_id, run_id, owner)
        except HTTPException:
            return None

    async def stream():
        cursor = last_event_id
        while not await request.is_disconnected():
            row = await run_in_threadpool(poll)
            if row is None:
                yield 'event: failed\ndata: {"status":"unavailable"}\n\n'
                return
            for index, stage in enumerate(row["stages"], 1):
                if index > cursor:
                    yield f"id: {index}\nevent: stage\ndata: {json.dumps({'stage': stage})}\n\n"
                    cursor = index
            if row["status"] in {"completed", "failed"}:
                terminal = len(row["stages"]) + 1
                if cursor < terminal:
                    yield f"id: {terminal}\nevent: {row['status']}\ndata: {json.dumps(jsonable_encoder(row['outcome']))}\n\n"
                return
            yield ": heartbeat\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class DestinationChoice(BaseModel):
    candidate_index: int = Field(ge=0)


@router.post("/{run_id}/destination")
def clarify_destination(
    trip_id: UUID, run_id: UUID, choice: DestinationChoice, owner: AnonymousOwner, db: DatabaseSession,
) -> TripRequirementsResponse:
    with db.begin():
        record = _read(db, trip_id, run_id, owner)
        outcome = record["outcome"] or {}
        resolution = outcome.get("destination_resolution", {})
        if outcome.get("status") != "clarification_required" or resolution.get("status") != "ambiguous":
            raise HTTPException(409, "This run does not require a destination selection.")
        candidates = resolution["candidates"]
        if choice.candidate_index >= len(candidates):
            raise HTTPException(422, "Select one of the candidate locations.")
        selected = candidates[choice.candidate_index]
        trip = trip_service._require_trip(db, trip_id, owner=owner, for_update=True)
        if trip.status != "confirmed":
            raise HTTPException(409, "Your requirements changed. Review the trip before continuing.")
        location_field = outcome.get("location_field") or "destination"
        if location_field not in {"origin", "destination"}:
            raise HTTPException(409, "This location can no longer be selected.")
        if trip_service._read_requirements(trip).get(location_field) != outcome.get("destination_query"):
            raise HTTPException(409, "The trip location has changed since this run.")
        names = [selected["city"], selected["region"]]
        if sum(normalized(item["region"]) == normalized(selected["region"]) for item in candidates) > 1:
            if not selected.get("county") or sum(
                normalized(item["region"]) == normalized(selected["region"])
                and normalized(item.get("county") or "").removesuffix("district")
                == normalized(selected["county"]).removesuffix("district") for item in candidates
            ) > 1:
                raise HTTPException(409, "Provide a more specific destination to distinguish these locations.")
            county = selected["county"]
            names.append(county if county.casefold().endswith(" district") else f"{county} district")
        destination = ", ".join(names)
        if not public_city_name(destination):
            raise HTTPException(422, "Provide a supported city, region and optional district.")
        return trip_service._apply_update(
            db, trip, TripDraftUpdate.model_validate({"requirements": {location_field: destination}}),
        )
