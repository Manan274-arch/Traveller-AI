"""Apply scoped changes to an immutable itinerary snapshot."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from threading import Lock
from time import monotonic, perf_counter

import httpx
from pydantic import ValidationError
from sqlalchemy.orm import Session

from db.repositories import itinerary_repository
from db.repositories.research_quota import QuotaStore, RunQuotaError
from db.repositories.research_store import ResearchStore
from db.session import SessionLocal
from src.core.config import ProviderSettings
from src.core.exceptions import TripRequirementsValidationError, TripStateConflictError
from src.planning.budget import calculate_budget, compatible_planning_rates, planning_rate_keys
from src.planning.schedule import Composition, _window, schedule, validate
from src.research.evidence import ClaimType, EvidencePool, ResearchKind
from src.research.executor import AccommodationCandidate, IntercityEvidence, ResearchCategories, ResearchResult, food_style, more_accommodation, requested_class
from src.schemas.itinerary import Candidates, GenerationRequest, GenerationResult, LocalUsage
from src.schemas.refinement import (
    AccommodationReplacement, Allocation, AttractionReplacement, DaySchedule, DurationChange, Expenses,
    LocalTransport, LocalUsageChange, PaceChange, Refinement, RefinementResult, RequirementsChange, Vehicle,
)
from src.schemas.trip import (
    ExpenseComponent, JourneyDirection, TripDraftUpdate, TripStatus, apply_trip_requirements_patch, confirm_trip_requirements,
)
from src.services import trip_service
from src.tools.providers import Providers


# Follow-up discovery is transient. The itinerary persists only selected or returned
# itinerary alternatives through the existing snapshot contract.
_discoveries: dict[tuple, tuple[float, list[AccommodationCandidate]]] = {}
_discovery_lock = Lock()


def _discovered(trip_id, version, new=()):
    with _discovery_lock:
        now = monotonic()
        for key, (expires, _) in list(_discoveries.items()):
            if now >= expires:
                del _discoveries[key]
        key = (trip_id, version)
        previous = _discoveries.get(key, (0, []))[1]
        if new:
            ids = {item.provider_id for item in previous}
            _discoveries[key] = (now + 1800, [*previous, *(item for item in new if item.provider_id not in ids)])
        return previous


def current_version(db, trip_id, owner, expected=None, *, lock=False):
    trip = trip_service._require_trip(db, trip_id, owner=owner, for_update=lock)
    current = itinerary_repository.retrieve(db, trip_id)
    if current is None or current.itinerary is None:
        raise TripStateConflictError("Generate an itinerary before modifying it.")
    if expected is not None and current.version != expected:
        raise TripStateConflictError("The itinerary version is stale. Refresh before retrying.", code="stale_version")
    return trip, current


def discover(db, trip_id, owner):
    with db.begin():
        _, current = current_version(db, trip_id, owner)
        plan = current.itinerary
        previous = [item for item in [plan.accommodation, *plan.accommodation_alternatives] if item]
        previous.extend(_discovered(trip_id, current.version))
    config = ProviderSettings()
    page = more_accommodation(plan.requirements, plan.destination, previous, [],
                              QuotaStore(SessionLocal), ResearchStore(SessionLocal,
                                  retention_enabled=config.research_retention_enabled), settings=config)
    if page.candidates:
        with db.begin():
            current_version(db, trip_id, owner, current.version, lock=True)
            _discovered(trip_id, current.version, page.candidates)
    return page


def _patch(action, requirements):
    if isinstance(action, Expenses):
        incoming = {expense.component: expense for expense in action.expenses}
        if len(incoming) != len(action.expenses) or incoming.keys() & action.remove_components:
            raise TripStateConflictError("Specify one operation per expense component.")
        merged = {
            expense.component: expense for expense in requirements.confirmed_expenses
            if expense.component not in action.remove_components
        }
        merged.update(incoming)
        return {"confirmed_expenses": list(merged.values())}
    if isinstance(action, Allocation) and "reserve_rate" in action.model_fields_set:
        return {"budget": {"reserve_rate": action.reserve_rate}}
    if isinstance(action, Vehicle):
        values = action.vehicle.model_dump(exclude_unset=True)
        if "use_locally" in values or "fuel_type" in values:
            raise TripStateConflictError("Confirm vehicle usage or fuel type changes through trip requirements.")
        return {"transport": {"vehicle": values}} if values else {}
    if isinstance(action, PaceChange):
        return {"preferences": {"pace": action.pace}}
    if isinstance(action, DurationChange):
        if requirements.duration_days == action.duration_days:
            return {}
        if requirements.existing_bookings or any(
            e.component in {ExpenseComponent.ACCOMMODATION, ExpenseComponent.LOCAL_TRANSPORT,
                            ExpenseComponent.FOOD} for e in requirements.confirmed_expenses
        ):
            raise TripStateConflictError("Review existing bookings and confirmed expenses before changing duration.")
        lodging = requirements.accommodation
        if lodging and lodging.stay_nights not in {None, 0, requirements.duration_days - 1}:
            raise TripStateConflictError("Clarify lodging nights before changing duration.")
        patch = {"duration_days": action.duration_days}
        if lodging and lodging.stay_nights:
            nights = action.duration_days - 1
            patch["accommodation"] = {"stay_nights": nights}
            if not nights:
                patch["accommodation"]["room_count"] = None
        return patch
    if isinstance(action, LocalTransport):
        return {"transport": {"local_modes": action.modes}}
    return {}


def refine(db: Session, trip_id, owner, action: Refinement, *, progress=lambda stage: None):
    started = perf_counter()
    progress("requirements_validation")
    with db.begin():
        trip, current = current_version(db, trip_id, owner, action.expected_version, lock=True)
        if isinstance(action, RequirementsChange):
            if trip_service._stored_draft(trip).model_dump() != current.itinerary.requirements.model_dump():
                raise TripStateConflictError("Resolve the pending trip edits before refining this itinerary.")
            try:
                draft = apply_trip_requirements_patch(current.itinerary.requirements, action.changes)
            except ValidationError as exc:
                raise TripRequirementsValidationError(exc) from None
            if draft.model_dump() == current.itinerary.requirements.model_dump():
                return RefinementResult(status="unchanged", result=current)
            trip_service._update(db, trip, {
                **trip_service._requirements_columns(draft), "status": TripStatus.DRAFT,
            })
            return RefinementResult(status="confirmation_required", detail="Review and confirm the changed trip requirements.")
        if trip.status != TripStatus.CONFIRMED or trip_service._stored_draft(trip).model_dump() != current.itinerary.requirements.model_dump():
            raise TripStateConflictError("Resolve the pending trip edits before refining this itinerary.")
        timestamp = trip.updated_at
        discovered = (_discovered(trip_id, current.version)
                      if isinstance(action, AccommodationReplacement) else [])
    plan = current.itinerary
    try:
        updated = confirm_trip_requirements(apply_trip_requirements_patch(
            plan.requirements, TripDraftUpdate.model_validate({"requirements": _patch(action, plan.requirements)}),
        ))
    except ValidationError as exc:
        raise TripRequirementsValidationError(exc) from None
    request = current.calculation_inputs or GenerationRequest()
    if isinstance(action, Allocation):
        request = request.model_copy(update={"allocations": action.allocations})
    if isinstance(action, LocalUsageChange):
        request = request.model_copy(update=action.usage.model_dump())
    reschedule = isinstance(action, (AttractionReplacement, AccommodationReplacement, DaySchedule))
    reschedule |= updated != plan.requirements and isinstance(action, (PaceChange, LocalTransport, DurationChange))
    baseline = current.estimate_baseline or {
        e.component: e for e in plan.budget.expenses if e.status == "estimated" or (e.status == "partial" and e.confirmed == 0 and e.low is not None)
    }
    carried = dict(baseline)
    if isinstance(action, LocalUsageChange):
        carried.pop(ExpenseComponent.LOCAL_TRANSPORT, None)
    if isinstance(action, LocalTransport) and updated.transport.local_modes != plan.requirements.transport.local_modes:
        carried.pop(ExpenseComponent.LOCAL_TRANSPORT, None)
    if isinstance(action, Vehicle) and updated != plan.requirements:
        for side, key in (("outbound", ExpenseComponent.OUTBOUND_INTERCITY), ("return", ExpenseComponent.RETURN_INTERCITY)):
            if any(j.direction == side and j.mode == "own_car" for j in plan.intercity):
                carried.pop(key, None)
        if updated.transport.vehicle and updated.transport.vehicle.use_locally:
            carried.pop(ExpenseComponent.LOCAL_TRANSPORT, None)
    if isinstance(action, DurationChange) and updated != plan.requirements:
        for key in (ExpenseComponent.ACCOMMODATION, ExpenseComponent.LOCAL_TRANSPORT, ExpenseComponent.FOOD):
            estimate = carried.pop(key, None)
            if not estimate or estimate.low is None or estimate.high is None or estimate.evidence_ids:
                continue
            old_days = plan.requirements.duration_days
            new_days = updated.duration_days
            if key == ExpenseComponent.ACCOMMODATION:
                old_days -= 1
                new_days -= 1
            if old_days and new_days:
                multiplier = Decimal(new_days) / old_days
                carried[key] = estimate.model_copy(update={
                    "low": (estimate.low * multiplier).quantize(Decimal("0.01"), rounding=ROUND_FLOOR),
                    "high": (estimate.high * multiplier).quantize(Decimal("0.01"), rounding=ROUND_CEILING),
                    "assumptions": [*estimate.assumptions, "Scaled the previous indicative estimate for the new duration."],
                })
    local_price_basis = (current.local_price_basis
                         if updated.transport.local_modes == plan.requirements.transport.local_modes else [])
    price_basis = current.price_basis or EvidencePool()
    if (updated.origin != plan.requirements.origin or updated.destination != plan.requirements.destination
            or updated.travel_dates != plan.requirements.travel_dates):
        price_basis = EvidencePool()
        local_price_basis = []
    entities = {row.id: row.kind for row in price_basis.entities}
    categories = ResearchCategories(
        local_transport=local_price_basis,
        category_rates=[row for row in price_basis.evidence if row.claim == ClaimType.ACCOMMODATION_PRICE],
        food=[row for row in price_basis.evidence if row.claim == ClaimType.FOOD_PRICE],
        intercity={kind: IntercityEvidence(
            fares=[row for row in price_basis.evidence if row.claim == ClaimType.INTERCITY_PRICE
                   and entities.get(row.entity_id) == kind])
            for kind in (ResearchKind.OUTBOUND, ResearchKind.RETURN)},
    )
    research = ResearchResult(destination_context=plan.destination, evidence=price_basis,
                              categories=categories, road_routes={
        ResearchKind.OUTBOUND if j.direction == "outbound" else ResearchKind.RETURN: j.road_route
        for j in plan.intercity if j.road_route
    })
    rates = compatible_planning_rates(plan.planning_rates, planning_rate_keys(updated, request))
    scope_changed = (
        updated.origin != plan.requirements.origin or updated.destination != plan.requirements.destination
        or updated.travel_dates != plan.requirements.travel_dates
    )
    if scope_changed:
        rates = []
    elif updated.accommodation and plan.requirements.accommodation and (
        updated.accommodation.category != plan.requirements.accommodation.category
        or updated.accommodation.room_type != plan.requirements.accommodation.room_type
    ):
        rates = [rate for rate in rates if rate.component != ExpenseComponent.ACCOMMODATION]
    for direction, component in (
        (JourneyDirection.OUTBOUND, ExpenseComponent.OUTBOUND_INTERCITY),
        (JourneyDirection.RETURN, ExpenseComponent.RETURN_INTERCITY),
    ):
        if (updated.transport.selected_mode(direction) != plan.requirements.transport.selected_mode(direction)
                or requested_class(updated) != requested_class(plan.requirements)):
            rates = [rate for rate in rates if rate.component != component]
    if (food_style(updated) != food_style(plan.requirements)
            or updated.preferences.notes != plan.requirements.preferences.notes
            or updated.preferences.comfort != plan.requirements.preferences.comfort):
        rates = [rate for rate in rates if rate.component != ExpenseComponent.FOOD]
    for component, expense in list(carried.items()):
        if expense.planning_rates:
            if not all(rate in rates for rate in expense.planning_rates) or updated != plan.requirements:
                carried.pop(component)
    progress("budget_calculation")
    try:
        budget = calculate_budget(updated, research, request, carried=carried, itinerary_days=plan.days, planning_rates=rates)
    except ValueError:
        raise TripStateConflictError("Allocations must match planned spending in paise.") from None
    next_plan = plan.model_copy(update={"requirements": updated, "budget": budget, "planning_rates": rates})
    usage = {}
    if reschedule:
        progress("routing_and_scheduling")
        try:
            with QuotaStore(SessionLocal).run(refinement=True) as meter, httpx.Client() as client:
                providers = Providers(client, ProviderSettings(), meter)
                next_plan = _reschedule(next_plan, research, action, discovered, providers)
                if (updated.transport.vehicle and updated.transport.vehicle.use_locally
                        and [day.routes for day in next_plan.days] != [day.routes for day in plan.days]):
                    carried.pop(ExpenseComponent.LOCAL_TRANSPORT, None)
                    next_plan.budget = calculate_budget(updated, research, request, carried=carried,
                                                        itinerary_days=next_plan.days, planning_rates=rates)
                for operation, seconds, _, _ in providers.attempts:
                    row = usage.setdefault(operation.value, {"requests": 0, "seconds": 0.0})
                    row["requests"] += 1
                    row["seconds"] += seconds
        except RunQuotaError:
            raise TripStateConflictError("Refinement quota is currently unavailable.", code="quota_exhausted") from None

    progress("validation")
    issues = validate(next_plan)
    if any(issue.blocking for issue in [*next_plan.issues, *issues]):
        return RefinementResult(status="clarification_required", detail="The requested change cannot fit the trip schedule.")
    if next_plan == plan and request == (current.calculation_inputs or GenerationRequest()):
        return RefinementResult(status="unchanged", result=current)
    baseline = {**carried, **{e.component: e for e in next_plan.budget.expenses if e.status == "estimated" or (e.status == "partial" and e.confirmed == 0 and e.low is not None)}}
    result = GenerationResult(
        status="generated" if next_plan.budget.complete else "budget_incomplete", itinerary=next_plan,
        calculation_inputs=request, price_basis=price_basis, estimate_baseline=baseline, usage=usage, latency_seconds=perf_counter()-started,
        local_usage=LocalUsage.model_validate(request.model_dump(include=set(LocalUsage.model_fields))),
        local_price_basis=local_price_basis,
    )
    progress("persistence")
    with db.begin():
        trip, _ = current_version(db, trip_id, owner, action.expected_version, lock=True)
        if trip.updated_at != timestamp:
            raise TripStateConflictError("Trip requirements changed during refinement.")
        if updated != plan.requirements:
            trip_service._update(db, trip, trip_service._requirements_columns(updated))
        saved = itinerary_repository.save(db, trip_id, result)
    return RefinementResult(status="modified" if next_plan.budget.complete else "budget_incomplete", result=saved)


def _reschedule(plan, research, action, discovered, providers):
    selected = [[a.attraction.id for a in day.activities if a.attraction] for day in plan.days]
    visits = {a.attraction.id: a.attraction for day in plan.days for a in day.activities if a.attraction}
    alternatives = {a.id: a for a in plan.attraction_alternatives}
    visits.update(alternatives)
    hotels = [hotel for hotel in [plan.accommodation, *plan.accommodation_alternatives, *discovered] if hotel]
    hotels = list({hotel.provider_id: hotel for hotel in hotels}.values())
    hotel_id = plan.accommodation.provider_id if plan.accommodation else None
    days = None
    if isinstance(action, AttractionReplacement):
        index = next((i for i, day in enumerate(selected) if action.attraction_id in day), None)
        if index is None or action.alternative_id not in alternatives:
            raise TripStateConflictError("Select a scheduled attraction and an existing alternative.")
        selected[index] = [action.alternative_id if ref == action.attraction_id else ref for ref in selected[index]]
        days = {index + 1}
    elif isinstance(action, AccommodationReplacement):
        if action.alternative_id not in {hotel.provider_id for hotel in hotels}:
            raise TripStateConflictError("Select a verified accommodation candidate.")
        if any(booking.kind == "accommodation" for booking in plan.requirements.existing_bookings):
            raise TripStateConflictError("Review the confirmed lodging booking before replacing accommodation.")
        hotel_id = action.alternative_id
    elif isinstance(action, DurationChange):
        old_duration = len(selected)
        new_duration = plan.requirements.duration_days
        first_changed = min(old_duration, new_duration)
        selected = selected[:new_duration] + [[] for _ in range(max(0, new_duration - old_duration))]
        eligible = [ref for ref in visits if all(ref not in day for day in selected)]
        required = []
        for i in range(first_changed - 1, new_duration):
            start, end = _window(plan.requirements, i + 1, plan.intercity)
            if not selected[i] and end - start >= 300:
                required.append(i)
        if len(required) > len(eligible):
            raise TripStateConflictError("The verified attraction pool cannot cover the added sightseeing days.")
        for index, ref in zip(required, eligible):
            selected[index].append(ref)
        days = set(range(first_changed, new_duration + 1))
    elif isinstance(action, DaySchedule):
        if action.day > len(selected) or len(set(action.attraction_ids)) != len(action.attraction_ids):
            raise TripStateConflictError("Specify a valid day and unique attraction IDs.")
        permitted = set(selected[action.day - 1]) | alternatives.keys()
        if not set(action.attraction_ids) <= permitted:
            raise TripStateConflictError("This change would affect another day. Review it before proceeding.")
        selected[action.day - 1] = action.attraction_ids
        days = {action.day}
    refs = {ref: str(i) for i, ref in enumerate(visits, 1)}
    proposal = Composition(
        days=[[refs[ref] for ref in day] for day in selected],
        accommodation_id=next((str(i) for i, hotel in enumerate(hotels, 1) if hotel.provider_id == hotel_id), None),
    )
    result = schedule(
        plan.requirements, research, Candidates(attractions=list(visits.values()), accommodation=hotels),
        proposal, providers, plan.budget, previous_plan=plan, reschedule_days=days,
        fixed_assignments=not isinstance(action, PaceChange),
    )
    refreshed = {"provisional_schedule", "hotel_requirements_unverified", "road_proxy"}
    for issue in plan.issues:
        if issue.code in refreshed:
            continue
        if issue.code in {"route_unverified", "accommodation_return_unscheduled"}:
            if days is None or any(issue.detail.startswith(f"Day {day}:") for day in days):
                continue
            if not any(issue.detail.startswith(f"Day {day}:") for day in range(1, len(result.days) + 1)):
                continue
        if issue not in result.issues:
            result.issues.append(issue)
    if not isinstance(action, PaceChange):
        actual = [[a.attraction.id for a in day.activities if a.attraction] for day in result.days]
        if selected != actual:
            raise TripStateConflictError("Some visits do not fit the affected day. Adjust the schedule and retry.")
    return result
