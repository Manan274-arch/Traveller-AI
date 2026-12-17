from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.orm import Session

from src.core.exceptions import (
    StoredTripDataError,
    TripNotFoundError,
    TripRequirementsValidationError,
    TripStateConflictError,
)
from db.models.trip import Trip
from db.repositories import trip_repository
from src.schemas.trip import (
    structure_hard_constraints, unresolved_hard_constraints, planning_review_fields, clarification_questions, ModePreference, IntercityRequirements, IntercityBooking, JourneyDirection,
    ConfirmedTripRequirements,
    LegacyTripRequirements,
    LegacyTripResponse,
    TripConfirmedResponse,
    TripDraftCreate,
    TripDraftResponse,
    TripDraftUpdate,
    TripRequirementsDraft,
    TripRequirementsListResponse,
    TripRequirementsResponse,
    TripStatus,
    apply_trip_requirements_patch,
    confirm_trip_requirements,
)


def _require_trip(db: Session, trip_id: UUID, *, for_update: bool = False, owner: str | None = None) -> Trip:
    trip = trip_repository.get_trip(db, trip_id, for_update=for_update)
    if trip is None or (owner is not None and trip.owner_digest != owner):
        raise TripNotFoundError(trip_id)
    return trip


def _requirements_columns(draft: TripRequirementsDraft) -> dict:
    nested = draft.model_dump(
        mode="json",
        exclude={
            "destination": True, "origin": True, "duration_days": True,
            "travellers": True, "budget": {"amount", "currency"},
        },
    )
    return {
        "destination": draft.destination,
        "origin": draft.origin,
        "duration_days": draft.duration_days,
        "travellers": draft.travellers,
        "total_budget": draft.budget.amount if draft.budget is not None else None,
        "currency": draft.budget.currency if draft.budget is not None else None,
        "requirements": nested,
    }


def _read_requirements(trip: Trip) -> dict:
    if not isinstance(trip.requirements, dict):
        raise StoredTripDataError
    nested = trip.requirements.copy()
    if trip.total_budget is not None:
        budget = nested.get("budget")
        if budget is not None and not isinstance(budget, dict):
            raise StoredTripDataError
        nested["budget"] = {
            **(budget or {}),
            "amount": trip.total_budget,
            "currency": trip.currency,
        }
    return {
        **nested,
        "destination": trip.destination,
        "origin": trip.origin,
        "duration_days": trip.duration_days,
        "travellers": trip.travellers,
    }


def _stored_draft(trip: Trip) -> TripRequirementsDraft:
    try:
        return TripRequirementsDraft.model_validate(_read_requirements(trip))
    except ValidationError:
        raise StoredTripDataError from None


def _stored_legacy(trip: Trip) -> LegacyTripRequirements:
    try:
        return LegacyTripRequirements.model_validate(trip)
    except ValidationError:
        raise StoredTripDataError from None


def _response(trip: Trip) -> TripRequirementsResponse:
    common = {"id": trip.id, "created_at": trip.created_at, "updated_at": trip.updated_at}
    if trip.status == TripStatus.LEGACY_NEEDS_REVIEW:
        legacy = _stored_legacy(trip)
        reasons = ["Confirm the current requirements and covered-expense budget scope."]
        if legacy.currency != "INR":
            reasons.append("The original currency is not INR.")
        if legacy.additional_destinations:
            reasons.append("The original trip includes additional destinations.")
        return LegacyTripResponse(**common, legacy_requirements=legacy, review_reasons=reasons)
    if trip.status == TripStatus.CONFIRMED:
        try:
            requirements = ConfirmedTripRequirements.model_validate(_read_requirements(trip))
        except ValidationError:
            raise StoredTripDataError from None
        return TripConfirmedResponse(**common, requirements=requirements)
    return TripDraftResponse(**common, requirements=_stored_draft(trip))


def _update(db: Session, trip: Trip, changes: dict) -> TripRequirementsResponse:
    trip_repository.update_trip(db, trip, {**changes, "updated_at": datetime.now(UTC)})
    return _response(trip)


def create_trip(db: Session, request: TripDraftCreate, *, owner: str | None = None) -> TripDraftResponse:
    with db.begin():
        now = datetime.now(UTC)
        trip = Trip(
            **_requirements_columns(request.requirements),
            id=uuid4(),
            owner_digest=owner,
            status=TripStatus.DRAFT,
            created_at=now,
            updated_at=now,
        )
        trip_repository.create_trip(db, trip)
        return TripDraftResponse(
            id=trip.id, created_at=now, updated_at=now, requirements=request.requirements
        )


