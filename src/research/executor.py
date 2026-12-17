"""Bounded research orchestration, independent of any itinerary or graph."""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from decimal import Decimal
from datetime import UTC, date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Literal
from time import perf_counter
from urllib.parse import urlencode, urlsplit
import json
import logging
import re
import unicodedata

import httpx
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from src.core.config import ProviderSettings
from db.repositories.research_quota import QuotaStore, RunQuotaError
from db.repositories.research_store import ResearchStore
from src.research.evidence import (
    ALLOWED_CLAIMS, FOOD_STYLES, PRICE, PRICE_UNITS, SERVICE_CLASSES, Applicability, ClaimProposal, ClaimType, Entity, Evidence, EvidencePool,
    PublicDocument, Rejection, ResearchKind, Source, assess_claim, compact, ground_claim,
    key_for, mentions, price_metadata, screen, source_passages, source_type,
)
from src.research.geography import (
    DestinationContext, DestinationResolution, EntityQuery, LocationResult, NetworkMatrix, RouteResult,
    attraction_place, distance_m, inside, is_indian, locate, normalized, resolve_destination, route, sightseeing_bounds,
)
from src.research.interpretation import Interpretation, SYSTEM, assess_selection, batch_size, packet
from src.schemas.trip import (
    AccommodationBooking, ConfirmedTripRequirements, ExactTravelDates, ExpenseComponent, ExpenseCoverage,
    IntercityBooking, IntercityMode, JourneyDirection, TripConfirmedResponse, unresolved_hard_constraints,
)
from src.tools.providers import ForecastResponse, Operation, Point, ProviderError, Providers, public_url

IST = timezone(timedelta(hours=5, minutes=30))
# Geo, guide, attractions, lodging, two intercity legs, local, food, weather.
TASK_LIMIT = 11
FOLLOW_UP_LIMIT = 2


def public_city_name(value: str) -> bool:
    parts = value.split(",")
    return (1 <= len(value) <= 80 and len(parts) <= 3
            and (len(parts) < 3 or parts[2].strip().casefold().endswith(" district"))
            and all(any(char.isalpha() for char in part) and all(
                char.isalpha() or unicodedata.category(char).startswith("M") or char in " .'-"
                for char in part
            ) for part in parts))


def named_attraction(value: str) -> bool:
    if re.fullmatch(
        r"sunrise|sunset(?: view)?|lake|chariot|viewpoint|lookout|park|road\b.*|"
        r"scenic spot|photo spot|tourist information|parking|entrance", compact(value), re.I
    ):
        return False
    return bool(normalized(value) and not re.fullmatch(
        r"(?:(?:wax|heritage|history|local|art|science|culture|city)\s+)?"
        r"(?:museums?|forts?|temples?|palaces?|attractions?|tourist sites?)(?:\s+on\s+.+)?",
        compact(value), re.I,
    ))


class ResearchTask(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: ResearchKind
    mandatory: bool = True
    dependencies: tuple[ResearchKind, ...] = (ResearchKind.GEO,)


class Gap(BaseModel):
    kind: ResearchKind
    reason: str
    mandatory: bool = True


class ProposalDecision(BaseModel):
    claim: ClaimType
    task: ResearchKind | None = None
    rejection: Rejection | None = None
    limitations: list[Rejection] = Field(default_factory=list)
    method: Literal["deterministic", "semantic"] = "semantic"


class AccommodationCandidate(BaseModel):
    provider_id: str
    name: str
    point: Point
    address: str | None = None
    website: HttpUrl | None = None
    booking_url: HttpUrl | None = None
    search_url: HttpUrl | None = None
    source: Source
    hard_requirements: dict[str, Literal["unverified", "supported"]] = Field(default_factory=dict)
    preference_evidence: list[str] = Field(default_factory=list)
    indicative_room_low: Decimal | None = None
    indicative_room_high: Decimal | None = None
    suitability_url: HttpUrl | None = None


class AccommodationPage(BaseModel):
    candidates: list[AccommodationCandidate] = Field(default_factory=list)
    remaining: list[AccommodationCandidate] = Field(default_factory=list, exclude=True)
    gaps: list[str] = Field(default_factory=list)


class IntercityEvidence(BaseModel):
    fares: list[Evidence] = Field(default_factory=list)
    services: list[Evidence] = Field(default_factory=list)
    booking_links: list[Evidence] = Field(default_factory=list)
    search_url: HttpUrl | None = None


class ResearchCategories(BaseModel):
    category_rates: list[Evidence] = Field(default_factory=list)
    food: list[Evidence] = Field(default_factory=list)
    local_transport: list[Evidence] = Field(default_factory=list)
    intercity: dict[ResearchKind, IntercityEvidence] = Field(default_factory=dict)
    attractions: list[Entity] = Field(default_factory=list)


class SearchDiagnostic(BaseModel):
    kind: ResearchKind | None
    query: str
    results: int = 0
    price_results: int = 0
    error: str | None = None


class ResearchResult(BaseModel):
    run_id: str | None = None
    evidence: EvidencePool = Field(default_factory=EvidencePool)
    gaps: list[Gap] = Field(default_factory=list)
    coverage: dict[ResearchKind, bool] = Field(default_factory=dict)
    locations: dict[str, LocationResult] = Field(default_factory=dict)
    matrix: NetworkMatrix | None = None
    road_routes: dict[ResearchKind, RouteResult] = Field(default_factory=dict)
    forecast: ForecastResponse | None = None
    forecast_attribution: str | None = None
    completed_tasks: list[ResearchKind] = Field(default_factory=list)
    proposal_decisions: list[ProposalDecision] = Field(default_factory=list)
    passage_counts: list[dict[ResearchKind, tuple[int, int, dict[ClaimType, int]]]] = Field(default_factory=list)
    accommodation: AccommodationPage = Field(default_factory=AccommodationPage)
    latency_seconds: float = 0
    provider_usage: dict[str, dict[str, int | float]] = Field(default_factory=dict)
    categories: ResearchCategories = Field(default_factory=ResearchCategories)
    searches: list[SearchDiagnostic] = Field(default_factory=list)
    retrieved_documents: list[dict[ResearchKind, int]] = Field(default_factory=list)
    price_rejections: dict[ResearchKind, dict[Rejection, int]] = Field(default_factory=dict)
    destination_context: DestinationContext | None = None
    destination_resolution: DestinationResolution | None = None
    origin_resolution: DestinationResolution | None = None
    stage_seconds: dict[str, float] = Field(default_factory=dict)
    itinerary_ready: bool = False
    verified_attraction_target: int = 0
    places_discovery: list[dict[str, int | bool]] = Field(default_factory=list)
    budget_complete: bool = False
    budget_missing: list[ResearchKind] = Field(default_factory=list)


def search_link(query: str) -> HttpUrl:
    return HttpUrl("https://www.google.com/search?" + urlencode({"q": query}))


def needs(requirements: ConfirmedTripRequirements, *, weather_relevant: bool, today: date) -> list[ResearchTask]:
    tasks = [ResearchTask(kind=ResearchKind.GEO, dependencies=()),
             ResearchTask(kind=ResearchKind.DESTINATION, mandatory=False),
             ResearchTask(kind=ResearchKind.ATTRACTIONS)]
    covered = {cost.component for cost in requirements.confirmed_expenses if cost.coverage == ExpenseCoverage.FULL}
    booked = {item.direction for item in requirements.existing_bookings if isinstance(item, IntercityBooking)}
    if (ExpenseComponent.ACCOMMODATION not in covered
            and (requirements.accommodation is None or requirements.accommodation.stay_nights != 0)):
        tasks.append(ResearchTask(kind=ResearchKind.ACCOMMODATION))
    if ExpenseComponent.FOOD not in covered:
        tasks.append(ResearchTask(kind=ResearchKind.FOOD))
    vehicle = requirements.transport.vehicle
    local = requirements.transport.local_modes
    if ExpenseComponent.LOCAL_TRANSPORT not in covered and (
        (not local and not (vehicle and vehicle.use_locally)) or any(mode != "walking" for mode in local or ())
    ):
        tasks.append(ResearchTask(kind=ResearchKind.LOCAL))
    for side, kind, component in (
        (JourneyDirection.OUTBOUND, ResearchKind.OUTBOUND, ExpenseComponent.OUTBOUND_INTERCITY),
        (JourneyDirection.RETURN, ResearchKind.RETURN, ExpenseComponent.RETURN_INTERCITY),
    ):
        if side == JourneyDirection.RETURN and not requirements.transport.return_required:
            continue
        option = requirements.transport.selected_mode(side)
        own_car = option is not None and option.mode == IntercityMode.OWN_CAR
        if own_car or (side not in booked and component not in covered):
            tasks.append(ResearchTask(kind=kind))
    unpriced_car_leg = any(
        task.kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN}
        and direction(requirements, task.kind)[2] == "own_car"
        and (ExpenseComponent.OUTBOUND_INTERCITY if task.kind == ResearchKind.OUTBOUND
             else ExpenseComponent.RETURN_INTERCITY) not in covered
        for task in tasks
    )
    if vehicle:
        unpriced_local_drive = vehicle.use_locally and ExpenseComponent.LOCAL_TRANSPORT not in covered
        if ((unpriced_car_leg or unpriced_local_drive) and vehicle.fuel_type in {"petrol", "diesel"}
                and vehicle.fuel_price_inr_per_litre is None):
            tasks.append(ResearchTask(kind=ResearchKind.FUEL))
        if unpriced_car_leg and vehicle.tolls_inr is None:
            tasks.append(ResearchTask(kind=ResearchKind.TOLLS))
    dates = requirements.travel_dates
    if (weather_relevant and isinstance(dates, ExactTravelDates)
            and today <= dates.start_date and (dates.start_date - today).days + requirements.duration_days <= 16):
        tasks.append(ResearchTask(kind=ResearchKind.WEATHER, mandatory=False))
    return tasks


