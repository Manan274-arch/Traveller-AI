"""Deterministic INR budget calculation with explicit unknown costs."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
import re

from src.research.executor import ResearchResult
from src.research.evidence import Evidence, ResearchKind
from src.schemas.itinerary import Budget, Expense, GenerationRequest
from src.schemas.trip import (
    AccommodationBooking, ConfirmedTripRequirements, ExactTravelDates, ExpenseCategory as Category,
    ExpenseComponent as Component, ExpenseCoverage, JourneyDirection, booking_component,
)

PAISE = Decimal("0.01")
WEIGHTS = dict(zip(Category, map(Decimal, ("0.35", "0.30", "0.15", "0.20"))))


def _bounds(records: list[Evidence], factors: dict[str, int | Decimal]) -> tuple[Decimal, Decimal, list[str]] | None:
    eligible = [r for r in records if r.calculation_ready and r.currency == "INR"
                and r.low is not None and r.high is not None and r.unit in factors]
    if not eligible:
        return None
    return (min(r.low * factors[r.unit] for r in eligible),
            max(r.high * factors[r.unit] for r in eligible), [r.id for r in eligible])


def calculate_budget(trip: ConfirmedTripRequirements, research: ResearchResult,
                     request: GenerationRequest, *, carried: dict[Component, Expense] | None = None) -> Budget:
    with localcontext() as context:
        context.prec = 100
        return _calculate(trip, research, request, carried=carried)


def _calculate(trip: ConfirmedTripRequirements, research: ResearchResult, request: GenerationRequest, *, carried: dict[Component, Expense] | None = None) -> Budget:
    total = trip.budget.amount
    rate = trip.budget.reserve_rate if trip.budget.reserve_rate is not None else Decimal("0.10")
    ceiling = (total / (1 + rate)).quantize(PAISE, rounding=ROUND_FLOOR)
    allocations = request.allocations
    if allocations is None:
        allocations = {cat: (ceiling * w).quantize(PAISE, rounding=ROUND_FLOOR) for cat, w in WEIGHTS.items()}
        allocations[Category.FOOD] += ceiling - sum(allocations.values())
    elif set(allocations) != set(Category) or sum(allocations.values()) != ceiling or any(
        value != value.quantize(PAISE) for value in allocations.values()
    ):
        raise ValueError("allocations_must_match_planned_spending")
    days, people = trip.duration_days, trip.travellers
    confirmed = {cost.component: cost for cost in trip.confirmed_expenses}
    bookings = {booking_component(item): item for item in trip.existing_bookings}
    expenses = []

    def add(component, bounds=None, notes=(), *, applicable=True, remaining=False):
        known = confirmed.get(component)
        if known and known.coverage == ExpenseCoverage.FULL:
            expenses.append(Expense(component=component, status="confirmed", low=known.amount,
                                    high=known.amount, confirmed=known.amount))
        elif known or component in bookings:
            amount = known.amount if known else Decimal(0)
            if remaining and bounds:
                low, high, ids = bounds
                expenses.append(Expense(component=component, status="partial", low=amount + low,
                                        high=amount + high, confirmed=amount, evidence_ids=ids,
                                        assumptions=list(notes)))
            else:
                expenses.append(Expense(component=component, status="partial", confirmed=amount,
                                        assumptions=["The uncovered amount is unknown."]))
        elif not applicable:
            expenses.append(Expense(component=component, status="not_applicable", low=0, high=0))
        elif bounds:
            low, high, ids = bounds
            expenses.append(Expense(component=component, status="estimated",
                                    low=low.quantize(PAISE, rounding=ROUND_FLOOR),
                                    high=high.quantize(PAISE, rounding=ROUND_CEILING),
                                    evidence_ids=ids, assumptions=list(notes)))
        elif carried and component in carried:
            expenses.append(carried[component])
        else:
            expenses.append(Expense(component=component, status="unknown", assumptions=list(notes)))

    lodging = trip.accommodation
    nights = lodging.stay_nights if lodging and lodging.stay_nights is not None else max(days - 1, 0)
    rooms = lodging.room_count if lodging else None
    lodging_notes = [] if lodging and lodging.stay_nights is not None else ["Assumed one night fewer than trip days."]
    booking = bookings.get(Component.ACCOMMODATION)
    lodging_cost = confirmed.get(Component.ACCOMMODATION)
    covered_nights = ((booking.check_out - booking.check_in).days
                      if isinstance(booking, AccommodationBooking) and booking.check_in and booking.check_out
                      and isinstance(trip.travel_dates, ExactTravelDates)
                      and 0 <= (booking.check_in - trip.travel_dates.start_date).days
                      < (booking.check_out - trip.travel_dates.start_date).days <= nights
                      and lodging_cost and lodging_cost.booking_id == booking.id else None)
    cost_nights = max(0, nights - covered_nights) if covered_nights is not None else nights
    room_factors = {"per_property_night": cost_nights}
    if rooms:
        room_factors["per_room_night"] = cost_nights * rooms
    if lodging and lodging.room_type == "shared":
        room_factors["per_bed_night"] = cost_nights * people
    rates = research.categories.category_rates
    if lodging and lodging.category:
        category = lodging.category.value.replace("_", "-")
        labels = {entity.id: entity.name.casefold() for entity in research.evidence.entities}
        rates = [record for record in rates if labels.get(record.entity_id, "").startswith(category + " ")]
    lodging_bounds = _bounds(rates, room_factors)
    if not lodging_bounds and covered_nights is not None and cost_nights and carried:
        original = carried.get(Component.ACCOMMODATION)
        if original and original.low is not None and original.high is not None:
            share = Decimal(cost_nights) / nights
            lodging_bounds = (
                (original.low * share).quantize(PAISE, rounding=ROUND_FLOOR),
                (original.high * share).quantize(PAISE, rounding=ROUND_CEILING), original.evidence_ids,
            )
            lodging_notes.extend(original.assumptions)
            lodging_notes.append("Prorated the lodging estimate across uncovered nights.")
    if lodging_bounds is None and rooms == 1 and lodging and lodging.room_type == "private":
        nightly = [
            record for record in rates
            if record.unit == "per_night"
            and re.search(r"\b(?:budget|mid[- ]range|premium)\s+(?:hotels?|guesthouses?)\b",
                          record.applicability.condition, re.I)
            and not re.search(r"\b(?:dorm\w*|beds?|bunks?|shared|per person|per adult|per guest)\b",
                              record.applicability.condition, re.I)
        ]
        lodging_bounds = _bounds(nightly, {"per_night": cost_nights})
        if lodging_bounds:
            lodging_notes.append("Used one nightly hotel-category rate for the requested room; confirm the rate basis.")
    add(Component.ACCOMMODATION, lodging_bounds,
        lodging_notes, applicable=nights > 0, remaining=covered_nights is not None and cost_nights > 0)

    vehicle = trip.transport.vehicle

    def fuel(distance_km):
        if (distance_km is None or not vehicle or not vehicle.mileage_km_per_litre
                or vehicle.fuel_price_inr_per_litre is None):
            return None
        cost = distance_km / vehicle.mileage_km_per_litre * vehicle.fuel_price_inr_per_litre
        return cost, cost, []

    for side, kind, component in (
        (JourneyDirection.OUTBOUND, ResearchKind.OUTBOUND, Component.OUTBOUND_INTERCITY),
        (JourneyDirection.RETURN, ResearchKind.RETURN, Component.RETURN_INTERCITY),
    ):
        applicable = side == JourneyDirection.OUTBOUND or trip.transport.return_required
        preference = trip.transport.selected_mode(side)
        evidence = research.categories.intercity.get(kind)
        mode = preference.mode if preference else None
        if mode == "own_car":
            route = research.road_routes.get(kind)
            result = fuel(Decimal(str(route.distance_m)) / 1000 if route
                          and route.status == "verified_network" and route.distance_m is not None else None)
            notes = ["Fuel only. Unconfirmed tolls and parking are excluded."]
            if side == JourneyDirection.OUTBOUND and result:
                fixed = (vehicle.tolls_inr or 0) + (vehicle.parking_inr or 0)
                if fixed:
                    result = (result[0] + fixed, result[1] + fixed, result[2])
                    notes.append("User-entered trip tolls and parking are counted once in the outbound bucket.")
        else:
            factors = {"per_traveller_direction": people, "per_vehicle_direction": 1}
            if request.one_ticket_per_traveller:
                factors["per_ticket_direction"] = people
            result = _bounds([item for item in evidence.fares if item.applicability.mode == mode], factors) if evidence else None
            notes = ["Assumed one ticket per traveller where the source prices per ticket."] if request.one_ticket_per_traveller else []
        add(component, result, notes, applicable=applicable)

    modes = set(trip.transport.local_modes or ())
    if modes == {"walking"} and not (vehicle and vehicle.use_locally):
        add(Component.LOCAL_TRANSPORT, (Decimal(0), Decimal(0), []), ["Walking has zero direct cost."])
    elif vehicle and vehicle.use_locally and modes <= {"walking"}:
        km = request.local_vehicle_km_per_day
        add(Component.LOCAL_TRANSPORT, fuel(km * days) if km else None,
            [f"Assumed {km} km of local driving per day."] if km else
            ["Local fuel requires distance for all planned journeys."])
    else:
        factors = {"per_traveller_day": people * days, "per_group_day": days}
        notes = []
        if modes and modes <= {"walking", "hired_taxi", "rental_car"}:
            factors["per_vehicle_day"] = days
        if request.local_rides_per_traveller_per_day and modes & {"public_transport", "auto_rickshaw"}:
            factors["per_ride"] = request.local_rides_per_traveller_per_day * people * days
            notes.append(f"Assumed {request.local_rides_per_traveller_per_day} rides per person per day.")
        if modes <= {"walking", "hired_taxi"} and "hired_taxi" in modes:
            if request.local_vehicle_km_per_day:
                factors["per_kilometre"] = request.local_vehicle_km_per_day * days
                notes.append(f"Assumed {request.local_vehicle_km_per_day} taxi kilometres per day.")
            if request.local_vehicle_packages_per_day:
                factors["per_vehicle_package"] = request.local_vehicle_packages_per_day * days
                notes.append(f"Assumed {request.local_vehicle_packages_per_day} vehicle packages per day.")
        local = [item for item in research.categories.local_transport
                 if not item.package or (item.package.capacity is not None and item.package.capacity >= people
                     and item.package.kilometres is not None and request.local_vehicle_km_per_day is not None
                     and request.local_vehicle_packages_per_day is not None
                     and item.package.kilometres * request.local_vehicle_packages_per_day >= request.local_vehicle_km_per_day)]
        add(Component.LOCAL_TRANSPORT, _bounds(local, factors), notes)
    add(Component.FOOD, _bounds(research.categories.food,
                               {"per_traveller_day": days * people, "per_group_day": days}))

    confirmed_total = sum((expense.confirmed for expense in expenses), Decimal(0))
    low = sum((expense.low if expense.low is not None else expense.confirmed for expense in expenses), Decimal(0))
    complete = all(expense.high is not None for expense in expenses)
    known_high = sum((expense.high if expense.high is not None else expense.confirmed
                      for expense in expenses), Decimal(0))
    high = known_high if complete else None
    assessment = ("over_budget" if low > total else "incomplete" if high is None else
                  "potential_overrun" if high > total else "within_budget")
    return Budget(total=total, contingency_rate=rate, planned_spending=ceiling, reserved_budget=total-ceiling,
                  allocations=allocations, expenses=expenses, confirmed_total=confirmed_total,
                  remaining_budget=total-confirmed_total, known_low=low, known_high=known_high, estimated_high=high,
                  complete=complete, assessment=assessment)