def get_trip(db: Session, trip_id: UUID, *, owner: str | None = None) -> TripRequirementsResponse:
    return _response(_require_trip(db, trip_id, owner=owner))


def list_trips(db: Session, limit: int, offset: int, *, owner: str | None = None) -> TripRequirementsListResponse:
    trips, total = trip_repository.list_trips(db, limit, offset, owner=owner)
    return TripRequirementsListResponse(
        items=[_response(trip) for trip in trips], total=total, limit=limit, offset=offset,
    )


def update_trip(db: Session, trip_id: UUID, changes: TripDraftUpdate, *, owner: str | None = None) -> TripRequirementsResponse:
    with db.begin():
        trip = _require_trip(db, trip_id, for_update=True, owner=owner)
        return _apply_update(db, trip, changes)


def _apply_update(db: Session, trip: Trip, changes: TripDraftUpdate) -> TripRequirementsResponse:
    if trip.status == TripStatus.LEGACY_NEEDS_REVIEW:
        raise TripStateConflictError("Review the legacy requirements before editing this trip.")
    current = _stored_draft(trip)
    try:
        updated = apply_trip_requirements_patch(current, changes)
    except ValidationError as exc:
        raise TripRequirementsValidationError(exc) from None
    if current == updated:
        return _response(trip)
    # Any changed requirements invalidate confirmation of that snapshot.
    return _update(db, trip, {**_requirements_columns(updated), "status": TripStatus.DRAFT})


def review_legacy_trip(db: Session, trip_id: UUID, request: TripDraftCreate, *, owner: str | None = None) -> TripRequirementsResponse:
    with db.begin():
        trip = _require_trip(db, trip_id, for_update=True, owner=owner)
        if trip.status != TripStatus.LEGACY_NEEDS_REVIEW:
            raise TripStateConflictError("Only trips awaiting legacy review can be reviewed.")
        legacy = _stored_legacy(trip)
        return _update(db, trip, {
            **_requirements_columns(request.requirements),
            "status": TripStatus.DRAFT,
            "legacy_snapshot": legacy.model_dump(mode="json"),
        })


def confirm_trip(db: Session, trip_id: UUID, *, owner: str | None = None) -> TripRequirementsResponse:
    with db.begin():
        trip = _require_trip(db, trip_id, for_update=True, owner=owner)
        if trip.status == TripStatus.LEGACY_NEEDS_REVIEW:
            raise TripStateConflictError("Review the legacy requirements before confirming this trip.")
        if trip.status == TripStatus.CONFIRMED:
            return _response(trip)
        draft = structure_hard_constraints(_stored_draft(trip))
        transport = draft.transport
        if transport:
            # Existing bookings supply the actual mode if no preference was given.
            intercity = transport.intercity or IntercityRequirements()
            changes = {}
            for booking in draft.existing_bookings or []:
                if isinstance(booking, IntercityBooking):
                    selected = transport.selected_mode(booking.direction)
                    if selected is None or selected.mode == "no_preference":
                        changes["outbound" if booking.direction == JourneyDirection.OUTBOUND else "return_leg"] = ModePreference(mode=booking.mode)
            if changes:
                transport = transport.model_copy(update={"intercity": intercity.model_copy(update=changes)})
                draft = draft.model_copy(update={"transport": transport})
        if (transport and transport.return_required and transport.intercity
                and transport.intercity.outbound and not transport.intercity.return_leg
                and not any(getattr(booking, "direction", None) == "return" for booking in draft.existing_bookings or [])):
            intercity = transport.intercity.model_copy(update={"return_leg": transport.intercity.outbound})
            draft = draft.model_copy(update={"transport": transport.model_copy(update={"intercity": intercity})})
        missing = planning_review_fields(draft)
        if missing:
            raise TripStateConflictError(clarification_questions(missing), code="requirements_need_review")
        if unresolved_hard_constraints(draft):
            raise TripStateConflictError(
                "A must-have cannot be checked automatically. Use the required room or transport controls "
                "where applicable, or review and explicitly revise the requirement.",
                code="constraints_need_review",
            )
        try:
            confirm_trip_requirements(draft)
        except ValidationError as exc:
            raise TripRequirementsValidationError(exc) from None
        return _update(db, trip, {**_requirements_columns(draft), "status": TripStatus.CONFIRMED})


def delete_trip(db: Session, trip_id: UUID, *, owner: str | None = None) -> None:
    with db.begin():
        trip = _require_trip(db, trip_id, for_update=True, owner=owner)
        trip_repository.delete_trip(db, trip)
