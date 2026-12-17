"""Compose from approved IDs and build a deterministic, bounded schedule."""
from datetime import timedelta
from math import ceil

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from src.research.executor import IST, ResearchResult
from src.research.geography import RouteResult, distance_m, normalized, route, route_legs, validate_matrix
from src.planning.budget import calculate_budget
from src.research.evidence import ClaimType
from src.schemas.itinerary import (
    Activity, Attraction, Candidates, EvidenceReference, GenerationRequest, Issue, Itinerary, ItineraryDay, Journey, PlanningRate, RouteLeg,
)
from src.schemas.trip import AccommodationBooking, ConfirmedTripRequirements, ExactTravelDates, ExpenseCategory, IntercityBooking, JourneyDirection, unresolved_hard_constraints
from src.research.evidence import ResearchKind
from src.tools.providers import ProviderError, Providers, structured_reservation


class Composition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: list[list[str]]
    accommodation_id: str | None
    planning_rates: SkipJsonSchema[list[PlanningRate]] = Field(default_factory=list)


def propose(providers: Providers, trip: ConfirmedTripRequirements, candidates: Candidates,
            *, repair: bool = False, research=None, budget=None, request=None) -> Composition:
    lodging = trip.accommodation
    property_rates = {}
    if research:
        entities = {entity.id: entity.name for entity in research.evidence.entities}
        for record in research.categories.category_rates:
            if record.applicability.price_scope == "property" and record.low is not None and record.high is not None:
                property_rates.setdefault(normalized(entities.get(record.entity_id, "")), []).append(
                    {"low": str(record.low), "high": str(record.high), "unit": record.unit,
                     "occupancy": record.applicability.occupancy, "taxes_included": record.applicability.taxes_included})
    nights = lodging.stay_nights if lodging and lodging.stay_nights is not None else max(0, trip.duration_days - 1)
    payload = {
        "days": trip.duration_days, "travellers": trip.travellers, "pace": trip.preferences.pace,
        "arrival_day_sightseeing_start": trip.preferences.arrival_day_start_minute,
        "departure_day_sightseeing_end": trip.preferences.departure_day_end_minute,
        "interests": [value[:80] for value in trip.preferences.interests[:6]],
        "stay": {"requested_category": lodging.category if lodging else None,
                 "room_type": lodging.room_type if lodging else None, "rooms": lodging.room_count if lodging else None,
                 "nights": nights},
        "attractions": [{"id": str(i), "name": a.name[:80], "location": a.point, "minutes": a.visit_minutes,
                         **({"description": a.description[:130]} if a.description else {}),
                         **({"opens": a.opens_minute, "closes": a.closes_minute} if a.opens_minute is not None else {})}
                        for i, a in enumerate(candidates.attractions[:20], 1)],
        "hotels": [{"id": str(i), "name": a.name[:80], "location": a.point,
                    "constraints": a.hard_requirements or {"status": "no verified fit data"},
                    **({"preference_evidence": a.preference_evidence} if a.preference_evidence else {}),
                    "indicative_property_rates": property_rates.get(normalized(a.name), [])[:1]}
                   for i, a in enumerate(candidates.accommodation, 1)],
        "repair": repair,
    }
    system = (
        "Plan one itinerary using only supplied IDs. Group nearby visits, fill full sightseeing days first, "
        "and adapt travel days to available sightseeing windows. Select a geographically practical hotel from the supplied IDs if suitable. "
        "If preferences are unspecified, a nearby candidate can be a suggested base, not a verified room or price. "
        "Return null for zero nights, existing bookings, or when no candidate meets the requirements. "
        "Do not generate prices, distances, booking links or opening hours."
    )
    def reserved(output):
        return structured_reservation(Composition, system, payload, output)
    headroom = providers.structured_headroom() if isinstance(providers, Providers) else 8000
    output = 650
    for row in reversed(payload["attractions"]):
        if reserved(output) <= headroom:
            break
        row.pop("description", None)
    for row in reversed(payload["hotels"]):
        if reserved(output) <= headroom:
            break
        row.pop("indicative_property_rates", None)
        row.pop("preference_evidence", None)
    while reserved(output) > headroom and len(payload["attractions"]) > 3:
        payload["attractions"].pop()
    return providers.structured(Composition, system, payload, max_tokens=output)


