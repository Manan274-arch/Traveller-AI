from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models.itinerary import ItineraryVersion
from src.schemas.itinerary import GenerationResult


def save(db: Session, trip_id: UUID, result: GenerationResult) -> GenerationResult:
    # Caller locks the parent trip row while allocating a version number.
    current = db.scalar(select(func.max(ItineraryVersion.version)).where(ItineraryVersion.trip_id == trip_id))
    result = result.model_copy(update={"itinerary_id": uuid4(), "version": (current or 0) + 1})
    payload = result.model_dump(mode="json")
    if result.calculation_inputs is not None:
        payload["calculation_inputs"] = result.calculation_inputs.model_dump(mode="json")
    if result.price_basis is not None:
        payload["price_basis"] = result.price_basis.model_dump(mode="json")
    if result.local_price_basis:
        payload["local_price_basis"] = [item.model_dump(mode="json") for item in result.local_price_basis]
    if result.estimate_baseline:
        payload["estimate_baseline"] = {key: value.model_dump(mode="json")
                                        for key, value in result.estimate_baseline.items()}
    db.add(ItineraryVersion(id=result.itinerary_id, trip_id=trip_id, version=result.version,
                            created_at=datetime.now(UTC), payload=payload))
    return result


def retrieve(db: Session, trip_id: UUID, version: int | None = None) -> GenerationResult | None:
    query = select(ItineraryVersion).where(ItineraryVersion.trip_id == trip_id)
    if version is not None:
        query = query.where(ItineraryVersion.version == version)
    row = db.scalar(query.order_by(ItineraryVersion.version.desc()).limit(1))
    return GenerationResult.model_validate(row.payload) if row else None


def history(db: Session, trip_id: UUID, limit: int, offset: int):
    stmt = select(ItineraryVersion.version, ItineraryVersion.created_at).where(
        ItineraryVersion.trip_id == trip_id
    ).order_by(ItineraryVersion.version.desc()).limit(limit).offset(offset)
    return list(db.execute(stmt).mappings())
