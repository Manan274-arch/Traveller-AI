"""Generation admission and short persistence transactions."""
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from db.models.itinerary import ItineraryVersion
from db.repositories import itinerary_repository
from db.repositories.research_quota import QuotaStore, RunQuotaError
from db.repositories.research_store import ResearchStore
from db.repositories.trip_repository import get_trip as get_trip_record
from db.session import SessionLocal
from src.agent.itinerary_workflow import generate
from src.core.config import ProviderSettings
from src.core.exceptions import TripStateConflictError
from src.planning.budget import calculate_budget
from src.research.executor import ResearchResult
from src.schemas.itinerary import GenerationRequest, GenerationResult, Issue
from src.schemas.trip import TripConfirmedResponse
from src.services.trip_service import get_trip
from src.tools.providers import Providers


def generate_trip(db: Session, trip_id: UUID, request: GenerationRequest, *,
                  quota_sessions=SessionLocal, provider_settings: ProviderSettings | None = None) -> GenerationResult:
    try:
        with db.begin():
            trip = get_trip(db, trip_id)
            if not isinstance(trip, TripConfirmedResponse):
                raise TripStateConflictError("Confirm the trip before generating an itinerary.")
            db.scalar(select(ItineraryVersion.id).limit(1))
    except ProgrammingError as exc:
        if getattr(exc.orig, "sqlstate", None) != "42P01":
            raise
        return GenerationResult(status="generation_failed", issues=[
            Issue(code="itinerary_schema_unavailable", detail="The itinerary migration is required.", blocking=True)
        ])
    try:
        calculate_budget(trip.requirements, ResearchResult(), request)
    except ValueError:
        return GenerationResult(status="generation_failed", issues=[
            Issue(code="invalid_allocations", detail="Allocations must sum to planned spending in paise.", blocking=True)
        ])

    def persist(result: GenerationResult) -> GenerationResult:
        with db.begin():
            locked = get_trip_record(db, trip_id, for_update=True)
            if locked is None or get_trip(db, trip_id) != trip:
                raise TripStateConflictError("The confirmed trip changed during generation.")
            return itinerary_repository.save(db, trip_id, result)

    try:
        with QuotaStore(quota_sessions).run() as meter, httpx.Client(follow_redirects=False) as client:
            config = provider_settings or ProviderSettings()
            return generate(trip.requirements, request, Providers(client, config, meter),
                            ResearchStore(quota_sessions, retention_enabled=config.research_retention_enabled), persist)
    except RunQuotaError:
        return GenerationResult(status="generation_failed", issues=[
            Issue(code="run_quota_exhausted", detail="A generation slot is unavailable.", blocking=True)
        ])