def _journeys(trip: ConfirmedTripRequirements, research: ResearchResult) -> list[Journey]:
    sources = {item.id: item for item in research.evidence.sources}
    results = []
    for side, kind in ((JourneyDirection.OUTBOUND, ResearchKind.OUTBOUND),
                       (JourneyDirection.RETURN, ResearchKind.RETURN)):
        if side == JourneyDirection.RETURN and not trip.transport.return_required:
            continue
        booking = next((b for b in trip.existing_bookings if isinstance(b, IntercityBooking)
                        and b.direction == side), None)
        mode = trip.transport.selected_mode(side)
        group = research.categories.intercity.get(kind)
        service = next((row for row in group.services if row.transit and row.transit.duration_minutes)
                       , None) if group else None
        link = next((row for row in group.booking_links if row.source_id in sources), None) if group else None
        road = research.road_routes.get(kind)
        minutes = (service.transit.duration_minutes if service else
                   ceil(road.duration_s / 60) if road and road.duration_s is not None else None)
        actual_mode = booking.mode if booking else mode.mode if mode else None
        basis = "source" if service else "road_network" if minutes is not None else None
        # An explicitly approximate airborne time, never a flight schedule.
        origin = research.origin_resolution.context if research.origin_resolution else None
        destination = research.destination_context
        if minutes is None and actual_mode == "flight" and origin and destination:
            kilometres = distance_m(origin.centroid, destination.centroid) / 1000
            if kilometres >= 50:
                minutes = ceil((kilometres / 700 * 60 + 35) / 15) * 15
                basis = "approximate_flight"
        results.append(Journey(
            direction=side.value, mode=actual_mode,
            estimated_minutes=minutes, duration_basis=basis, departs_at=booking.departs_at if booking else None,
            arrives_at=booking.arrives_at if booking else None, road_route=road,
            booking_url=str(sources[link.source_id].url) if link else
            str(group.search_url) if group and group.search_url else None,
            link_type="booking" if link else "search" if group and group.search_url else None,
            evidence_ids=[item.id for item in (service, link) if item],
        ))
    return results


def _window(trip: ConfirmedTripRequirements, day: int, journeys: list[Journey]) -> tuple[int, int]:
    start, stop = 9 * 60, 18 * 60
    arrival_start = trip.preferences.arrival_day_start_minute
    departure_end = trip.preferences.departure_day_end_minute
    if day == 1 and arrival_start is not None:
        start = arrival_start
    if day == trip.duration_days and trip.transport.return_required and departure_end is not None:
        stop = departure_end
    outbound = next((item for item in journeys if item.direction == "outbound"), None)
    returning = next((item for item in journeys if item.direction == "return"), None)
    trip_date = trip.travel_dates.start_date + timedelta(days=day - 1) if isinstance(
        trip.travel_dates, ExactTravelDates
    ) else None
    if outbound and outbound.arrives_at:
        arrival = outbound.arrives_at.astimezone(IST)
        if trip_date and trip_date < arrival.date():
            return 0, 0
        if (trip_date and trip_date == arrival.date()) or (trip_date is None and day == 1):
            start = max(start, arrival.hour * 60 + arrival.minute + 60)
    elif day == 1 and arrival_start is None:
        start = 14 * 60
    if returning and returning.departs_at:
        departure = returning.departs_at.astimezone(IST)
        if trip_date and trip_date > departure.date():
            return 0, 0
        if (trip_date and trip_date == departure.date()) or (trip_date is None and day == trip.duration_days):
            stop = min(stop, departure.hour * 60 + departure.minute - (180 if returning.mode == "flight" else 90))
    elif returning and day == trip.duration_days and departure_end is None:
        stop = 13 * 60 if day > 1 else 17 * 60
    return start, stop


