"""Deterministic INR budget calculation with explicit unknown costs."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
import re

from pydantic import BaseModel, ConfigDict, ValidationError
from src.tools.providers import Providers, ProviderError, structured_reservation

from src.research.executor import ResearchResult, food_style, preference_text, requested_class
from src.research.evidence import ClaimType, Evidence, ResearchKind, SourceType
from src.research.geography import normalized
from src.research.interpretation import plausible_price
from src.schemas.itinerary import Budget, Expense, GenerationRequest, PlanningRate
from src.schemas.trip import (
    AccommodationBooking, ConfirmedTripRequirements, ExactTravelDates, ExpenseCategory as Category,
    ExpenseComponent as Component, ExpenseCoverage, JourneyDirection, booking_component,
)

PAISE = Decimal("0.01")
WEIGHTS = dict(zip(Category, map(Decimal, ("0.35", "0.30", "0.15", "0.20"))))


def _bounds(records, factors, research, notes, *, allow_observation=False):
    """Prefer one comparable cohort and decline disjoint peer ranges."""
    eligible = [item for item in records if (item.calculation_ready or allow_observation)
                and item.currency == "INR" and item.unit in factors
                and item.low is not None and item.high is not None
                and item.low.is_finite() and item.high.is_finite() and 0 <= item.low <= item.high]
    if not eligible:
        return None
    ranks = {SourceType.OFFICIAL: 0, SourceType.OPERATOR: 1, SourceType.LISTING: 2,
             SourceType.GUIDE: 3, SourceType.OTHER: 4}
    source_ranks = {source.id: ranks[source.source_type] for source in research.evidence.sources}
    def score(item):
        scope = item.applicability
        return (not bool(scope.valid_from and scope.valid_to), scope.occupancy is None,
                source_ranks.get(item.source_id, 5), list(factors).index(item.unit))
    best = min(map(score, eligible))
    peers = [item for item in eligible if score(item) == best]
    def conditions(item):
        scope = item.applicability
        return (scope.taxes_included, scope.booking_fees_included, scope.breakfast_included,
                scope.spending_style, scope.service_class, scope.local_mode, tuple(scope.dietary), item.package)
    first = peers[0]
    if any(conditions(item) != conditions(first) for item in peers[1:]):
        notes.append("Comparable prices report different conditions. A combined range is unavailable.")
        return None
    if max(item.low for item in peers) > min(item.high for item in peers) * Decimal("1.20"):
        notes.append("Comparable prices disagree. A combined range is unavailable.")
        return None
    unit = first.unit
    low, high = min(item.low for item in peers), max(item.high for item in peers)
    quantity = factors[unit]
    display_quantity = quantity.quantize(PAISE).normalize() if isinstance(quantity, Decimal) else quantity
    notes.append(f"INR {low} to {high} {unit.replace('_', ' ')} × {format(display_quantity, 'f') if isinstance(display_quantity, Decimal) else display_quantity}.")
    scope = first.applicability
    if scope.taxes_included is not None:
        notes.append("Taxes included." if scope.taxes_included else "Taxes excluded. The applicable amount is unavailable.")
    if scope.booking_fees_included is not None:
        notes.append("Booking fees included." if scope.booking_fees_included else "Booking fees excluded. The applicable amount is unavailable.")
    if scope.breakfast_included:
        notes.append("The tariff includes breakfast. This does not establish meals for the selected property.")
    if first.package and first.package.additional_charges:
        notes.append(first.package.additional_charges)
    return low * quantity, high * quantity, [item.id for item in peers]


def _location_matches(value, expected):
    return normalized(value.split(",")[0]) == normalized(expected.split(",")[0])


def _covers_dates(record, start, end):
    scope = record.applicability
    if scope.valid_from is None and scope.valid_to is None:
        return True
    return bool(start and end and scope.valid_from and scope.valid_to
                and scope.valid_from <= start <= end <= scope.valid_to)


def _sum_bounds(parts):
    return (sum(part[0] for part in parts), sum(part[1] for part in parts),
            list(dict.fromkeys(ref for part in parts for ref in part[2]))) if parts else None


def verified_km(route):
    if route and route.status == "verified_network" and route.profile == "driving-car" and route.distance_m is not None:
        distance = Decimal(str(route.distance_m))
        if distance.is_finite() and distance > 0:
            return distance / 1000
    return None


def lodging_quantities(trip):
    lodging = trip.accommodation
    nights = lodging.stay_nights if lodging and lodging.stay_nights is not None else max(trip.duration_days - 1, 0)
    # Default to two adults per room only when the user did not specify a count.
    rooms = lodging.room_count if lodging and lodging.room_count else (trip.travellers + 1) // 2
    return nights, rooms if nights else 0


def planning_rate_keys(trip, request):
    """Admissible unit bases for the explicitly selected travel and usage inputs."""
    keys = set()
    lodging = trip.accommodation
    nights, _ = lodging_quantities(trip)
    if nights:
        keys.add((Component.ACCOMMODATION, "per_bed_night" if lodging and lodging.room_type == "shared" and not lodging.room_count else "per_room_night", None))
    if request.meal_counts_per_traveller is not None or any(
        isinstance(booking, AccommodationBooking) and booking.breakfast_included
        for booking in trip.existing_bookings
    ):
        counts = request.meal_counts_per_traveller
        if counts is None:
            counts = dict.fromkeys(("breakfast", "lunch", "dinner"), 1)
        keys.update((Component.FOOD, "per_meal", meal) for meal, count in counts.items() if count)
    else:
        keys.add((Component.FOOD, "per_traveller_day", None))
    vehicle = trip.transport.vehicle
    for side, component in ((JourneyDirection.OUTBOUND, Component.OUTBOUND_INTERCITY),
                            (JourneyDirection.RETURN, Component.RETURN_INTERCITY)):
        if side == JourneyDirection.RETURN and not trip.transport.return_required:
            continue
        selected = trip.transport.selected_mode(side)
        if not selected:
            continue
        if selected.mode == "own_car":
            if vehicle and vehicle.fuel_type in {"petrol", "diesel"} and vehicle.mileage_km_per_litre and vehicle.fuel_price_inr_per_litre is None:
                keys.add((component, "per_litre", vehicle.fuel_type))
            if vehicle and vehicle.tolls_inr is None:
                keys.add((component, "per_vehicle_direction", None))
        elif selected.mode in {"train", "bus", "flight"}:
            keys.add((component, "per_traveller_direction", None))
        elif selected.mode == "hired_taxi":
            keys.add((component, "per_vehicle_direction", None))
    modes = set(trip.transport.local_modes or ()) - {"walking"}
    if vehicle and vehicle.use_locally:
        if modes:
            keys.add((Component.LOCAL_TRANSPORT, "per_traveller_day", None))
        if not modes and vehicle.fuel_type in {"petrol", "diesel"} and vehicle.mileage_km_per_litre and vehicle.fuel_price_inr_per_litre is None:
            keys.add((Component.LOCAL_TRANSPORT, "per_litre", vehicle.fuel_type))
    elif modes == {"public_transport"}:
        if request.local_public_transport_service and request.local_rides_per_traveller_per_day:
            keys.add((Component.LOCAL_TRANSPORT, "per_ride", request.local_public_transport_service))
        else:
            keys.add((Component.LOCAL_TRANSPORT, "per_traveller_day", None))
    elif modes in ({"hired_taxi"}, {"rental_car"}, {"auto_rickshaw"}) and request.local_vehicle_count:
        keys.add((Component.LOCAL_TRANSPORT, "per_vehicle_day", next(iter(modes))))
    elif modes or not trip.transport.local_modes:
        # An all-local-travel daily estimate, not a sum of individually assumed rides.
        keys.add((Component.LOCAL_TRANSPORT, "per_traveller_day", None))
    excluded = {cost.component for cost in trip.confirmed_expenses if cost.coverage == ExpenseCoverage.FULL}
    excluded.update(booking_component(item) for item in trip.existing_bookings
                    if not isinstance(item, AccommodationBooking))
    return {key for key in keys if key[0] not in excluded}


def planning_rate_key(rate):
    return (rate.component, rate.unit, rate.fuel_type or rate.meal_type or rate.local_service)


def compatible_planning_rates(rates, keys):
    grouped = {}
    duplicates = set()
    for rate in rates or ():
        key = planning_rate_key(rate)
        subtype_count = sum(value is not None for value in (rate.fuel_type, rate.meal_type, rate.local_service))
        if (key not in keys or subtype_count > 1 or not plausible_price(rate.unit, rate.low, rate.high)
                or rate.high > 20 * rate.low):
            continue
        if re.search(r"https?://|www\.|book(?:ing)? (?:confirmed|available)|(?:hotel|resort) [A-Z]", rate.assumption):
            continue
        if key in grouped:
            duplicates.add(key)
        grouped[key] = rate
    return [rate for key, rate in grouped.items() if key not in duplicates]


class RateQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    low: Decimal
    high: Decimal


class PlanningEstimates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rates: list[RateQuote]


def estimate_missing_rates(providers: Providers, trip: ConfirmedTripRequirements, request: GenerationRequest,
                           budget: Budget, research: ResearchResult, *, existing=(), itinerary_days=None):
    """At most one compact AI budget call, independent of the sightseeing prompt.

    The server defines every admissible rate key, unit and scope. The model only
    supplies a range. No budget amount, live availability or source claims.
    """
    keys = planning_rate_keys(trip, request)
    already = {planning_rate_key(rate) for rate in compatible_planning_rates(existing, keys)}
    missing = {expense.component: expense for expense in budget.expenses
               if expense.status in {"unknown", "partial"}}
    wanted = []
    for key in sorted(keys - already, key=lambda value: (str(value[0]), value[1], value[2] or "")):
        component, unit, subtype = key
        expense = missing.get(component)
        if not expense:
            continue
        if unit == "per_litre":
            if component in {Component.OUTBOUND_INTERCITY, Component.RETURN_INTERCITY}:
                kind = ResearchKind.OUTBOUND if component == Component.OUTBOUND_INTERCITY else ResearchKind.RETURN
                if verified_km(research.road_routes.get(kind)) is None:
                    continue
            elif not any(verified_km(leg.travel) is not None for day in itinerary_days or [] for leg in day.routes):
                continue
        if unit in {"per_litre", "per_vehicle_direction"} and expense.status == "partial":
            hint = "fuel" if unit == "per_litre" else "toll"
            if not any(hint in note.casefold() for note in expense.missing_inputs):
                continue
        wanted.append(key)
    if not wanted:
        return []
    indexed = {str(i): key for i, key in enumerate(wanted, 1)}
    lodging = trip.accommodation
    vehicle = trip.transport.vehicle
    directions = {}
    for side, kind in ((JourneyDirection.OUTBOUND, ResearchKind.OUTBOUND), (JourneyDirection.RETURN, ResearchKind.RETURN)):
        option = trip.transport.selected_mode(side)
        if option:
            km = verified_km(research.road_routes.get(kind))
            directions[side.value] = {"mode": option.mode, "verified_road_km": str(km) if km is not None else None}
    payload = {
        "origin": trip.origin, "destination": trip.destination,
        "period": trip.travel_dates.model_dump(mode="json"), "days": trip.duration_days,
        "travellers": trip.travellers,
        "stay": {"category": lodging.category if lodging and lodging.category else "mid_range",
                 "room_type": lodging.room_type if lodging and lodging.room_type else "private",
                 "rooms": lodging_quantities(trip)[1], "nights": lodging_quantities(trip)[0]},
        "dining": food_style(trip), "diet": re.findall(r"\b(?:vegetarian|vegan|jain|halal)\b", preference_text(trip)),
        "travel_class": requested_class(trip), "journeys": directions,
        "local_modes": trip.transport.local_modes or ["walking", "public_transport"],
        "own_car_used_locally": bool(vehicle and vehicle.use_locally),
        "fuel_type": vehicle.fuel_type if vehicle else None,
        "requested_rates": [{"id": ref, "component": key[0], "unit": key[1], "subtype": key[2]}
                            for ref, key in indexed.items()],
    }
    system = (
        "Estimate plausible broad indicative INR price ranges for a domestic India trip. "
        "Consider destination, travel period, class, room category and dining preference. "
        "Every requested ID has an explicit unit; return one low/high pair in INR for that unit only, "
        "never a group total or budget allocation. Outbound and return are separate one-way journeys. "
        "Per-litre fuel must price one litre, not a trip. Per-vehicle direction is one trip toll for own car "
        "or one hired taxi journey, not both. Avoid property-specific prices, booking links and claims of "
        "live verification. For accommodation price the requested category, not a named hotel. "
        "For local per-traveller day prices give a single combined daily allowance for the selected modes, "
        "not the full cost of using every mode every day. Use a reasonable broad range for each requested ID; "
        "omit an ID only when you cannot provide a defensible planning estimate."
    )
    output = 700
    headroom = providers.structured_headroom() if isinstance(providers, Providers) else 8000
    if structured_reservation(PlanningEstimates, system, payload, output) > headroom:
        return []
    try:
        reply = providers.structured(PlanningEstimates, system, payload, max_tokens=output)
    except ProviderError:
        return []
    if not isinstance(reply, PlanningEstimates):
        return []
    estimates = []
    for quote in reply.rates:
        key = indexed.get(quote.id)
        if not key:
            continue
        component, unit, subtype = key
        options = ({"fuel_type": subtype} if unit == "per_litre" else
                   {"meal_type": subtype} if unit == "per_meal" else
                   {"local_service": subtype} if subtype else {})
        try:
            estimates.append(PlanningRate(component=component, unit=unit,
                                          low=quote.low, high=quote.high, currency="INR",
                                          assumption="Indicative AI estimate for the requested trip and pricing unit.",
                                          **options))
        except ValidationError:
            continue
    return compatible_planning_rates(estimates, set(wanted))


def calculate_budget(trip: ConfirmedTripRequirements, research: ResearchResult,
                     request: GenerationRequest, *, carried: dict[Component, Expense] | None = None, itinerary_days=None,
                     planning_rates: list[PlanningRate] | None = None) -> Budget:
    with localcontext() as context:
        context.prec = 100
        return _calculate(trip, research, request, carried=carried, itinerary_days=itinerary_days, planning_rates=planning_rates)


def _calculate(trip: ConfirmedTripRequirements, research: ResearchResult, request: GenerationRequest, *, carried: dict[Component, Expense] | None = None, itinerary_days=None,
                     planning_rates: list[PlanningRate] | None = None) -> Budget:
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
    start = trip.travel_dates.start_date if isinstance(trip.travel_dates, ExactTravelDates) else None
    end = start + timedelta(days=days - 1) if start else None
    destination = research.destination_context.city if research.destination_context else trip.destination

    available_rates = {planning_rate_key(rate): rate for rate in compatible_planning_rates(
        planning_rates, planning_rate_keys(trip, request))}
    used_rates: dict[Component, list[PlanningRate]] = {}
    confirmed_subcomponents = set()

    def fallback(component, unit, quantity, notes, subtype=None):
        rate = available_rates.get((component, unit, subtype))
        if rate is None or quantity is None or quantity <= 0:
            return None
        used_rates.setdefault(component, []).append(rate)
        notes.append(f"AI planning rate: INR {rate.low} to {rate.high} {unit.replace('_', ' ')} × {quantity}.")
        return rate.low * quantity, rate.high * quantity, []

    def city_prices(records):
        return [record for record in records if _location_matches(record.applicability.destination, destination)]


    def add(component, bounds=None, notes=(), *, applicable=True, remaining=False, missing=()):
        known = confirmed.get(component)
        notes = list(notes)
        missing = list(missing)
        for note in notes:
            if "amount is unavailable" in note:
                missing.append(note)
            elif note == "Tolls or parking extra":
                missing.append("This package excludes tolls or parking.")
        if known and known.coverage == ExpenseCoverage.FULL:
            expense = Expense(component=component, status="confirmed", low=known.amount,
                              high=known.amount, confirmed=known.amount)
        elif not applicable:
            expense = Expense(component=component, status="not_applicable", low=0, high=0)
        elif known or component in bookings:
            amount = known.amount if known else Decimal(0)
            if remaining and bounds:
                low, high, ids = bounds
                expense = Expense(component=component, status="partial", confirmed=amount, evidence_ids=ids,
                                  low=(amount + low).quantize(PAISE, rounding=ROUND_FLOOR),
                                  high=(amount + high).quantize(PAISE, rounding=ROUND_CEILING),
                                  assumptions=notes, missing_inputs=missing)
            else:
                expense = Expense(component=component, status="partial", confirmed=amount,
                                  assumptions=["The uncovered amount is unknown."],
                                  missing_inputs=["Uncovered expense amount."])
        elif carried and component in carried and not research.evidence.evidence and not used_rates.get(component):
            expense = carried[component]
        elif bounds:
            low, high, ids = bounds
            expense = Expense(component=component, status="partial" if missing else "estimated",
                              low=low.quantize(PAISE, rounding=ROUND_FLOOR),
                              high=high.quantize(PAISE, rounding=ROUND_CEILING),
                              evidence_ids=ids, assumptions=notes, missing_inputs=missing)
        elif carried and component in carried:
            expense = carried[component]
        else:
            expense = Expense(component=component, status="unknown", assumptions=notes, missing_inputs=missing)
        if expense.provenance is None and not (carried and expense is carried.get(component)):
            rates = used_rates.get(component, []) if expense.status in {"estimated", "partial"} and expense.low is not None else []
            if expense.status == "confirmed":
                tag = "user_confirmed"
            elif expense.status == "not_applicable":
                tag = "not_applicable"
            elif rates:
                tag = "mixed" if expense.evidence_ids or known or component in confirmed_subcomponents else "ai_estimate"
            elif expense.evidence_ids:
                tag = "mixed" if known or component in confirmed_subcomponents else "source_backed"
            else:
                tag = "user_confirmed" if component in confirmed_subcomponents else "unknown"
            expense = expense.model_copy(update={"provenance": tag, "planning_rates": rates})
        expenses.append(expense)

    lodging = trip.accommodation
    nights, rooms = lodging_quantities(trip)
    lodging_notes = [] if lodging and lodging.stay_nights is not None else ["Assumed one night fewer than trip days."]
    if nights and not (lodging and lodging.room_count) and not (lodging and lodging.room_type == "shared"):
        lodging_notes.append(f"Assumed {rooms} private room(s), up to two travellers per room.")
    if nights and not (lodging and lodging.category):
        lodging_notes.append("Assumed mid-range accommodation for AI pricing.")
    booking = bookings.get(Component.ACCOMMODATION)
    lodging_cost = confirmed.get(Component.ACCOMMODATION)
    covered_nights = ((booking.check_out - booking.check_in).days
                      if isinstance(booking, AccommodationBooking) and booking.check_in and booking.check_out
                      and isinstance(trip.travel_dates, ExactTravelDates)
                      and 0 <= (booking.check_in - trip.travel_dates.start_date).days
                      < (booking.check_out - trip.travel_dates.start_date).days <= nights
                      and sum(isinstance(item, AccommodationBooking) for item in trip.existing_bookings) == 1
                      and lodging_cost and lodging_cost.booking_id == booking.id else None)
    cost_nights = max(0, nights - covered_nights) if covered_nights is not None else nights
    room_factors = {"per_property_night": cost_nights}
    if rooms and not (lodging and lodging.room_type == "shared" and not lodging.room_count):
        room_factors["per_room_night"] = cost_nights * rooms
    if lodging and lodging.room_type == "shared":
        room_factors["per_bed_night"] = cost_nights * people
    last_night = start + timedelta(days=max(0, nights - 1)) if start else None
    rates = [record for record in city_prices(research.categories.category_rates)
             if record.applicability.price_scope in {None, "category"} and _covers_dates(record, start, last_night)
             and (record.applicability.occupancy is None
                  or (record.unit == "per_property_night" and people == record.applicability.occupancy)
                  or (record.unit != "per_property_night" and rooms and people % rooms == 0
                      and people // rooms == record.applicability.occupancy))]
    lodging_notes.append(f"Category tariff for {cost_nights} nights"
                         + (f" and {rooms} rooms." if rooms else "."))
    if lodging and lodging.category:
        category = lodging.category.value.replace("_", "-")
        labels = {entity.id: entity.name.casefold() for entity in research.evidence.entities}
        rates = [record for record in rates if labels.get(record.entity_id, "").startswith(category + " ")]
    lodging_bounds = _bounds(rates, room_factors, research, lodging_notes)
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
        lodging_bounds = _bounds(nightly, {"per_night": cost_nights}, research, lodging_notes)
        if lodging_bounds:
            lodging_notes.append("Used one nightly hotel-category rate for the requested room; confirm the rate basis.")
    if lodging_bounds is None and rooms:
        if lodging and lodging.room_type == "shared" and not lodging.room_count:
            lodging_bounds = fallback(Component.ACCOMMODATION, "per_bed_night", people * cost_nights, lodging_notes)
        else:
            lodging_bounds = fallback(Component.ACCOMMODATION, "per_room_night", rooms * cost_nights, lodging_notes)
    add(Component.ACCOMMODATION, lodging_bounds,
        lodging_notes, applicable=nights > 0, remaining=covered_nights is not None and cost_nights > 0)

    vehicle = trip.transport.vehicle

    def fuel(component, distance, notes):
        if distance is None or not vehicle or not vehicle.mileage_km_per_litre or vehicle.mileage_km_per_litre <= 0:
            return None
        if vehicle.fuel_type not in {None, "petrol", "diesel"}:
            return None
        litres = distance / vehicle.mileage_km_per_litre
        notes.append(f"{distance} km ÷ {vehicle.mileage_km_per_litre} km/L ({litres.quantize(PAISE)} L shown).")
        if vehicle.fuel_price_inr_per_litre is not None:
            confirmed_subcomponents.add(component)
            cost = litres * vehicle.fuel_price_inr_per_litre
            notes.append(f"User-entered fuel price INR {vehicle.fuel_price_inr_per_litre}/L.")
            return cost, cost, []
        if not vehicle.fuel_type:
            return None
        today = datetime.now(UTC).date()
        fuel_records = [item for item in city_prices(research.evidence.evidence)
                        if item.claim == ClaimType.FUEL_PRICE and item.applicability.fuel_type == vehicle.fuel_type
                        and item.applicability.valid_from is not None
                        and today - timedelta(days=45) <= item.applicability.valid_from <= today
                        and (item.applicability.valid_to is None or today <= item.applicability.valid_to)
                        and item.low is not None and item.high is not None
                        and 20 <= item.low <= item.high <= 500]
        estimate = _bounds(fuel_records, {"per_litre": litres}, research, notes, allow_observation=True)
        if estimate:
            notes.append("Used a recent sourced fuel price. The price on your travel date may differ.")
        return estimate or fallback(component, "per_litre", litres, notes, vehicle.fuel_type)

    owns_outbound = trip.transport.selected_mode(JourneyDirection.OUTBOUND)
    fixed_side = JourneyDirection.OUTBOUND if owns_outbound and owns_outbound.mode == "own_car" else JourneyDirection.RETURN
    round_trip_charge = None
    for side, kind, component in (
        (JourneyDirection.OUTBOUND, ResearchKind.OUTBOUND, Component.OUTBOUND_INTERCITY),
        (JourneyDirection.RETURN, ResearchKind.RETURN, Component.RETURN_INTERCITY),
    ):
        applicable = side == JourneyDirection.OUTBOUND or trip.transport.return_required
        preference = trip.transport.selected_mode(side)
        evidence = research.categories.intercity.get(kind)
        mode = preference.mode if preference else None
        notes, missing = [], []
        if mode == "own_car" and applicable:
            distance = verified_km(research.road_routes.get(kind))
            fuel_cost = fuel(component, distance, notes)
            parts = [fuel_cost] if fuel_cost else []
            if fuel_cost is None:
                missing.append("Verified driving distance, fuel price or mileage is unavailable.")
            from_city, to_city = (trip.origin, destination) if side == JourneyDirection.OUTBOUND else (destination, trip.origin)
            journey_date = start if side == JourneyDirection.OUTBOUND else end
            if vehicle.tolls_inr is None:
                tolls = [item for item in research.evidence.evidence
                         if item.claim == ClaimType.TOLL_PRICE and item.applicability.mode == "own_car"
                         and item.applicability.origin and _location_matches(item.applicability.origin, from_city)
                         and _location_matches(item.applicability.destination, to_city)
                         and _covers_dates(item, journey_date, journey_date)]
                one_way = [item for item in tolls if item.applicability.toll_scope == "one_way_route"]
                round_trip = [item for item in tolls if item.applicability.toll_scope == "round_trip_route"
                              and trip.transport.return_required and side == JourneyDirection.OUTBOUND
                              and _covers_dates(item, start, end)
                              and not {Component.OUTBOUND_INTERCITY, Component.RETURN_INTERCITY}.intersection(confirmed)
                              and not {Component.OUTBOUND_INTERCITY, Component.RETURN_INTERCITY}.intersection(bookings)
                              and trip.transport.selected_mode(JourneyDirection.RETURN)
                              and trip.transport.selected_mode(JourneyDirection.RETURN).mode == "own_car"]
                if side == JourneyDirection.OUTBOUND:
                    round_trip_charge = _bounds(round_trip, {"per_vehicle_round_trip": 1}, research, notes,
                                                allow_observation=True)
                package = round_trip_charge if side == JourneyDirection.OUTBOUND else None
                if package:
                    parts.append(package)
                elif not (side == JourneyDirection.RETURN and round_trip_charge):
                    toll = _bounds(one_way, {"per_vehicle_direction": 1}, research, notes, allow_observation=True)
                    toll = toll or fallback(component, "per_vehicle_direction", 1, notes)
                    if toll:
                        parts.append(toll)
                    else:
                        missing.append("Applicable tolls are unknown.")
            if side == fixed_side:
                for label, value in (("tolls", vehicle.tolls_inr), ("parking", vehicle.parking_inr)):
                    if value is not None:
                        parts.append((value, value, []))
                        confirmed_subcomponents.add(component)
                        notes.append(f"User-entered trip {label} INR {value}, counted once.")
                    elif label == "parking":
                        notes.append("Optional parking is excluded unless you provide a cost.")
            result = _sum_bounds(parts)
        else:
            factors = {"per_traveller_direction": people}
            if mode == "hired_taxi":
                factors["per_vehicle_direction"] = 1
            factors["per_group_direction"] = 1
            if request.one_ticket_per_traveller:
                factors["per_ticket_direction"] = people
                notes.append("Assumed one ticket per traveller when the source prices per ticket.")
            from_city, to_city = (trip.origin, destination) if side == JourneyDirection.OUTBOUND else (destination, trip.origin)
            journey_date = start if side == JourneyDirection.OUTBOUND else end
            fare_class = requested_class(trip)
            fares = [item for item in evidence.fares if item.applicability.mode == mode
                     and ((item.applicability.origin is None and (
                         _location_matches(item.applicability.destination, to_city)
                         or (side == JourneyDirection.RETURN and _location_matches(item.applicability.destination, destination))))
                         or (item.applicability.origin and _location_matches(item.applicability.origin, from_city)
                             and _location_matches(item.applicability.destination, to_city)))
                     and (item.unit != "per_group_direction" or item.applicability.occupancy == people)
                     and _covers_dates(item, journey_date, journey_date)] if evidence else []
            if fare_class:
                matching = [item for item in fares if item.applicability.service_class == fare_class]
                generic_fares = [item for item in fares if item.applicability.service_class is None]
                class_required = any(normalized(fare_class) in normalized(rule) for rule in trip.hard_constraints)
                fares = matching or ([] if class_required else generic_fares)
                if fares and not matching:
                    notes.append("Indicative route-level fare. The requested service class price is unverified.")
            result = _bounds(fares, factors, research, notes)
            if result is None and not any(fare_class and normalized(fare_class) in normalized(rule)
                                          for rule in trip.hard_constraints):
                result = (fallback(component, "per_vehicle_direction", 1, notes) if mode == "hired_taxi"
                          else fallback(component, "per_traveller_direction", people, notes))
            if result:
                notes.append("Indicative fare for this direction.")
            else:
                missing.append("No applicable directional fare with a usable pricing basis.")
        add(component, result, notes, applicable=applicable, missing=missing)

    modes = set(trip.transport.local_modes or ()) - {"walking"}
    if not modes and not (vehicle and vehicle.use_locally) and trip.transport.local_modes:
        add(Component.LOCAL_TRANSPORT, notes=["Walking has zero direct transport cost."], applicable=False)
    elif vehicle and vehicle.use_locally and not modes:
        notes, missing = [], []
        distances = [verified_km(leg.travel) for day in itinerary_days or [] for leg in day.routes]
        verified = [distance for distance in distances if distance is not None]
        km = sum(verified) if verified else None
        if km is not None:
            notes.append("Fuel covers verified scheduled local legs only.")
            if len(verified) != len(distances):
                missing.append("Some scheduled local routes lack verified driving distances.")
        else:
            missing.append("Verified local driving distances are unavailable.")
        cost = fuel(Component.LOCAL_TRANSPORT, km, notes)
        if km is not None and cost is None:
            missing.append("Local fuel requires mileage and an applicable fuel price.")
        add(Component.LOCAL_TRANSPORT, cost, notes, missing=missing)
    elif len(modes) > 1 or (vehicle and vehicle.use_locally):
        notes = ["Combined daily local transport allowance; not a sum of mode-specific charges."]
        cost = fallback(Component.LOCAL_TRANSPORT, "per_traveller_day", days * people, notes)
        add(Component.LOCAL_TRANSPORT, cost, notes,
            missing=[] if cost else ["A combined daily estimate or actual local travel cost is needed."])
    else:
        mode = next(iter(modes), None)
        factors = {"per_traveller_day": people * days, "per_group_day": days}
        notes = []
        ride_count = request.local_rides_per_traveller_per_day
        vehicle_count = request.local_vehicle_count
        if ride_count and mode == "public_transport":
            factors["per_ride"] = ride_count * people * days
            notes.append(f"Assumed {ride_count} rides per traveller per day.")
        if mode in {"hired_taxi", "rental_car", "auto_rickshaw"}:
            factors["per_vehicle_day"] = days * vehicle_count
            if request.local_vehicle_rides_per_day:
                factors["per_vehicle_ride"] = request.local_vehicle_rides_per_day * days * vehicle_count
            if request.local_vehicle_km_per_day:
                factors["per_kilometre"] = request.local_vehicle_km_per_day * days * vehicle_count
            if request.local_vehicle_packages_per_day:
                factors["per_vehicle_package"] = request.local_vehicle_packages_per_day * days * vehicle_count
        local = []
        for item in city_prices(research.categories.local_transport):
            native_mode = item.applicability.local_mode
            if native_mode and not (
                (native_mode == "rickshaw" and mode == "auto_rickshaw")
                or (native_mode in {"cab", "taxi"} and mode == "hired_taxi")
                or (mode == "public_transport" and native_mode == request.local_public_transport_service)
            ):
                continue
            if not _covers_dates(item, start, end):
                continue
            if item.unit in {"per_vehicle_day", "per_vehicle_ride", "per_vehicle_package", "per_kilometre"} and (
                not item.package or not item.package.capacity or item.package.capacity * vehicle_count < people
            ):
                continue
            if item.unit == "per_vehicle_package" and (
                not item.package.kilometres or not request.local_vehicle_km_per_day or not request.local_vehicle_packages_per_day
                or item.package.kilometres * request.local_vehicle_packages_per_day < request.local_vehicle_km_per_day
            ):
                continue
            local.append(item)
        cost = _bounds(
            [item for item in local if item.calculation_ready or (
                mode == "public_transport" and request.local_public_transport_service is not None
                and item.applicability.local_mode == request.local_public_transport_service)],
            factors, research, notes, allow_observation=True,
        )
        if cost is None:
            for unit, subtype in (("per_ride", request.local_public_transport_service),
                                  ("per_traveller_day", None), ("per_vehicle_day", mode)):
                cost = fallback(Component.LOCAL_TRANSPORT, unit, factors.get(unit), notes, subtype)
                if cost:
                    break
        if cost:
            missing = []
        elif any(item.unit not in factors for item in local):
            missing = ["A local fare is available. Enter usage for its pricing unit to estimate the total."]
        else:
            missing = ["Applicable local fare or usage inputs are unavailable."]
        add(Component.LOCAL_TRANSPORT, cost, notes, missing=missing)

    style = food_style(trip)
    diet = set(re.findall(r"\b(?:vegetarian|vegan|jain|halal)\b", preference_text(trip)))
    scoped_food = [item for item in city_prices(research.categories.food)
                   if _covers_dates(item, start, end) and diet <= set(item.applicability.dietary)]
    specialized = [item for item in scoped_food if item.applicability.spending_style == style]
    food = specialized or [item for item in scoped_food if item.applicability.spending_style is None]
    food_notes = ["General destination food estimate. The preferred dining style price is unverified."] if food and not specialized else []
    missing_meals = []
    meal_basis_required = request.meal_counts_per_traveller is not None or any(
        isinstance(booking, AccommodationBooking) and booking.breakfast_included
        for booking in trip.existing_bookings
    )
    food_bounds = (None if meal_basis_required else
                   _bounds(food, {"per_traveller_day": days * people, "per_group_day": days}, research, food_notes))
    if not food_bounds:
        food_bounds = fallback(Component.FOOD, "per_traveller_day", days * people, food_notes)
    if not food_bounds:
        counts = (request.meal_counts_per_traveller if request.meal_counts_per_traveller is not None
                  else dict.fromkeys(("breakfast", "lunch", "dinner"), days))
        counts = dict(counts)
        food_notes.append("Meal counts supplied for this trip." if request.meal_counts_per_traveller is not None else
                          "Assumed one breakfast, lunch and dinner per traveller per trip day.")
        if start:
            included = {start + timedelta(days=offset) for offset in range(days)
                        if any(isinstance(stay, AccommodationBooking) and stay.breakfast_included
                               and stay.check_in and stay.check_out
                               and stay.check_in < start + timedelta(days=offset) <= stay.check_out
                               for stay in trip.existing_bookings)}
            excluded = min(counts.get("breakfast", 0), len(included))
            if excluded:
                counts["breakfast"] -= excluded
                food_notes.append(f"Excluded {excluded} breakfasts per traveller included in existing bookings.")
        parts = []
        for meal, count in counts.items():
            if not count:
                continue
            applicable_meals = [item for item in food if item.applicability.meal == meal]
            part = _bounds(applicable_meals, {"per_meal": count * people}, research, food_notes, allow_observation=True)
            part = part or fallback(Component.FOOD, "per_meal", count * people, food_notes, meal)
            if part:
                parts.append(part)
            else:
                missing_meals.append(f"{meal.capitalize()} price unavailable.")
        food_bounds = _sum_bounds(parts)
        if not any(counts.values()):
            food_bounds = (Decimal(0), Decimal(0), [])
            food_notes.append("No payable meals remain under these meal counts.")
    add(Component.FOOD, food_bounds, food_notes, missing=missing_meals)

    confirmed_total = sum((expense.confirmed for expense in expenses), Decimal(0))
    low = sum((expense.low if expense.low is not None else expense.confirmed for expense in expenses), Decimal(0))
    complete = all(expense.high is not None and not expense.missing_inputs for expense in expenses)
    known_high = sum((expense.high if expense.high is not None else expense.confirmed
                      for expense in expenses), Decimal(0))
    high = known_high if complete else None
    assessment = ("over_budget" if low > total else "incomplete" if high is None else
                  "potential_overrun" if high > total else "within_budget")
    allocation_conflicts = [category for category in Category if sum(
        expense.low if expense.low is not None else expense.confirmed
        for expense in expenses if expense.component == category or (
            category == Category.INTERCITY_TRANSPORT
            and expense.component in {Component.OUTBOUND_INTERCITY, Component.RETURN_INTERCITY})
    ) > allocations[category]]
    contains_ai = any(expense.planning_rates for expense in expenses)
    basis = ("incomplete" if not complete else "indicative_ai" if contains_ai else "source_backed"
             if all(expense.provenance in {"source_backed", "mixed", "user_confirmed", "not_applicable"}
                    for expense in expenses) else "legacy_unclassified")
    return Budget(contains_ai_estimates=contains_ai, assessment_basis=basis, allocation_conflicts=allocation_conflicts,
                  uses_contingency=(ceiling < low <= total or (high is not None and ceiling < high <= total)), total=total, contingency_rate=rate, planned_spending=ceiling, reserved_budget=total-ceiling,
                  allocations=allocations, expenses=expenses, confirmed_total=confirmed_total,
                  remaining_budget=total-confirmed_total, known_low=low, known_high=known_high, estimated_high=high,
                  complete=complete, assessment=assessment)