def validate_plan(tasks: list[ResearchTask]) -> list[ResearchTask]:
    by_kind = {task.kind: task for task in tasks}
    if len(tasks) != len(by_kind) or len(tasks) > TASK_LIMIT:
        raise ValueError("invalid task inventory")
    if any(not set(task.dependencies) <= set(by_kind) or task.kind in task.dependencies for task in tasks):
        raise ValueError("invalid task dependency")
    pending = list(by_kind)
    validated = []
    while pending:
        ready = [kind for kind in pending if not set(pending).intersection(by_kind[kind].dependencies)]
        if not ready:
            raise ValueError("cyclic research dependencies")
        validated.extend(by_kind[kind] for kind in ready)
        pending = [kind for kind in pending if kind not in ready]
    return validated


class GuideListings(HTMLParser):
    """Read named listings only from the guide's See section."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.section = ""
        self.heading: list[str] | None = None
        self.listing: list[str] | None = None
        self.names: list[str] = []
        self.span_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "h2":
            self.heading = []
        if tag == "span" and self.listing is not None:
            self.span_depth += 1
        elif tag == "span" and self.section.casefold() == "see":
            classes = (dict(attrs).get("class") or "").split()
            if "listing-name" in classes:
                self.listing = []
                self.span_depth = 1

    def handle_endtag(self, tag):
        if tag == "h2" and self.heading is not None:
            self.section = compact("".join(self.heading))
            self.heading = None
        if tag == "span" and self.listing is not None:
            self.span_depth -= 1
            if self.span_depth == 0:
                name = compact("".join(self.listing))
                if re.fullmatch(r"[\w .,'()-]{3,90}", name) and name not in self.names:
                    self.names.append(name)
                self.listing = None

    def handle_data(self, data):
        if self.heading is not None:
            self.heading.append(data)
        if self.listing is not None:
            self.listing.append(data)


def direction(requirements: ConfirmedTripRequirements, kind: ResearchKind) -> tuple[str, str, str | None]:
    outbound = kind == ResearchKind.OUTBOUND
    selected = requirements.transport.selected_mode(JourneyDirection.OUTBOUND if outbound else JourneyDirection.RETURN)
    origin, destination = (name.partition(",")[0].strip() for name in
                           (requirements.origin, requirements.destination))
    if not outbound:
        origin, destination = destination, origin
    return origin, destination, selected.mode.value if selected else None


def preference_text(requirements):
    return " ".join(filter(None, [requirements.preferences.comfort, *requirements.preferences.notes,
                                  *requirements.hard_constraints])).lower()


def requested_class(requirements):
    match = re.search(rf"\b({SERVICE_CLASSES})\b", preference_text(requirements))
    return match[0] if match else None


def food_style(requirements):
    match = re.search(rf"\b({FOOD_STYLES})\s+(?:food|meals?|dining)\b", preference_text(requirements))
    return match[1].replace(" ", "-") if match else None


def public_query(requirements: ConfirmedTripRequirements, context: DestinationContext,
                 kind: ResearchKind, *, missing: set[ClaimType] | None = None) -> str | None:
    city = f"{context.city} {context.region}"
    if kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN}:
        origin, destination, mode = direction(requirements, kind)
        if mode not in {"train", "bus", "flight", "hired_taxi"}:
            return None
        focus = ("fare" if missing is None else
                 "ticket prices" if ClaimType.INTERCITY_PRICE in missing else
                 "booking" if ClaimType.BOOKING in missing else "journey duration")
        service = requested_class(requirements)
        basis = "per vehicle" if mode == "hired_taxi" else "per passenger"
        return " ".join(filter(None, (f"{origin} to {destination} {mode.replace('_', ' ')} {focus}",
                                      service, basis)))
    if kind == ResearchKind.FUEL:
        return f"{context.city} current {requirements.transport.vehicle.fuel_type} price INR per litre effective date"
    if kind == ResearchKind.TOLLS:
        return f"{requirements.origin.split(',')[0]} to {context.city} car tolls one way per vehicle"

    if kind == ResearchKind.ATTRACTIONS:
        interests = [" ".join(re.findall(r"[^\W\d_]+", value))[:40]
                     for value in requirements.preferences.interests[:3]]
        focus = " ".join(filter(None, interests)) or "sightseeing nature culture"
        return (f"{context.city} {context.region} nearby {focus} places to visit" if missing
                else f"{context.city} {focus} attractions visitor opening hours")
    focus = {
        ResearchKind.ACCOMMODATION: "budget hotel cost per night",
        ResearchKind.FOOD: "food cost per day",
        ResearchKind.LOCAL: "public transport ticket fare",
    }.get(kind)
    if kind == ResearchKind.ACCOMMODATION:
        lodging = requirements.accommodation
        category = lodging.category.value.replace("_", "-") if lodging and lodging.category else ""
        room = lodging.room_type.value + " room" if lodging and lodging.room_type else "room"
        occupants = ("double occupancy" if requirements.travellers == 2 else "single occupancy"
                     if requirements.travellers == 1 else "") if lodging and lodging.room_count == 1 else ""
        focus = " ".join(filter(None, (category, "hotel", room, occupants if missing else "",
                                        "tariff per night" if missing else "cost per night")))
    if kind == ResearchKind.FOOD:
        dietary = re.findall(r"\b(?:vegetarian|vegan|jain|halal)\b", preference_text(requirements))
        focus = " ".join(filter(None, (food_style(requirements), *dict.fromkeys(dietary),
                                       "food meal prices per person" if missing else "food cost per person per day")))
    if kind == ResearchKind.LOCAL:
        modes = {mode.value for mode in requirements.transport.local_modes or ()}
        if modes & {"hired_taxi", "rental_car"}:
            focus = "taxi sightseeing package" if missing is None else "local car rental rates"
        elif "rental_scooter" in modes:
            focus = "scooter rental daily price"
        elif "auto_rickshaw" in modes:
            focus = "auto rickshaw fares"
        elif missing:
            focus = "local bus ticket fare"
    return f"{context.city} {focus}" if focus else None


def combine(*pools: EvidencePool) -> EvidencePool:
    return screen(EvidencePool(
        sources=[source for pool in pools for source in pool.sources],
        entities=[entity for pool in pools for entity in pool.entities],
        evidence=[item for pool in pools for item in pool.evidence],
        conflicts=[item for pool in pools for item in pool.conflicts],
    ))


def missing_claims(kind: ResearchKind, pool: EvidencePool) -> set[ClaimType]:
    claims = {item.claim for item in pool.evidence if item.low is None or item.calculation_ready
              or item.claim in {ClaimType.FUEL_PRICE, ClaimType.TOLL_PRICE}}
    if kind == ResearchKind.FOOD and not any(
        item.claim == ClaimType.FOOD_PRICE and item.unit in {"per_traveller_day", "per_group_day"} and item.calculation_ready
        for item in pool.evidence
    ):
        claims.discard(ClaimType.FOOD_PRICE)
    if kind == ResearchKind.ACCOMMODATION and not any(
        item.claim == ClaimType.ACCOMMODATION_PRICE and item.unit != "per_bed_night" and item.calculation_ready
        for item in pool.evidence
    ):
        claims.discard(ClaimType.ACCOMMODATION_PRICE)
    if kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN} and not any(
        item.claim == ClaimType.SERVICE and item.transit and item.transit.duration_minutes is not None
        for item in pool.evidence
    ):
        claims.discard(ClaimType.SERVICE)
    required = {
        ResearchKind.ATTRACTIONS: {ClaimType.ATTRACTION},
        ResearchKind.ACCOMMODATION: {ClaimType.ACCOMMODATION_PRICE},
        ResearchKind.OUTBOUND: {ClaimType.SERVICE, ClaimType.INTERCITY_PRICE, ClaimType.BOOKING},
        ResearchKind.RETURN: {ClaimType.SERVICE, ClaimType.INTERCITY_PRICE, ClaimType.BOOKING},
        ResearchKind.LOCAL: {ClaimType.LOCAL_PRICE},
        ResearchKind.FOOD: {ClaimType.FOOD_PRICE},
        ResearchKind.FUEL: {ClaimType.FUEL_PRICE},
        ResearchKind.TOLLS: {ClaimType.TOLL_PRICE},
    }.get(kind, set())
    if kind == ResearchKind.ATTRACTIONS and sum(item.claim == ClaimType.ATTRACTION for item in pool.evidence) < 3:
        return {ClaimType.ATTRACTION}
    missing = required - claims
    return missing


class ResearchExecutor:
    def __init__(self, providers: Providers, cache: ResearchStore):
        self.providers, self.cache = providers, cache

    def accommodation_page(self, context: DestinationContext, requirements: ConfirmedTripRequirements,
                           *, previous: list[AccommodationCandidate] = (),
                           remaining: list[AccommodationCandidate] = (), wider: bool = False,
                           expand: bool = True) -> AccommodationPage:
        known = list(previous)
        eligible = []
        constraints = unresolved_hard_constraints(requirements)
        lodging = requirements.accommodation
        if lodging and lodging.room_type and lodging.room_type_strength == "required":
            constraints.append(f"Room type: {lodging.room_type.value}")
        if lodging and lodging.category and lodging.category_strength == "required":
            constraints.append(f"Category: {lodging.category.value}")
        def merge(candidates):
            for item in candidates:
                if any(item.provider_id == other.provider_id or (
                    normalized(item.name) == normalized(other.name) and distance_m(item.point, other.point) <= 150
                ) or (item.website and item.website == other.website and distance_m(item.point, other.point) <= 100)
                       for other in known):
                    continue
                eligible.append(item)
                known.append(item)

        def scan(bounds):
            places = self.providers.places(bounds, accommodation=True)
            candidates = []
            for feature in places.features[:20]:
                prop, point = feature.properties, feature.geometry.coordinates
                name = prop.name.strip()
                region = prop.region or prop.state
                category = any(value.startswith(("accommodation.hotel", "accommodation.guest_house"))
                               for value in prop.categories)
                city = normalized(context.city)
                locality_match = city in {normalized(prop.city), normalized(prop.locality),
                                          *(normalized(part) for part in prop.formatted.split(","))}
                same_region = bool(region and normalized(region) == normalized(context.region))
                same_district = bool(context.county and prop.county and
                                     normalized(prop.county).removesuffix("district")
                                     == normalized(context.county).removesuffix("district"))
                distance = distance_m(context.centroid, point)
                # Geoapify may use the parent municipality/district for the address
                # of a nearby hotel. Do not require an exact locality label when
                # the structured listing, state and physical coordinates corroborate it.
                nearby = same_region and (distance <= 12000 or same_district and distance <= 25000)
                if (not prop.place_id or not is_indian(feature) or not category
                        or not inside(point, context.bounds) or not inside(point, bounds) or not normalized(name)
                        or normalized(name) in {city, "hotel", "guesthouse"}
                        or (region and not same_region)
                        or not (locality_match or nearby or context.is_region and same_region)
                        or re.search(r"\b(?:rooftop restaurant|hotel restaurant)\b", name, re.I)):
                    continue
                if (lodging and lodging.category == "budget" and re.search(r"\bluxury\b|\bfive[- ]star\b", name, re.I)
                        or lodging and lodging.room_type == "private" and re.search(r"\bdormitory.only\b", name, re.I)):
                    continue
                url = HttpUrl("https://www.geoapify.com/places-api/")
                website = None
                if prop.website:
                    try:
                        candidate_url = HttpUrl(prop.website)
                        website = candidate_url if public_url(candidate_url) else None
                    except ValueError:
                        pass
                candidates.append(AccommodationCandidate(
                    provider_id=prop.place_id, name=name, point=point, website=website,
                    address=prop.formatted or prop.label or None,
                    search_url=search_link(f"{name} {context.city} hotel booking"),
                    source=self._document(url, Operation.GEOAPIFY, context.city, "").source,
                    hard_requirements=dict.fromkeys(constraints, "unverified"),
                ))
            # Keep the closest verified leads when a broad area returns many.
            return sorted(candidates, key=lambda item: distance_m(context.centroid, item.point))

        if remaining:
            merge(remaining)
        else:
            west, south, east, north = context.bounds
            lon, lat = context.centroid
            # One compact search for towns, then at most one wider search if fewer
            # than three distinct leads survive. State requests and explicit
            # "more stays" use the wider area directly. Existing quota caps apply.
            compact_bounds = (max(west, lon - .10), max(south, lat - .08),
                              min(east, lon + .10), min(north, lat + .08))
            bounds = context.bounds if wider or previous or context.is_region else compact_bounds
            try:
                merge(scan(bounds))
            except ProviderError as exc:
                return AccommodationPage(gaps=[exc.code])
            if expand and not wider and not previous and len(eligible) < 3 and bounds != context.bounds:
                try:
                    merge(scan(context.bounds))
                except ProviderError as exc:
                    if not eligible:
                        return AccommodationPage(gaps=[exc.code])
        return AccommodationPage(candidates=eligible[:5], remaining=eligible[5:],
                                 gaps=[] if eligible else ["no_new_accommodation_candidates"])

    def _document(self, url: HttpUrl, provider: Operation, title: str, content: str) -> PublicDocument:
        now = datetime.now(UTC)
        return PublicDocument(source=Source(
            id=key_for(str(url), now.isoformat()), url=url, provider=provider,
            source_type=source_type(url), retrieved_at=now,
            attribution=(
                "Wikivoyage contributors (CC BY-SA 4.0); names extracted from article listings"
                if provider == Operation.WIKI
                else "Geoapify / OpenStreetMap contributors" if provider == Operation.GEOAPIFY
                else str(url.host)
            ),
        ), title=compact(title)[:180], text=content[:24000])

    def _guide(self, context: DestinationContext) -> EvidencePool:
        page = self.providers.guide(context.city)
        if page.title.casefold() != context.city.casefold() or page.revid <= 0:
            return EvidencePool()
        parser = GuideListings()
        parser.feed(page.text)
        parser.close()
        url = HttpUrl(f"https://en.wikivoyage.org/wiki/Special:PermanentLink/{page.revid}")
        doc = self._document(url, Operation.WIKI, page.title, "")
        entities, evidence = [], []
        for name in parser.names[:12]:
            if not named_attraction(name):
                continue
            listing = doc.model_copy(update={"text": name})
            result = ground_claim(ClaimProposal(
                source_id=doc.source.id, entity=name, quote=name, claim=ClaimType.ATTRACTION,
            ), listing, kind=ResearchKind.ATTRACTIONS, destination=context.city)
            if result:
                entity, record = result
                entities.append(entity)
                evidence.append(record)
        return EvidencePool(sources=[doc.source], entities=entities, evidence=evidence)

    def _fetch(self, query: str, *, search_log=None, kind=None) -> list[PublicDocument]:
        try:
            response = self.providers.search(query)
        except ProviderError as error:
            if search_log is not None:
                search_log.append(SearchDiagnostic(kind=kind, query=query, error=error.code))
            raise
        if search_log is not None:
            search_log.append(SearchDiagnostic(kind=kind, query=query, results=len(response.results),
                                               price_results=sum(bool(PRICE.search(item.content))
                                                                 for item in response.results)))
        return [self._document(item.url, Operation.TAVILY, item.title, item.content)
                for item in response.results if public_url(item.url)]

    @staticmethod
    def _scope(requirements, context, kind):
        if kind == ResearchKind.TOLLS:
            return requirements.origin.split(",")[0], context.city, "own_car"
        return (direction(requirements, kind) if kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN}
                else (None, context.city, None))

    @staticmethod
    def _interpret(passage, claim, entity, kind, scope, span=None):
        origin, destination, mode = scope
        if claim in PRICE_UNITS and not passage.context_complete:
            return Rejection.APPLICABILITY_UNVERIFIED
        if entity is not None and (origin or (claim in PRICE_UNITS and claim != ClaimType.ACCOMMODATION_PRICE)):
            return Rejection.ENTITY_NOT_SUPPORTED
        if kind == ResearchKind.ATTRACTIONS and (not entity or not named_attraction(entity)):
            return Rejection.ENTITY_NOT_SUPPORTED
        if span is not None:
            original, selected = compact(passage.text), compact(span)
            offset = original.find(selected)
            if offset < 0:
                return Rejection.QUOTE_NOT_FOUND
            outside = original[:offset] + " " + original[offset + len(selected):]
            if claim in PRICE_UNITS and re.search(
                r"\b(?:double occupancy|before taxes|tax(?:es)? extra|GST extra|breakfast|round.trip|"
                r"group minimum|per group|package only|blackout)\b|\d{4}-\d{2}-\d{2}", outside, re.I
            ) and not (claim == ClaimType.INTERCITY_PRICE and selected in map(str.strip, original.split(";"))
                       and ";" in original and all(re.search(SERVICE_CLASSES, part, re.I) and PRICE.search(part)
                                                    for part in original.split(";"))):
                return Rejection.APPLICABILITY_UNVERIFIED
        return assess_claim(ClaimProposal(source_id=passage.document.source.id, entity=entity or "",
                                          claim=claim, quote=span or passage.text), passage.document,
                            kind=kind, origin=origin, destination=destination, mode=mode,
                            heading=passage.heading)

    @staticmethod
    def _applicable(match, requirements, kind):
        entity, record = match
        if record.low is None:
            return match
        scope = record.applicability
        dates = requirements.travel_dates
        lodging = requirements.accommodation
        if (kind == ResearchKind.ACCOMMODATION and lodging and lodging.category
                and scope.price_scope == "category"):
            if not entity.name.startswith(lodging.category.value.replace("_", "-") + " "):
                return Rejection.APPLICABILITY_UNVERIFIED
            if scope.occupancy and lodging.room_count == 1 and scope.occupancy != requirements.travellers:
                return Rejection.APPLICABILITY_UNVERIFIED
            if lodging.room_type == "private" and record.unit == "per_bed_night":
                return Rejection.APPLICABILITY_UNVERIFIED
        if kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN}:
            service = requested_class(requirements)
            if service and service != scope.service_class:
                return Rejection.APPLICABILITY_UNVERIFIED
        if scope.valid_from and kind != ResearchKind.FUEL:
            if not isinstance(dates, ExactTravelDates):
                return Rejection.APPLICABILITY_UNVERIFIED
            start = dates.start_date
            end = start + timedelta(days=requirements.duration_days - 1)
            if kind == ResearchKind.ACCOMMODATION:
                nights = lodging.stay_nights if lodging and lodging.stay_nights else max(1, requirements.duration_days - 1)
                dates_to_check = start, start + timedelta(days=nights - 1)
            else:
                dates_to_check = (end if kind == ResearchKind.RETURN else start,)
            if any(not scope.valid_from <= day <= scope.valid_to for day in dates_to_check):
                return Rejection.APPLICABILITY_UNVERIFIED
        if kind == ResearchKind.FUEL:
            fuel_terms = set(re.findall(r"\b(?:petrol|diesel)\b", record.span, re.I))
            if {term.lower() for term in fuel_terms} != {requirements.transport.vehicle.fuel_type}:
                return Rejection.APPLICABILITY_UNVERIFIED
        preferred_food = food_style(requirements)
        if kind == ResearchKind.FOOD and (
            scope.spending_style != preferred_food or record.unit in {"per_meal", "per_meal_package"}
        ):
            record = record.model_copy(update={"calculation_ready": False})
        if kind == ResearchKind.LOCAL and scope.local_mode and (
            scope.local_mode not in {"taxi", "cab"}
            or (requirements.transport.local_modes
                and not {"hired_taxi", "rental_car"}.intersection(requirements.transport.local_modes))
        ):
            # A local operator fare is retained without turning it into a daily allowance.
            record = record.model_copy(update={"calculation_ready": False})
        return entity, record

    def _passages(self, documents, kind, scope, *, price_rejections=None, requirements=None):
        ranked = {}
        for document in documents:
            title_name = re.split(r"\s+[|:–—-]\s+|,", document.title, maxsplit=1)[0]
            names = ([title_name] if kind == ResearchKind.ATTRACTIONS
                     and len(title_name.split()) in range(2, 6) and normalized(title_name) != normalized(scope[1])
                     and not re.search(r"\b(?:best|top|guide|places|attractions|visitor)\b", title_name, re.I)
                     else [None])
            allowed = ({ClaimType.ACCOMMODATION_PRICE} if kind == ResearchKind.ACCOMMODATION
                       else ALLOWED_CLAIMS[kind])
            for passage in source_passages(document):
                if passage.id in ranked:
                    continue
                accepted = []
                for claim in sorted(allowed):
                    for name in (names if not (scope[0] or claim in PRICE_UNITS) else [None]):
                        spans = [None]
                        if claim == ClaimType.ACCOMMODATION_PRICE and name is None:
                            property_name = title_name.strip()
                            if (2 <= len(property_name.split()) <= 8
                                    and re.search(r"\b(?:hotel|inn|guesthouse|resort)\b", property_name, re.I)
                                    and not re.search(r"\b(?:budget|mid.range|premium|best|top|prices?|tariffs?)\b",
                                                      property_name, re.I)):
                                name = property_name
                        if claim == ClaimType.INTERCITY_PRICE and ";" in passage.text:
                            # Each clause must state its own class and unit. Only the route may come from the title.
                            spans += [clause.strip() for clause in passage.text.split(";")
                                      if PRICE.search(clause) and re.search(SERVICE_CLASSES, clause, re.I)]
                        for span in spans:
                            decision = self._interpret(passage, claim, name, kind, scope, span)
                            if requirements and not isinstance(decision, Rejection):
                                decision = self._applicable(decision, requirements, kind)
                            if not isinstance(decision, Rejection):
                                accepted.append(decision)
                            elif price_rejections is not None and claim in PRICE_UNITS and PRICE.search(passage.text):
                                price_rejections[decision] += 1
                has_price = bool(PRICE.search(passage.text))
                semantic = (kind == ResearchKind.ATTRACTIONS and not has_price
                            and bool(re.search(r"private room|double room|twin room|hotel|guesthouse|fort|museum|opens",
                                               passage.text, re.I)))
                if accepted or semantic or (has_price and ALLOWED_CLAIMS[kind] & PRICE_UNITS.keys()):
                    ranked[passage.id] = (passage, accepted, semantic)
        return sorted(ranked.values(), key=lambda item: -len(item[1]))

    def _synthesise(self, documents, requirements, context, result, *, followup=False, known_properties=()):
        """Interpret source packets directly, with a bounded deterministic fallback."""
        pools = {kind: EvidencePool() for kind in documents}
        ranked = {}
        for kind, entries in documents.items():
            origin, city, mode = self._scope(requirements, context, kind)
            category = requirements.accommodation.category if requirements.accommodation else None
            def score(doc):
                text = doc.title + " " + packet(doc, category=kind)
                terms = [city, origin, mode, category if kind == ResearchKind.ACCOMMODATION else None]
                return (sum(3 for term in terms if term and mentions(term, text))
                        + 2 * bool(PRICE.search(text))
                        + bool(re.search(r"per|hours|rooms|opens|trail|built", text, re.I))
                        + (doc.source.source_type.value in {"official", "operator"}))
            unique = {}
            for doc in sorted(entries, key=score, reverse=True):
                url = urlsplit(str(doc.source.url))
                unique.setdefault((url.hostname, url.path.rstrip("/"), url.query), doc)
            ranked[kind] = list(unique.values())[:3]
        packets = {}
        for rank in range(3):
            for kind, entries in ranked.items():
                if rank >= len(entries):
                    continue
                doc = entries[rank]
                text = packet(doc, category=kind)
                if text:
                    packets[str(len(packets) + 1)] = kind, doc, text
        # Round-robin category coverage keeps the first source of each task ahead
        # of extra sources from earlier tasks.
        remaining = list(packets)
        supplied = Counter()
        for _ in range(1 if followup else 2):
            batch = {}
            headroom = self.providers.structured_headroom() if isinstance(self.providers, Providers) else 8000
            ceiling = min(5600, headroom - 2900)
            for ref in remaining:
                kind, doc, text = packets[ref]
                origin, destination, mode = self._scope(requirements, context, kind)
                entry = {"task": kind, "title": doc.title, "text": text,
                         "route": [origin, destination, mode], "claims": sorted(ALLOWED_CLAIMS[kind])}
                if batch_size(SYSTEM, {"sources": {**batch, ref: entry}}, 900) <= ceiling:
                    batch[ref] = entry
            if not batch:
                break
            remaining = [ref for ref in remaining if ref not in batch]
            supplied.update(packets[ref][0] for ref in batch)
            try:
                reply = self.providers.structured(Interpretation, SYSTEM, {"sources": batch}, max_tokens=900)
            except ProviderError as error:
                for kind in dict.fromkeys(packets[ref][0] for ref in batch):
                    result.gaps.append(Gap(kind=kind, reason=f"synthesis:{error.code}", mandatory=False))
                continue
            for item in reply.observations[:6]:
                if item.ref not in batch:
                    result.proposal_decisions.append(ProposalDecision(
                        claim=item.claim, rejection=Rejection.UNKNOWN_REFERENCE))
                    continue
                kind, doc, text = packets[item.ref]
                try:
                    verdict = assess_selection(item, doc, text, kind, self._scope(requirements, context, kind),
                                                 known_properties=known_properties)
                except ValidationError as error:
                    # Emit field paths and validation types only; never log source text or model payloads.
                    fields = [(row["loc"], row["type"]) for row in error.errors(
                        include_input=False, include_context=False, include_url=False)]
                    logging.getLogger(__name__).warning("Evidence schema failure: %s", fields)
                    verdict = Rejection.INTERNAL_VALIDATION_FAILED
                decision = ProposalDecision(claim=item.claim, task=kind)
                result.proposal_decisions.append(decision)
                if isinstance(verdict, Rejection):
                    decision.rejection = verdict
                    continue
                entity, record = verdict
                scope = record.applicability
                if record.low is not None:
                    if not record.calculation_ready:
                        decision.limitations.append(
                            Rejection.DATE_APPLICABILITY_UNCERTAIN if kind == ResearchKind.FUEL
                            else Rejection.MISSING_CALCULATION_QUANTITY)
                    if scope.taxes_included is None:
                        decision.limitations.append(Rejection.OPTIONAL_CONDITION_UNKNOWN)
                    service = requested_class(requirements) if kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN} else None
                    if service and scope.service_class and service != scope.service_class:
                        decision.limitations.append(Rejection.SERVICE_CLASS_MISMATCH)
                pools[kind].sources.append(doc.source)
                pools[kind].entities.append(entity)
                pools[kind].evidence.append(record)
        counts = result.passage_counts[-1]
        for kind, entries in documents.items():
            pool = pools[kind]
            missing = missing_claims(kind, pool)
            if missing:
                rejections = Counter(result.price_rejections.get(kind, {}))
                ranked = self._passages(entries, kind, self._scope(requirements, context, kind),
                                        price_rejections=rejections, requirements=requirements)
                if rejections:
                    result.price_rejections[kind] = dict(rejections)
                for passage, accepted, _ in ranked:
                    for entity, record in accepted:
                        if record.claim in missing:
                            pool.sources.append(passage.document.source)
                            pool.entities.append(entity)
                            pool.evidence.append(record)
            counts[kind] = (len(entries), supplied[kind], dict(Counter(row.claim for row in pool.evidence)))
        return {kind: screen(pool) for kind, pool in pools.items()}

    def _enrich_or_search(self, query, kind, scope, missing, documents, extracted_urls, searches=None, *, recover=True):
        origin, destination, mode = scope
        relevant = {
            str(doc.source.url): doc for doc in documents
            if str(doc.source.url) not in extracted_urls and mentions(destination, doc.title)
            and (not origin or (mentions(origin, doc.title) and mentions(mode or "", doc.title)))
            and (doc.source.source_type.value in {"official", "operator", "listing", "guide"}
                 or (origin and re.search(r"fare|rail|train|ticket", doc.title, re.I))
                 or (kind == ResearchKind.ACCOMMODATION and re.search(
                     r"room|hotel|accommodation|guesthouse", doc.title, re.I))
                 or (kind == ResearchKind.FOOD and re.search(r"food|meals?|budget", doc.title, re.I))
                 or (kind == ResearchKind.LOCAL and re.search(r"transport|metro|bus|fare", doc.title, re.I)))
        }
        if relevant and missing:
            urls = [doc.source.url for doc in list(relevant.values())[:2]]
            extracted_urls.update(map(str, urls))
            try:
                extracted = self.providers.extract(urls)
            except ProviderError as exc:
                if exc.code == "quota_exhausted" or not recover:
                    raise
                return self._fetch(query, search_log=searches, kind=kind)
            enriched = [
                relevant[str(page.url)].model_copy(update={"text": page.raw_content[:24000]})
                for page in extracted.results if str(page.url) in relevant
            ]
            return enriched if enriched or not recover else self._fetch(query, search_log=searches, kind=kind)
        return self._fetch(query, search_log=searches, kind=kind)

    def execute(self, requirements: ConfirmedTripRequirements, *, weather_relevant: bool = False,
                today: date | None = None, on_verified=None) -> ResearchResult:
        started = perf_counter()
        result = self._execute(requirements, weather_relevant=weather_relevant, today=today, on_verified=on_verified)
        result.latency_seconds = perf_counter() - started
        for operation, seconds, units, status in getattr(self.providers, "attempts", ()):
            usage = result.provider_usage.setdefault(operation.value, {
                "requests": 0, "reported_units": 0, "unreported_requests": 0, "seconds": 0, "http_errors": 0,
            })
            usage["requests"] += 1
            usage["reported_units"] += units or 0
            usage["unreported_requests"] += units is None
            usage["seconds"] += seconds
            usage["http_errors"] += status is None or status >= 400
        return result

    def _execute(self, requirements: ConfirmedTripRequirements, *, weather_relevant: bool = False,
                 today: date | None = None, on_verified=None) -> ResearchResult:
        today = today or datetime.now(IST).date()
        tasks = needs(requirements, weather_relevant=weather_relevant, today=today)
        result = ResearchResult()
        if not all(public_city_name(name) for name in (requirements.origin, requirements.destination)):
            result.gaps.append(Gap(kind=ResearchKind.GEO, reason="public_city_name_required"))
            return result
        stage_started = perf_counter()
        resolution = self._resolve_destination(requirements.destination)
        result.destination_resolution = resolution
        context = resolution.context
        if not context:
            reason = "ambiguous_destination" if resolution.status == "ambiguous" else "destination_unverified"
            result.gaps.append(Gap(kind=ResearchKind.GEO, reason=reason))
            return result
        if any(direction(requirements, kind)[2] not in {None, "no_preference"}
               for kind in (ResearchKind.OUTBOUND, ResearchKind.RETURN)):
            result.origin_resolution = self._resolve_destination(requirements.origin)
            if not result.origin_resolution.context:
                result.gaps.append(Gap(kind=ResearchKind.GEO, reason=f"origin_{result.origin_resolution.status}"))
                return result
        result.stage_seconds["geography"] = perf_counter() - stage_started
        stage_started = perf_counter()
        result.completed_tasks.append(ResearchKind.GEO)
        result.coverage[ResearchKind.GEO] = True
        result.destination_context = context
        if on_verified:
            on_verified()
        pools = {}
        pending = {}
        cache_keys = {}
        for task in tasks:
            query = public_query(requirements, context, task.kind)
            if query is None:
                continue
            namespace = "research-selection-v2"
            cache_key = key_for(namespace, task.kind, query)
            cache_keys[task.kind] = cache_key
            cached = self.cache.get(cache_key)
            if cached is not None:
                pools[task.kind] = cached
            if cached is not None and not missing_claims(task.kind, cached):
                result.completed_tasks.append(task.kind)
            else:
                pending[task.kind] = query
        tasks = validate_plan(tasks)
        tasks.sort(key=lambda task: task.kind == ResearchKind.ATTRACTIONS)

        documents = {}
        extracted_urls: set[str] = set()
        issued_queries = set(pending.values())
        with ThreadPoolExecutor(max_workers=3) as workers:
            hotels = (workers.submit(self.accommodation_page, context, requirements, expand=False)
                      if any(task.kind == ResearchKind.ACCOMMODATION for task in tasks)
                      and not any(isinstance(item, AccommodationBooking) for item in requirements.existing_bookings) else None)
            jobs = {task.kind: workers.submit(self._fetch, pending[task.kind], search_log=result.searches, kind=task.kind)
                    for task in tasks if task.kind in pending}
            guide = (workers.submit(self._guide, context)
                     if missing_claims(ResearchKind.ATTRACTIONS,
                                       pools.get(ResearchKind.ATTRACTIONS, EvidencePool())) else None)
            for kind, job in jobs.items():
                try:
                    documents[kind] = job.result()
                    if documents[kind]:
                        result.completed_tasks.append(kind)
                    else:
                        result.gaps.append(Gap(kind=kind, reason="no_search_results"))
                except ProviderError as exc:
                    result.gaps.append(Gap(kind=kind, reason=exc.code))
            try:
                wiki = guide.result() if guide else EvidencePool()
                pools[ResearchKind.ATTRACTIONS] = combine(pools.get(ResearchKind.ATTRACTIONS, EvidencePool()), wiki)
                if wiki.evidence:
                    result.completed_tasks.append(ResearchKind.DESTINATION)
                    result.coverage[ResearchKind.DESTINATION] = True
            except ProviderError as exc:
                result.gaps.append(Gap(kind=ResearchKind.DESTINATION, reason=exc.code, mandatory=False))
            if hotels:
                result.accommodation = hotels.result()

        result.stage_seconds["initial_retrieval"] = perf_counter() - stage_started
        for round_index in range(2):
            stage_started = perf_counter()
            result.retrieved_documents.append({kind: len(entries) for kind, entries in documents.items()})
            counts = {}
            result.passage_counts.append(counts)
            extracted = self._synthesise(
                documents, requirements, context, result, followup=round_index == 1,
                known_properties=[candidate.name for candidate in result.accommodation.candidates + result.accommodation.remaining],
            )
            for kind, pool in extracted.items():
                pools[kind] = combine(pools.get(kind, EvidencePool()), pool)
            result.stage_seconds[f"interpretation_{round_index + 1}"] = perf_counter() - stage_started
            if round_index == 1:
                break
            stage_started = perf_counter()
            priority = (ResearchKind.ATTRACTIONS, ResearchKind.OUTBOUND, ResearchKind.RETURN, ResearchKind.LOCAL)
            first_documents, documents = documents, {}
            follow_ups = 0
            for kind in priority:
                if follow_ups == FOLLOW_UP_LIMIT or kind not in pending:
                    continue
                missing = missing_claims(kind, pools.get(kind, EvidencePool()))
                if not missing:
                    continue
                query = public_query(requirements, context, kind, missing=missing)
                if not query or query in issued_queries:
                    continue
                issued_queries.add(query)
                follow_ups += 1
                try:
                    # One Tavily operation per slot, even if no information is recovered.
                    documents[kind] = self._enrich_or_search(
                        query, kind, self._scope(requirements, context, kind), missing,
                        first_documents.get(kind, []), extracted_urls, result.searches,
                        recover=False,
                    )
                except ProviderError as exc:
                    result.gaps.append(Gap(kind=kind, reason=f"gap_retrieval:{exc.code}"))
                    if exc.code == "quota_exhausted":
                        break
            result.stage_seconds["follow_up_retrieval"] = perf_counter() - stage_started
            if not documents:
                break

        stage_started = perf_counter()
        self._finish(requirements, context, tasks, pools, result, today)
        # Let sightseeing discovery use its Geoapify allowance before widening the hotel search.
        existing_stays = result.accommodation.candidates + result.accommodation.remaining
        if (hotels is not None and result.itinerary_ready and not context.is_region
                and len(existing_stays) < 3
                and all(gap == "no_new_accommodation_candidates" for gap in result.accommodation.gaps)):
            extra_stays = self.accommodation_page(context, requirements, previous=existing_stays, wider=True)
            combined = existing_stays + extra_stays.candidates + extra_stays.remaining
            result.accommodation = AccommodationPage(candidates=combined[:5], remaining=combined[5:],
                gaps=extra_stays.gaps if not combined else [])
        result.stage_seconds["geographic_enrichment"] = perf_counter() - stage_started
        evidence = result.evidence.evidence
        entities = {item.id: item for item in result.evidence.entities}
        sources = {item.id: item for item in result.evidence.sources}
        result.categories = ResearchCategories(
            category_rates=[item for item in evidence if item.claim == ClaimType.ACCOMMODATION_PRICE],
            food=[item for item in evidence if item.claim == ClaimType.FOOD_PRICE],
            local_transport=[item for item in evidence if item.claim == ClaimType.LOCAL_PRICE],
            attractions=[item for item in entities.values() if item.kind == ResearchKind.ATTRACTIONS
                         and any(record.entity_id == item.id for record in evidence)],
            intercity={kind: IntercityEvidence(
                fares=[item for item in evidence if entities[item.entity_id].kind == kind
                       and item.claim == ClaimType.INTERCITY_PRICE],
                services=[item for item in evidence if entities[item.entity_id].kind == kind
                          and item.claim == ClaimType.SERVICE],
                booking_links=[item for item in evidence if entities[item.entity_id].kind == kind
                               and item.claim == ClaimType.BOOKING],
                search_url=search_link(f"{origin} to {destination} {mode} booking")
                if mode in {"train", "bus", "flight", "hired_taxi"} else None,
            ) for kind in (ResearchKind.OUTBOUND, ResearchKind.RETURN)
                if any(task.kind == kind for task in tasks)
                for origin, destination, mode in (direction(requirements, kind),)},
        )
        budget_claims = {
            ResearchKind.ACCOMMODATION: ClaimType.ACCOMMODATION_PRICE,
            ResearchKind.FOOD: ClaimType.FOOD_PRICE,
            ResearchKind.LOCAL: ClaimType.LOCAL_PRICE,
            ResearchKind.OUTBOUND: ClaimType.INTERCITY_PRICE,
            ResearchKind.RETURN: ClaimType.INTERCITY_PRICE,
        }
        for task in tasks:
            claim = budget_claims.get(task.kind)
            if claim is None:
                continue
            if task.kind in result.road_routes or claim in missing_claims(
                task.kind, pools.get(task.kind, EvidencePool())
            ):
                result.budget_missing.append(task.kind)
        known_expenses = {item.component for item in requirements.confirmed_expenses
                          if item.coverage == ExpenseCoverage.FULL}
        for booking in requirements.existing_bookings:
            if isinstance(booking, IntercityBooking):
                bucket, component = ((ResearchKind.OUTBOUND, ExpenseComponent.OUTBOUND_INTERCITY)
                                     if booking.direction == JourneyDirection.OUTBOUND else
                                     (ResearchKind.RETURN, ExpenseComponent.RETURN_INTERCITY))
                if component not in known_expenses and bucket not in result.budget_missing:
                    result.budget_missing.append(bucket)
                    result.gaps.append(Gap(kind=bucket, reason="booked_fare_amount_unknown"))
        result.budget_complete = not result.budget_missing
        if any(task.kind == ResearchKind.ACCOMMODATION for task in tasks):
            bookings = {normalized(entities[item.entity_id].name): sources[item.source_id].url
                        for item in evidence if item.claim == ClaimType.BOOKING
                        and entities[item.entity_id].kind == ResearchKind.ACCOMMODATION}
            room_support = {normalized(entities[item.entity_id].name): sources[item.source_id].url
                            for item in evidence if item.claim == ClaimType.PRIVATE_ROOM}
            properties = result.accommodation.candidates + result.accommodation.remaining
            known = {normalized(candidate.name) for candidate in properties}
            candidate_rows = [row for row in evidence if row.claim == ClaimType.LODGING
                              and normalized(entities[row.entity_id].name) not in known
                              and public_city_name(entities[row.entity_id].name)]
            category = requirements.accommodation.category if requirements.accommodation else None
            if candidate_rows and not any(isinstance(item, AccommodationBooking) for item in requirements.existing_bookings):
                row = min(candidate_rows, key=lambda item: item.applicability.spending_style != category)
                name = entities[row.entity_id].name
                match_location_result = locate(self.providers, EntityQuery(name=name), context)
                if match_location_result.point:
                    lodging = requirements.accommodation
                    constraints = {}
                    if lodging and lodging.room_type and lodging.room_type_strength == "required":
                        constraints[f"Room type: {lodging.room_type.value}"] = "unverified"
                    if lodging and lodging.category and lodging.category_strength == "required":
                        constraints[f"Category: {lodging.category.value}"] = "unverified"
                    properties.append(AccommodationCandidate(
                        provider_id=row.entity_id, name=name, point=match_location_result.point,
                        source=sources[row.source_id], search_url=search_link(f"{name} {context.city} hotel booking"),
                        hard_requirements=constraints,
                    ))
            for candidate in properties:
                name = normalized(candidate.name)
                candidate.booking_url = bookings.get(name)
                if name in room_support:
                    candidate.preference_evidence.append("Private room reported")
                    candidate.suitability_url = room_support[name]
                    if "Room type: private" in candidate.hard_requirements:
                        candidate.hard_requirements["Room type: private"] = "supported"
                for row in evidence:
                    if normalized(entities[row.entity_id].name) != name:
                        continue
                    if row.claim == ClaimType.LODGING and row.applicability.spending_style:
                        category = row.applicability.spending_style
                        candidate.preference_evidence.append(category.replace("_", " ").capitalize() + " category reported")
                        if f"Category: {category}" in candidate.hard_requirements:
                            candidate.hard_requirements[f"Category: {category}"] = "supported"
                        candidate.suitability_url = sources[row.source_id].url
                    if (row.claim == ClaimType.ACCOMMODATION_PRICE and row.applicability.price_scope == "property"
                            and row.applicability.occupancy is None and row.applicability.valid_from is None
                            and row.applicability.valid_to is None):
                        candidate.indicative_room_low = row.low
                        candidate.indicative_room_high = row.high
                        candidate.suitability_url = sources[row.source_id].url
            match = category.value.replace("_", " ").capitalize() + " category reported" if category else ""
            properties.sort(key=lambda candidate: (
                any(value == "unverified" for value in candidate.hard_requirements.values()),
                match not in candidate.preference_evidence,
                not candidate.preference_evidence, candidate.booking_url is None,
            ))
            result.accommodation.candidates, result.accommodation.remaining = properties[:5], properties[5:]
            if not result.accommodation.candidates:
                result.coverage[ResearchKind.ACCOMMODATION] = False
                result.gaps.append(Gap(kind=ResearchKind.ACCOMMODATION, reason="no_verified_map_candidates"))
            elif any("unverified" in item.hard_requirements.values() for item in result.accommodation.candidates):
                result.gaps.append(Gap(kind=ResearchKind.ACCOMMODATION, reason="hard_requirements_unverified"))
        for kind, pool in pools.items():
            if kind in cache_keys:
                self.cache.put(cache_keys[kind], pool)
        return result

    def _destination(self, name: str) -> DestinationContext | None:
        return self._resolve_destination(name).context

    def _resolve_destination(self, name: str) -> DestinationResolution:
        key = key_for("phase3-destination-v1", name.casefold())
        cached = self.cache.get_destination(key)
        if cached is not None:
            return DestinationResolution(status="verified", candidates=[cached])
        qualified = name if normalized(name.rsplit(",", 1)[-1]) == "india" else name + ", India"
        for request, query in ((self.providers.geocode, qualified),
                               (self.providers.geoapify_geocode, qualified),
                               (self.providers.geocode, name),
                               (self.providers.geoapify_geocode, name)):
            try:
                response = request(query)
            except ProviderError:
                continue
            resolution = resolve_destination(name, response.features)
            if resolution.context:
                self.cache.put_destination(key, resolution.context)
            if resolution.status != "unresolved":
                return resolution
        return DestinationResolution(status="unresolved")

    def _finish(self, requirements: ConfirmedTripRequirements, context: DestinationContext,
                tasks: list[ResearchTask], pools: dict, result: ResearchResult, today: date) -> None:
        origin = result.origin_resolution.context if result.origin_resolution else None
        for task in tasks:
            kind = task.kind
            if kind in {ResearchKind.OUTBOUND, ResearchKind.RETURN}:
                _, _, mode = direction(requirements, kind)
                if mode == "own_car":
                    points = [origin.centroid if origin else None, context.centroid]
                    routed = route(self.providers, points if kind == ResearchKind.OUTBOUND else points[::-1],
                                   "driving-car")
                    result.road_routes[kind] = routed
                    result.completed_tasks.append(kind)
                    result.coverage[kind] = routed.status == "verified_network"
                    if not result.coverage[kind]:
                        result.gaps.append(Gap(kind=kind, reason="road_route_unverified"))
                    continue
        target = max(2, min(14, requirements.duration_days - int(requirements.transport.return_required)
                            + int(requirements.preferences.pace == "fast")))
        result.verified_attraction_target = target
        mapped = EvidencePool()
        known_names = {}
        known_ids = set()
        for expanded in (False, True):
            if len({item.point for item in result.locations.values() if item.point}) >= target:
                break
            try:
                places = self.providers.places(sightseeing_bounds(context, expanded=expanded))
            except ProviderError as exc:
                result.gaps.append(Gap(kind=ResearchKind.ATTRACTIONS, reason=f"geoapify:{exc.code}"))
                break
            accepted = 0
            for item in sorted(places.features, key=lambda row: distance_m(context.centroid, row.geometry.coordinates)):
                name = item.properties.name.strip()
                key = normalized(name)
                place_id = item.properties.place_id
                match = attraction_place(item, context, expanded=expanded)
                if not match or not named_attraction(name) or place_id in known_ids:
                    continue
                known_ids.add(place_id)
                if key in known_names:
                    existing = known_names[key]
                    prior = result.locations[existing]
                    if prior.point and distance_m(prior.point, match.point) > 500:
                        result.locations[existing] = LocationResult(
                            status="ambiguous", reason="separated_named_places")
                    continue
                if any(location.point and distance_m(location.point, match.point) < 60
                       for location in result.locations.values()):
                    continue
                doc = self._document(HttpUrl("https://www.geoapify.com/places-api/"), Operation.GEOAPIFY,
                                     context.city, name)
                pair = ground_claim(ClaimProposal(source_id=doc.source.id, entity=name, quote=name,
                                                  claim=ClaimType.ATTRACTION),
                                    doc, kind=ResearchKind.ATTRACTIONS, destination=context.city)
                if pair:
                    entity, evidence = pair
                    known_names[key] = entity.id
                    mapped.sources.append(doc.source)
                    mapped.entities.append(entity)
                    mapped.evidence.append(evidence)
                    result.locations[entity.id] = match
                    accepted += 1
            result.places_discovery.append({"expanded": expanded, "returned": len(places.features), "accepted": accepted})
        if mapped.evidence:
            pools[ResearchKind.ATTRACTIONS] = combine(pools.get(ResearchKind.ATTRACTIONS, EvidencePool()), mapped)
        result.evidence = combine(*pools.values())
        covered = {item.entity_id for item in result.evidence.evidence if item.claim == ClaimType.ATTRACTION}
        for item in result.evidence.entities:
            match_id = known_names.get(normalized(item.name))
            if item.id in covered and match_id and item.id not in result.locations:
                result.locations[item.id] = result.locations[match_id]
        candidates = [item for item in result.evidence.entities
                      if item.id in covered and item.id not in result.locations]
        candidates.sort(key=lambda item: not any(
            mentions(interest, item.name) for interest in requirements.preferences.interests
        ))
        verified = len({item.point for key, item in result.locations.items() if key in covered and item.point})
        with ThreadPoolExecutor(max_workers=3) as workers:
            jobs = {entity.id: workers.submit(locate, self.providers, EntityQuery(
                name=entity.name,
            ), context) for entity in candidates[:min(6, max(0, target - verified + (3 if verified < target else 0)))]}
            for key, job in jobs.items():
                result.locations[key] = job.result()
        points = {item.point for key, item in result.locations.items() if item.point and key in covered}
        result.itinerary_ready = len(points) >= target
        if not result.itinerary_ready:
            result.gaps.append(Gap(kind=ResearchKind.GEO, reason="insufficient_verified_attractions"))
        if any(item.point is None for item in result.locations.values()):
            result.gaps.append(Gap(kind=ResearchKind.GEO, reason="some_candidate_locations_unverified"))

        for task in tasks:
            kind = task.kind
            if kind in result.road_routes:
                continue
            if kind == ResearchKind.WEATHER and isinstance(requirements.travel_dates, ExactTravelDates):
                try:
                    start = requirements.travel_dates.start_date
                    end = start + timedelta(days=requirements.duration_days - 1)
                    forecast = self.providers.forecast(context.centroid, start, end, today=today)
                    expected_dates = [start + timedelta(days=i) for i in range(requirements.duration_days)]
                    if (forecast.timezone not in {"Asia/Kolkata", "Asia/Calcutta"} or forecast.utc_offset_seconds != 19800
                            or forecast.daily.time != expected_dates
                            or any(len(series) != len(expected_dates) for series in (
                                forecast.daily.temperature_2m_min, forecast.daily.temperature_2m_max,
                                forecast.daily.precipitation_probability_max,
                            ))
                            or any(low > high for low, high in zip(forecast.daily.temperature_2m_min,
                                                                  forecast.daily.temperature_2m_max))
                            or any(forecast.daily_units.get(field) != unit for field, unit in (
                                ("temperature_2m_min", "\u00b0C"), ("temperature_2m_max", "\u00b0C"),
                                ("precipitation_probability_max", "%"),
                            ))):
                        raise ValueError("invalid forecast contract")
                    result.forecast = forecast
                    result.forecast_attribution = "Open-Meteo (https://open-meteo.com/), CC BY 4.0"
                    result.coverage[kind] = True
                    result.completed_tasks.append(kind)
                except (ProviderError, ValueError):
                    result.gaps.append(Gap(kind=kind, reason="forecast_unavailable", mandatory=False))
            missing = missing_claims(kind, pools.get(kind, EvidencePool()))
            if kind in ALLOWED_CLAIMS and kind != ResearchKind.DESTINATION:
                result.coverage[kind] = not missing
                if missing:
                    result.gaps.append(Gap(kind=kind, reason="missing:" + ",".join(sorted(missing)),
                                           mandatory=task.mandatory))
        result.completed_tasks = list(dict.fromkeys(result.completed_tasks))


def run_research(trip: TripConfirmedResponse, quotas: QuotaStore, cache: ResearchStore,
                 *, settings: ProviderSettings, weather_relevant: bool = False) -> ResearchResult:
    """Internal entry point for a confirmed snapshot. Never register this as a public route."""
    try:
        with quotas.run() as meter, httpx.Client(follow_redirects=False) as client:
            result = ResearchExecutor(Providers(client, settings, meter), cache).execute(
                trip.requirements, weather_relevant=weather_relevant,
            )
            result.run_id = str(meter.run_id)
            return result
    except RunQuotaError:
        return ResearchResult(gaps=[Gap(kind=ResearchKind.GEO, reason="run_quota_exhausted")])
    except SQLAlchemyError:
        return ResearchResult(gaps=[Gap(kind=ResearchKind.GEO, reason="research_persistence_unavailable")])


def more_accommodation(requirements: ConfirmedTripRequirements, context: DestinationContext,
                       previous: list[AccommodationCandidate], remaining: list[AccommodationCandidate],
                       quotas: QuotaStore, cache: ResearchStore, *, settings: ProviderSettings) -> AccommodationPage:
    """Continue a confirmed research session using its in-memory discovery results."""
    city, state, county = (requirements.destination.split(",") + ["", ""])[:3]
    if normalized(context.city) != normalized(city) or (
        state and normalized(context.region) != normalized(state)
    ) or (county and normalized(context.county or "").removesuffix("district") != normalized(county).removesuffix("district")):
        return AccommodationPage(gaps=["destination_mismatch"])
    if remaining:
        page = ResearchExecutor(None, cache).accommodation_page(context, requirements, previous=previous,
                                                                remaining=remaining)
        if page.candidates:
            return page
    try:
        with quotas.run(accommodation_follow_up=True) as meter, httpx.Client(follow_redirects=False) as client:
            return ResearchExecutor(Providers(client, settings, meter), cache).accommodation_page(
                context, requirements, previous=previous, wider=True,
            )
    except (RunQuotaError, SQLAlchemyError):
        return AccommodationPage(gaps=["accommodation_follow_up_unavailable"])