def _rebalance(trip: ConfirmedTripRequirements, known: dict[str, Attraction], proposal: Composition,
               journeys: list[Journey], cap: int) -> list[list[str]]:
    windows = [_window(trip, day, journeys) for day in range(1, trip.duration_days + 1)]
    full_days = [i for i, (start, end) in enumerate(windows) if end - start >= 300]
    assignments: list[list[str]] = [[] for _ in windows]
    unassigned = dict.fromkeys(known)
    pace_minutes = {"relaxed": 75, "balanced": 120, "fast": 165}.get(trip.preferences.pace or "balanced", 120)

    def fits(index: int, ref: str) -> bool:
        item = known[ref]
        start, end = windows[index]
        return min(end, item.closes_minute or end) - max(start, item.opens_minute or 0) >= item.visit_minutes

    light_days = [i for i in range(len(windows)) if i not in full_days]
    for index in full_days:
        proposed = proposal.days[index] if index < len(proposal.days) else []
        for ref in proposed:
            if ref in unassigned and fits(index, ref) and len(assignments[index]) < cap:
                assignments[index].append(ref)
                del unassigned[ref]
    for index in full_days:
        if not assignments[index]:
            ref = next((ref for ref in unassigned if fits(index, ref)), None)
            if ref is not None:
                assignments[index].append(ref)
                del unassigned[ref]
    for index in full_days:
        while (len(assignments[index]) < cap
               and sum(known[ref].visit_minutes for ref in assignments[index]) < pace_minutes):
            last = known[assignments[index][-1]] if assignments[index] else None
            eligible = [ref for ref in unassigned if fits(index, ref)]
            if not eligible:
                break
            ref = min(eligible, key=lambda ref: distance_m(last.point, known[ref].point)) if last else eligible[0]
            assignments[index].append(ref)
            del unassigned[ref]
    for index in light_days:
        proposed = proposal.days[index] if index < len(proposal.days) else []
        for ref in proposed:
            if ref in unassigned and fits(index, ref) and len(assignments[index]) < cap:
                assignments[index].append(ref)
                del unassigned[ref]
    # Travel days may still have useful sightseeing time even if the model left
    # them empty. Reuse only still-unassigned verified visits that fit the window.
    for index in light_days:
        if not assignments[index]:
            ref = next((ref for ref in unassigned if fits(index, ref)), None)
            if ref is not None:
                assignments[index].append(ref)
                del unassigned[ref]
    return assignments


def schedule(trip: ConfirmedTripRequirements, research: ResearchResult, candidates: Candidates,
             proposal: Composition, providers: Providers, budget, *,
             previous_plan: Itinerary | None = None, reschedule_days: set[int] | None = None,
             fixed_assignments: bool = False, budget_request=None, verified_routes=None) -> Itinerary:
    issues = [Issue(code=gap.reason, detail=gap.kind.value) for gap in research.gaps]
    issues.append(Issue(code="provisional_schedule",
                        detail="Confirm travel-day and opening times. Unverified opening hours are unknown."))
    known = {str(i): item for i, item in enumerate(candidates.attractions[:20], 1)}
    hotels = {str(i): item for i, item in enumerate(candidates.accommodation, 1)}
    booked_stay = any(isinstance(item, AccommodationBooking) for item in trip.existing_bookings)
    selected_hotel = None if booked_stay else hotels.get(proposal.accommodation_id)
    if booked_stay:
        hotels = {}
    if selected_hotel and any(status == "unverified" for status in selected_hotel.hard_requirements.values()):
        issues.append(Issue(code="hotel_requirements_unverified", detail="Confirm the accommodation requirements manually."))
    if unresolved_hard_constraints(trip):
        issues.append(Issue(code="constraints_need_review",
                            detail="Free-text hard constraints could not be verified automatically.", blocking=True))
    if len(proposal.days) != trip.duration_days or any(
        ref not in known for day in proposal.days for ref in day
    ) or (proposal.accommodation_id is not None and proposal.accommodation_id not in hotels):
        issues.append(Issue(code="invalid_model_references",
                            detail="The proposed itinerary referenced unknown candidates or days.", blocking=True))
    journeys = previous_plan.intercity if previous_plan else _journeys(trip, research)
    used = set()
    days = []
    modes = set(trip.transport.local_modes or ())
    own_local = bool(trip.transport.vehicle and trip.transport.vehicle.use_locally)
    routing_allowed = bool(modes or own_local)
    profile = "foot-walking" if modes == {"walking"} and not own_local else "driving-car"
    if not routing_allowed:
        issues.append(Issue(code="local_mode_missing", detail="Local travel mode is unspecified. Transfer times are provisional."))
    if profile == "driving-car" and "public_transport" in modes:
        issues.append(Issue(code="road_proxy", detail="Driving legs are road estimates, not public-transit schedules."))
    cap = {"relaxed": 2, "balanced": 3, "fast": 4}.get(trip.preferences.pace or "balanced", 3)
    assignments = proposal.days if fixed_assignments else _rebalance(trip, known, proposal, journeys, cap)
    hotel_id = f"hotel:{selected_hotel.provider_id}" if selected_hotel else None
    routed_legs = {}

    def profile_for(origin_point, destination_point):
        return ("foot-walking" if "walking" in modes and distance_m(origin_point, destination_point) <= 1000
                else profile)

    def leg(origin_id, origin_point, destination_id, destination_point, matrix=None, indices=None):
        leg_profile = profile_for(origin_point, destination_point)
        key = (origin_point, destination_point, leg_profile)
        if key not in routed_legs:
            travel = verified_routes.get(key) if verified_routes is not None else None
            if travel is None:
                travel = (route(providers, [origin_point, destination_point], leg_profile, matrix, indices)
                          if routing_allowed else RouteResult(status="unresolved", profile=leg_profile))
                if verified_routes is not None and travel.status == "verified_network":
                    verified_routes[key] = travel
            routed_legs[key] = travel
        travel = routed_legs[key]
        speed = 2500 if leg_profile == "foot-walking" else 15000
        minutes = (ceil(travel.duration_s / 60) + 15 if travel.duration_s is not None else
                   max(30, ceil(distance_m(origin_point, destination_point) * 60 / speed)))
        return RouteLeg(origin_id=origin_id, destination_id=destination_id, travel=travel,
                        attribution="openrouteservice by HeiGIT / OpenStreetMap contributors"
                        if travel.status in {"verified_network", "matrix_only"} else None), minutes

    def append_leg(output, travel, start, minutes):
        output.routes.append(travel)
        output.activities.append(Activity(kind="transfer", title="Travel and buffer",
                                          start_minute=start, end_minute=start + minutes))
        if travel.travel.status != "verified_network":
            issues.append(Issue(code="route_unverified", detail=f"Day {output.number}: {travel.origin_id} to {travel.destination_id}"))

    matrix_points = list(dict.fromkeys(
        known[ref].point for refs in assignments if len(refs) > 2 for ref in refs if ref in known
    ))
    shared_matrix = None
    if routing_allowed and not fixed_assignments and 3 <= len(matrix_points) <= 12:
        try:
            shared_matrix = validate_matrix(providers.matrix(matrix_points, profile), matrix_points, profile)
        except (ProviderError, ValueError):
            pass
    for day in range(1, trip.duration_days + 1):
        if previous_plan is not None and reschedule_days is not None and day not in reschedule_days:
            days.append(previous_plan.days[day - 1])
            used.update(item.attraction.id for item in days[-1].activities if item.attraction)
            continue
        refs = assignments[day-1]
        selected = [known[ref] for ref in dict.fromkeys(refs) if ref in known and known[ref].id not in used][:cap]
        start, end = _window(trip, day, journeys)
        date = trip.travel_dates.start_date + timedelta(days=day-1) if isinstance(trip.travel_dates, ExactTravelDates) else None
        output = ItineraryDay(number=day, date=date, theme="Flexible time", activities=[])
        points = [item.point for item in selected]
        matrix = shared_matrix if shared_matrix and all(point in shared_matrix.points for point in points) else None
        if routing_allowed and not fixed_assignments and len(matrix_points) > 12 and len(points) > 2:
            try:
                matrix = validate_matrix(providers.matrix(points, profile), points, profile)
            except (ProviderError, ValueError):
                pass
        if matrix and len(points) > 2:
            order = [0]
            while len(order) < len(points):
                current = matrix.points.index(points[order[-1]])
                order.append(min((i for i in range(len(points)) if i not in order),
                                 key=lambda i: matrix.durations_s[current][matrix.points.index(points[i])] or float("inf")))
            selected = [selected[i] for i in order]
        day_points = [item.point for item in selected]
        if selected_hotel and day_points:
            if selected_hotel.point != day_points[0]:
                day_points.insert(0, selected_hotel.point)
            if day < trip.duration_days and selected_hotel.point != day_points[-1]:
                day_points.append(selected_hotel.point)
        # One ordered request for a uniform set of legs. Failed validation leaves
        # the existing per-leg route checks and fallback in charge.
        pairs = list(zip(day_points, day_points[1:]))
        if (routing_allowed and start < end and len(pairs) >= 2
                and len({profile_for(left, right) for left, right in pairs}) == 1):
            day_profile = profile_for(*pairs[0])
            keys = [(left, right, day_profile) for left, right in pairs]
            if not any(key in routed_legs or (verified_routes is not None and key in verified_routes) for key in keys):
                try:
                    validated = route_legs(providers, day_points, day_profile)
                except (ProviderError, ValueError):
                    pass
                else:
                    routed_legs.update(zip(keys, validated))
                    if verified_routes is not None:
                        verified_routes.update(zip(keys, validated))
        cursor = start
        lunch = 12 * 60 + 30
        # Only include lunch in windows that cover lunchtime.
        meal = not (start <= lunch and lunch + 45 <= end)
        previous = None
        return_to_hotel = selected_hotel is not None and day < trip.duration_days
        for attraction in selected:
            if start >= end:
                break
            latest_finish = min(end - (45 if return_to_hotel else 0), attraction.closes_minute or end)
            if max(cursor, attraction.opens_minute or 0) + attraction.visit_minutes > latest_finish:
                continue
            travel = None
            minutes = 0
            if previous:
                indices = (matrix.points.index(previous.point), matrix.points.index(attraction.point)) if matrix else None
                travel, minutes = leg(previous.id, previous.point, attraction.id, attraction.point, matrix, indices)
            elif selected_hotel and selected_hotel.point != attraction.point:
                travel, minutes = leg(hotel_id, selected_hotel.point, attraction.id, attraction.point)
            earliest = max(cursor + minutes, attraction.opens_minute or 0)
            if not meal and lunch + 45 <= end and earliest + attraction.visit_minutes > lunch:
                meal_start = max(cursor, lunch)
                if meal_start <= 14 * 60 and meal_start + 45 <= end:
                    output.activities.append(Activity(kind="meal", title="Meal break",
                                                      start_minute=meal_start, end_minute=meal_start + 45))
                    cursor = meal_start + 45
                    meal = True
                    earliest = max(cursor + minutes, attraction.opens_minute or 0)
            finish = earliest + attraction.visit_minutes
            if finish > latest_finish:
                continue
            if travel:
                append_leg(output, travel, cursor, minutes)
            output.activities.append(Activity(kind="visit", title=attraction.name, start_minute=earliest,
                                              end_minute=finish, attraction=attraction))
            cursor, previous = finish, attraction
            used.add(attraction.id)
        if return_to_hotel and previous and previous.point != selected_hotel.point:
            travel, minutes = leg(previous.id, previous.point, hotel_id, selected_hotel.point)
            if cursor + minutes <= end:
                append_leg(output, travel, cursor, minutes)
                cursor += minutes
            else:
                issues.append(Issue(code="accommodation_return_unscheduled",
                                    detail=f"Day {day}: return transfer does not fit the available window."))
        if not meal and max(cursor, lunch) <= 14 * 60 and max(cursor, lunch) + 45 <= end:
            moment = max(cursor, lunch)
            output.activities.append(Activity(kind="meal", title="Meal break", start_minute=moment,
                                              end_minute=moment + 45))
            cursor = moment + 45
        if cursor + 15 <= end:
            output.activities.append(Activity(kind="buffer", title="Flexible time", start_minute=cursor,
                                              end_minute=end))
        output.theme = next((item.title for item in output.activities if item.kind == "visit"), "Flexible time")
        days.append(output)
    if not used:
        issues.append(Issue(code="no_schedulable_attractions", detail="No verified visit fits the schedule.", blocking=True))
    rates = proposal.planning_rates if previous_plan is None else previous_plan.planning_rates
    if budget_request is not None:
        budget = calculate_budget(trip, research, budget_request, itinerary_days=days, planning_rates=rates)
    ids = {reference for item in candidates.attractions for reference in item.evidence_ids}
    ids.update(reference for item in budget.expenses for reference in item.evidence_ids)
    ids.update(reference for item in journeys for reference in item.evidence_ids)
    if budget_request is not None:
        supported_sources = {source.id for source in research.evidence.sources}
        ids.update(item.id for item in research.categories.local_transport if item.source_id in supported_sources)
    sources = {item.id: item for item in research.evidence.sources}
    references = [EvidenceReference(id=e.id, source_url=str(sources[e.source_id].url),
                                   attribution=sources[e.source_id].attribution,
                                   retrieved_at=sources[e.source_id].retrieved_at, claim=e.claim.value)
                  for e in research.evidence.evidence if e.id in ids and e.source_id in sources]
    if previous_plan:
        references.extend(ref for ref in previous_plan.evidence
                          if ref.id not in {item.id for item in references})
    if ids - {reference.id for reference in references}:
        issues.append(Issue(code="missing_evidence_reference", detail="A claim lacks a valid source.", blocking=True))
    # Map candidates can exist without a published description. Persist limited
    # factual labels and provenance, rather than storing third-party excerpts.
    itinerary = Itinerary(requirements=trip, destination=research.destination_context, accommodation=selected_hotel,
                          accommodation_alternatives=[item for item in hotels.values() if item != selected_hotel],
                          days=days, attraction_alternatives=[item for item in known.values() if item.id not in used][:5],
                          intercity=journeys, local_modes=sorted(modes), budget=budget, planning_rates=rates, evidence=references, issues=issues)
    itinerary.issues.extend(validate(itinerary))
    return itinerary


def validate(itinerary: Itinerary) -> list[Issue]:
    issues = []
    def fail(code: str, detail: str) -> None:
        issues.append(Issue(code=code, detail=detail, blocking=True))
    if [day.number for day in itinerary.days] != list(range(1, itinerary.requirements.duration_days + 1)):
        fail("invalid_day_count", "Day sequence does not match trip duration.")
    all_visits = set()
    for day in itinerary.days:
        start, stop = _window(itinerary.requirements, day.number, itinerary.intercity)
        previous = start
        ids = []
        for item in day.activities:
            if not previous <= item.start_minute < item.end_minute <= stop:
                fail("invalid_schedule", f"Activities overlap or exceed the travel window on day {day.number}.")
            previous = item.end_minute
            if item.attraction:
                visit = item.attraction
                if visit.id in all_visits or not (visit.opens_minute or 0) <= item.start_minute < item.end_minute <= (
                    visit.closes_minute or 1440
                ) or item.end_minute - item.start_minute < visit.visit_minutes:
                    fail("invalid_visit", f"Invalid visit on day {day.number}.")
                all_visits.add(visit.id)
                ids.append(visit.id)
        if stop - start >= 300 and not ids:
            fail("empty_sightseeing_day", f"Day {day.number} has no suitable scheduled visits.")
        pairs = list(zip(ids, ids[1:]))
        actual = [(leg.origin_id, leg.destination_id) for leg in day.routes]
        if ids and itinerary.accommodation:
            hotel = f"hotel:{itinerary.accommodation.provider_id}"
            if actual and actual[0] == (hotel, ids[0]):
                actual.pop(0)
            if actual and actual[-1] == (ids[-1], hotel):
                actual.pop()
        if actual != pairs:
            fail("route_mismatch", f"Routes must connect consecutive visits on day {day.number}.")
    return issues
