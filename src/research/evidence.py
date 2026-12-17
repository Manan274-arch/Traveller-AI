"""Claim-level grounding for public research. Model output is only a proposal."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from urllib.parse import unquote, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl

from src.research.geography import normalized
from src.tools.providers import Operation


class ResearchKind(StrEnum):
    DESTINATION = "destination"
    ATTRACTIONS = "attractions"
    ACCOMMODATION = "accommodation"
    OUTBOUND = "outbound"
    RETURN = "return"
    LOCAL = "local"
    FOOD = "food"
    FUEL = "fuel"
    TOLLS = "tolls"
    WEATHER = "weather"
    GEO = "geo"


class ClaimType(StrEnum):
    CONTEXT = "context"
    ATTRACTION = "attraction"
    RESTRICTION = "restriction"
    HOURS = "hours"
    LODGING = "lodging"
    PRIVATE_ROOM = "private_room"
    BOOKING = "booking"
    ACCOMMODATION_PRICE = "accommodation_price"
    INTERCITY_PRICE = "intercity_price"
    LOCAL_PRICE = "local_price"
    FOOD_PRICE = "food_price"
    FUEL_PRICE = "fuel_price"
    TOLL_PRICE = "toll_price"
    SERVICE = "service"


ALLOWED_CLAIMS = {
    ResearchKind.DESTINATION: {ClaimType.CONTEXT},
    ResearchKind.ATTRACTIONS: {ClaimType.ATTRACTION, ClaimType.HOURS, ClaimType.RESTRICTION},
    ResearchKind.ACCOMMODATION: {
        ClaimType.LODGING, ClaimType.PRIVATE_ROOM, ClaimType.BOOKING, ClaimType.ACCOMMODATION_PRICE,
    },
    ResearchKind.OUTBOUND: {ClaimType.SERVICE, ClaimType.BOOKING, ClaimType.INTERCITY_PRICE},
    ResearchKind.RETURN: {ClaimType.SERVICE, ClaimType.BOOKING, ClaimType.INTERCITY_PRICE},
    ResearchKind.LOCAL: {ClaimType.LOCAL_PRICE},
    ResearchKind.FOOD: {ClaimType.FOOD_PRICE},
    ResearchKind.FUEL: {ClaimType.FUEL_PRICE},
    ResearchKind.TOLLS: {ClaimType.TOLL_PRICE},
}
PRICE_UNITS = {
    ClaimType.ACCOMMODATION_PRICE: "per_room_night",
    ClaimType.INTERCITY_PRICE: "per_traveller_direction",
    ClaimType.LOCAL_PRICE: "per_traveller_day",
    ClaimType.FOOD_PRICE: "per_traveller_day",
    ClaimType.FUEL_PRICE: "per_litre",
    ClaimType.TOLL_PRICE: "per_vehicle_direction",
}
PRICE = re.compile(r"(?:\u20b9|\bINR|\bRs\.?)\s*([\d,]+(?:\.\d+)?)(?:\s*(?:to|[-\u2013\u2014]|and(?=\s+(?:\u20b9|INR|Rs\.?)))\s*(?:\u20b9|INR|Rs\.?)?\s*([\d,]+(?:\.\d+)?))?", re.I)
EXCLUDED_COST = re.compile(r"attraction|entry fee|admission|paid activit|shopping|miscellaneous|souvenir|restaurant menu", re.I)
PRICE_BASIS = {
    ClaimType.FUEL_PRICE: (r"petrol|diesel", r"per lit(?:re|er)|/l\b"),
    ClaimType.TOLL_PRICE: (r"tolls?", r"per (?:car|vehicle)", r"one.way|single journey"),
    ClaimType.ACCOMMODATION_PRICE: (r"budget|mid.range|category", r"per (?:room per )?night|nightly|a night", r"room"),
    ClaimType.INTERCITY_PRICE: (r"fare|ticket",),
    ClaimType.LOCAL_PRICE: (r"transport|metro|local bus|rickshaw", r"per person per day|per day per person"),
    ClaimType.FOOD_PRICE: (r"food|meals?", r"per person per day|per day per person"),
}
LODGING_CATEGORY = re.compile(
    r"\b(?P<category>budget|mid[- ]range|premium)\s+(?:hotels|accommodation|rooms|hostels|guesthouses|apartments)"
    r"(?:\s*:\s*(?=\u20b9|INR|Rs)|\s+(?:typically\s+|generally\s+|usually\s+)?"
    r"(?:cost|range|average|start|rates?\s+(?:are|range))\b|\s+"
    r"(?=(?:\u20b9|INR|Rs)\s*\d))", re.I,
)
NIGHTLY_CATEGORY = re.compile(
    r"\b(?:indicative|typical|average)\s+rates?\s+for\s+(?:a\s+)?(?:private|double|twin)\s+room"
    r"[^.!?]{0,150}\b(?:a night|per night|nightly)\s+for\s+(?:a\s+)?"
    r"(?P<category>budget|mid[- ]range|premium)\s+(?:hotel or guesthouse|hotels|guesthouses|accommodation)\s*[.!]?\s*$",
    re.I,
)
DAILY_UNIT = re.compile(r"\s*(?:per person per day|per day per person)\b", re.I)


def key_for(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class SourceType(StrEnum):
    OFFICIAL = "official"
    OPERATOR = "operator"
    LISTING = "listing"
    GUIDE = "guide"
    OTHER = "other"


class EvidenceStatus(StrEnum):
    SOURCE_SUPPORTED = "source_supported"
    ESTIMATED = "estimated"
    CALCULATED = "calculated"
    USER_CONFIRMED = "user_confirmed"
    UNKNOWN = "unknown"


class BookingLinkType(StrEnum):
    PROPERTY_LISTING = "property_listing"
    ROUTE_SEARCH = "route_search"
    PROVIDER_PORTAL = "provider_portal"


def source_type(url: HttpUrl) -> SourceType:
    host = url.host or ""
    if host.endswith((".gov.in", ".nic.in")):
        return SourceType.OFFICIAL
    if any(host == domain or host.endswith("." + domain)
           for domain in ("irctc.co.in", "indianrail.gov.in", "goindigo.in", "airindia.com")):
        return SourceType.OPERATOR
    if any(host == domain or host.endswith("." + domain)
           for domain in ("booking.com", "agoda.com", "makemytrip.com", "ixigo.com", "redbus.in", "railyatri.in")):
        return SourceType.LISTING
    if host == "wikivoyage.org" or host.endswith(".wikivoyage.org"):
        return SourceType.GUIDE
    return SourceType.OTHER


class Source(BaseModel):
    id: str
    url: HttpUrl
    provider: Operation
    source_type: SourceType
    retrieved_at: AwareDatetime
    attribution: str


class Entity(BaseModel):
    id: str
    name: str
    destination: str
    kind: ResearchKind


class Applicability(BaseModel):
    destination: str
    origin: str | None = None
    mode: str | None = None
    condition: str
    price_scope: str | None = None
    spending_style: str | None = None
    service_class: str | None = None
    occupancy: int | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    taxes_included: bool | None = None
    booking_fees_included: bool | None = None
    breakfast_included: bool | None = None
    local_mode: str | None = None
    meal: str | None = None
    dietary: list[str] = Field(default_factory=list)
    fuel_type: str | None = None
    toll_scope: str | None = None
    direction: str | None = None


class PackageConditions(BaseModel):
    hours: int | None = None
    kilometres: int | None = None
    capacity: int | None = None
    taxes_included: bool | None = None
    additional_charges: str | None = None


class TransitDetails(BaseModel):
    duration_minutes: int | None = None
    terminals: list[str] = Field(default_factory=list)


class VisitDetails(BaseModel):
    description: str | None = None
    duration_minutes: int | None = None


class Evidence(BaseModel):
    id: str
    source_id: str
    entity_id: str
    claim: ClaimType
    status: EvidenceStatus
    span: str
    applicability: Applicability
    low: Decimal | None = None
    high: Decimal | None = None
    currency: str | None = None
    unit: str | None = None
    expires_at: AwareDatetime
    booking_link_type: BookingLinkType | None = None
    package: PackageConditions | None = None
    calculation_ready: bool = False
    transit: TransitDetails | None = None
    visit: VisitDetails | None = None


class EvidencePool(BaseModel):
    sources: list[Source] = Field(default_factory=list)
    entities: list[Entity] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


class PublicDocument(BaseModel):
    source: Source
    title: str
    text: str


class ClaimProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    entity: str
    claim: ClaimType
    quote: str


class PassageChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passage_id: str
    claim: ClaimType
    entity: str | None
    span: str | None


class PriceObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    row: str
    low: float
    high: float
    unit: str


class PriceObservations(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observations: list[PriceObservation]


class PassageChoices(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[PassageChoice]


@dataclass(frozen=True)
class Passage:
    id: str
    document: PublicDocument
    start: int
    end: int
    heading: str
    context_complete: bool = True

    @property
    def text(self) -> str:
        return self.document.text[self.start:self.end]


def source_passages(document: PublicDocument) -> list[Passage]:
    snapshot = key_for(str(document.source.url), document.title, document.text)
    passages = []
    heading = ""
    daily_table = ""
    for line in re.finditer(r"[^\r\n]+", document.text):
        header = re.fullmatch(r"\s*#{1,6}\s+(.+?)\s*", line[0])
        if header:
            heading = header[1][:160]
            daily_table = ""
            continue
        if line[0].strip().startswith(("|---", "| ---")):
            continue
        if line[0].lstrip().startswith("|"):
            cells = [part.strip() for part in line[0].strip().strip("|").split("|")]
            if re.search(r"\b(?:one|1)[ -]day\b", heading, re.I) and len(cells) >= 2:
                if re.fullmatch(r"(?:cost|budget|amount) per person", cells[1], re.I):
                    daily_table = line[0]
                elif daily_table and cells[0].casefold() in {"transport", "local transport", "transportation"}:
                    passages.append(Passage(key_for(snapshot, line.start(), line.end())[:16],
                                            document, line.start(), line.end(), f"{heading} {daily_table}"))
                    continue
        else:
            daily_table = ""
        start = line.start()
        route_sentence = ""
        for boundary in [*re.finditer(r'(?<=[.!?])\s+(?=[A-Z])|\s*\[\.\.\.\]\s*', line[0]), None]:
            end = line.start() + boundary.start() if boundary else line.end()
            text = document.text[start:end]
            context = heading
            if route_sentence and re.match(r"\s*(?:tickets? (?:cost|range)|fares? (?:cost|range))\b", text, re.I):
                context = compact(f"{heading} {route_sentence}")
            if len(compact(text)) >= 3:
                if len(text) <= 1000:
                    passages.append(Passage(key_for(snapshot, start, end)[:16], document, start, end, context))
                else:
                    for left in range(0, len(text), 320):
                        right = min(len(text), left + 400)
                        passages.append(Passage(key_for(snapshot, start + left, start + right)[:16],
                                                document, start + left, start + right, context, context_complete=False))
                        if right == len(text):
                            break
            for amount in PRICE.finditer(text) if len(text) <= 400 else ():
                unit = DAILY_UNIT.match(text, amount.end())
                if unit:
                    attachment = re.match(r"\s+(?:including|includes?|with)\b[^.;|]{0,100}", text[unit.end():], re.I)
                    if attachment and re.search(r"entry|admission|transport|hotel|lodging|food", attachment[0], re.I):
                        continue
                    tail = re.match(r"\s+across all three meals\b", text[unit.end():], re.I)
                    stop = start + unit.end() + (tail.end() if tail else 0)
                    begin = start + amount.start()
                    # The label before the range may contain other prices. Only retain
                    # a clearly delimited food/transport label as context.
                    label = re.search(r"(?:^| - |\|)\s*([^:\d]{3,90}):\s*$", text[:amount.start()])
                    label_text = label[1].strip() if label else ""
                    passage_context = compact(f"{heading} {label_text}")
                    passages.append(Passage(key_for(snapshot, begin, stop)[:16], document,
                                            begin, stop, passage_context))
            route_sentence = text if (
                boundary and "[" not in boundary[0] and len(text) <= 180
                and re.search(r"\b(?:train|railway|bus|flight)\w*\b.*\bto\b", text, re.I)
                and not PRICE.search(text)
            ) else ""
            if boundary:
                start = line.start() + boundary.end()
    return passages


def compact(text: str) -> str:
    return " ".join(text.split())


def mentions(name: str, text: str) -> bool:
    words = re.findall(r"[^\W_]+", name, re.UNICODE)
    return bool(words and re.search(r"(?<!\w)" + r"\W+".join(map(re.escape, words)) + r"(?!\w)", text, re.I))


def booking_type(source: Source, entity: str, origin: str | None, destination: str) -> BookingLinkType | None:
    parts = urlsplit(str(source.url))
    path = unquote(parts.path)
    if parts.username or parts.password or source.source_type not in {SourceType.LISTING, SourceType.OPERATOR}:
        return None
    if origin:
        route_path = path.replace("-", " ").replace("_", " ")
        route = re.escape(origin) + r"\s+to\s+(?:new\s+)?" + re.escape(destination)
        if re.search(route, route_path, re.I):
            return BookingLinkType.ROUTE_SEARCH
    elif mentions(entity, path) and re.search(r"/(?:hotel|homestay|property)/", path, re.I):
        return BookingLinkType.PROPERTY_LISTING
    if path.rstrip("/") in {"", "/nget/train-search", "/en", "/in"}:
        return BookingLinkType.PROVIDER_PORTAL
    return None


def ground_claim(proposal: ClaimProposal, document: PublicDocument, *, kind: ResearchKind,
                 destination: str, origin: str | None = None, mode: str | None = None) -> tuple[Entity, Evidence] | None:
    result = assess_claim(proposal, document, kind=kind, destination=destination, origin=origin, mode=mode)
    return None if isinstance(result, Rejection) else result


class Rejection(StrEnum):
    GENERAL_SUBJECT_NOT_SUPPORTED = "general_subject_not_supported"
    PRICE_SUBJECT_NOT_SUPPORTED = "price_subject_not_supported"
    AMBIGUOUS_PRICE_ASSOCIATION = "ambiguous_price_association"
    CONTEXT_ANCHOR_NOT_FOUND = "context_anchor_not_found"
    UNKNOWN_REFERENCE = "unknown_reference"
    VALUE_NOT_SUPPORTED = "value_not_supported"
    UNIT_NOT_SUPPORTED = "unit_not_supported"
    DATE_APPLICABILITY_UNCERTAIN = "date_applicability_uncertain"
    MISSING_CALCULATION_QUANTITY = "missing_calculation_quantity"
    OPTIONAL_CONDITION_UNKNOWN = "optional_condition_unknown"
    CONTRADICTORY_EVIDENCE = "contradictory_evidence"
    INTERNAL_VALIDATION_FAILED = "internal_validation_failed"
    SERVICE_CLASS_MISMATCH = "service_class_mismatch"
    PROPOSAL_LIMIT = "proposal_limit"
    SOURCE_MISMATCH = "source_mismatch"
    CLAIM_OUT_OF_SCOPE = "claim_out_of_scope"
    QUOTE_LENGTH = "quote_length"
    QUOTE_NOT_FOUND = "quote_not_found"
    ENTITY_NOT_SUPPORTED = "entity_not_supported"
    DESTINATION_NOT_SUPPORTED = "destination_not_supported"
    ROUTE_NOT_SUPPORTED = "route_not_supported"
    MODE_NOT_SUPPORTED = "mode_not_supported"
    PRICE_RANGE_REQUIRED = "price_range_required"
    PRICE_SCOPE_AMBIGUOUS = "price_scope_ambiguous"
    PRICE_BASIS_MISSING = "price_basis_missing"
    INVALID_PRICE_RANGE = "invalid_price_range"
    IMPLAUSIBLE_PRICE = "implausible_price"
    APPLICABILITY_UNVERIFIED = "applicability_unverified"
    INCIDENTAL_PRICE = "incidental_price"
    AUTHORITY_REQUIRED = "authority_required"
    ROOM_NOT_SUPPORTED = "room_not_supported"
    BOOKING_LINK_NOT_SUPPORTED = "booking_link_not_supported"
    PROVIDER_CLAIM_NOT_SUPPORTED = "provider_claim_not_supported"


# Explicit labels only. Broader interpretations remain ineligible for calculation.
SERVICE_CLASSES = r"ac chair car|executive chair car|ac semi-sleeper|non-ac sleeper|ac sleeper|sleeper|economy|business class|first class|3ac|2ac"
FOOD_STYLES = r"budget|mid[- ]range|premium"
DATE_LABEL = (r"(?:\d{4}-\d{2}-\d{2}|\d{1,2} "
              r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
              r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?) \d{4})")
TARIFF_PERIOD = re.compile(rf"({DATE_LABEL})\s+to\s+({DATE_LABEL})", re.I)


def source_date(label: str) -> date:
    if "-" in label:
        return date.fromisoformat(label)
    day, month, year = label.split()
    return datetime.strptime(f"{day} {month[:3].title()} {year}", "%d %b %Y").date()


def price_metadata(claim, quote):
    style = re.search(rf"\b({FOOD_STYLES})\s+(?:food|meals?|dining|eating|travell?ers?)\b", quote, re.I)
    service = re.search(rf"\b({SERVICE_CLASSES})\b", quote, re.I)
    dates = TARIFF_PERIOD.search(quote)
    period = {}
    if claim == ClaimType.FUEL_PRICE and not dates:
        snapshot = re.search(rf"(?:as of|effective) ({DATE_LABEL})", quote, re.I)
        if snapshot:
            try:
                effective = source_date(snapshot[1])
                period = {"valid_from": effective, "valid_to": effective + timedelta(days=45)}
            except ValueError:
                pass
    if dates:
        try:
            start, end = map(source_date, dates.groups())
            if start <= end:
                period = {"valid_from": start, "valid_to": end}
        except ValueError:
            pass
    result = dict(period)
    if claim == ClaimType.FOOD_PRICE and style:
        result["spending_style"] = style[1].lower().replace(" ", "-")
    if claim == ClaimType.FOOD_PRICE:
        meals = set(re.findall(r"\b(?:breakfast|lunch|dinner|snack|beverage)\b", quote, re.I))
        dietary = set(re.findall(r"\b(?:vegetarian|vegan|jain|halal)\b", quote, re.I))
        if dietary:
            result["dietary"] = sorted({value.lower() for value in dietary})
        if len(meals) == 1:
            result["meal"] = next(iter(meals)).lower()
    if claim == ClaimType.FUEL_PRICE:
        fuels = set(re.findall(r"\b(?:petrol|diesel)\b", quote, re.I))
        if len(fuels) == 1:
            result["fuel_type"] = next(iter(fuels)).lower()
    if claim == ClaimType.TOLL_PRICE and re.search(r"route total|total tolls?|all tolls?", quote, re.I):
        result["toll_scope"] = "round_trip_route" if re.search(r"round.trip", quote, re.I) else "one_way_route"
    if claim == ClaimType.INTERCITY_PRICE:
        group = re.search(r"per group of (\d{1,2})", quote, re.I)
        if group:
            result["occupancy"] = int(group[1])
    if claim == ClaimType.INTERCITY_PRICE and service:
        result["service_class"] = service[0].lower()
    if claim == ClaimType.ACCOMMODATION_PRICE:
        if re.search(r"double occupancy|two guests", quote, re.I):
            result["occupancy"] = 2
    if claim == ClaimType.LOCAL_PRICE:
        local = re.search(r"\b(metro|bus|rickshaw|taxi|cab|scooter)\b", quote, re.I)
        if local:
            result["local_mode"] = local[0].lower()
    for key, included, excluded in (
        ("taxes_included", r"(?:including|includes) (?:all )?(?:gst|tax(?:es)?)", r"(?:gst|tax(?:es)?) (?:extra|excluded)"),
        ("booking_fees_included", r"(?:including|includes) booking fees?", r"booking fees? (?:extra|excluded)"),
        ("breakfast_included", r"(?:including|includes) breakfast", r"breakfast (?:extra|excluded)"),
    ):
        if re.search(excluded, quote, re.I):
            result[key] = False
        elif re.search(included, quote, re.I):
            result[key] = True
    return result


def assess_claim(proposal: ClaimProposal, document: PublicDocument, *, kind: ResearchKind,
                 destination: str, origin: str | None = None,
                 mode: str | None = None, heading: str = "") -> tuple[Entity, Evidence] | Rejection:
    quote, name = compact(proposal.quote), compact(proposal.entity)
    claim, source = proposal.claim, document.source
    if proposal.source_id != source.id:
        return Rejection.SOURCE_MISMATCH
    if claim not in ALLOWED_CLAIMS.get(kind, set()):
        return Rejection.CLAIM_OUT_OF_SCOPE
    if not (3 if source.provider in {Operation.WIKI, Operation.GEOAPIFY} else 12) <= len(quote) <= 400:
        return Rejection.QUOTE_LENGTH
    if quote not in compact(document.text):
        return Rejection.QUOTE_NOT_FOUND
    context = f"{document.title} {heading} {quote}"
    if not mentions(destination, context):
        return Rejection.DESTINATION_NOT_SUPPORTED
    # A scoped title cannot override a different city explicitly attached to
    # the supported fact.
    other_city = re.search(
        r"(?i:\b(?:food|meals|transport|room|hotel|petrol|diesel)\s+(?:in|for)\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)",
        f"{heading} {quote}",
    )
    if other_city and not mentions(destination, other_city[1]):
        return Rejection.DESTINATION_NOT_SUPPORTED
    price_scope = "category"
    category = (LODGING_CATEGORY.search(quote) or NIGHTLY_CATEGORY.search(quote)
                or LODGING_CATEGORY.search(f"{heading}: {quote}")
                if claim == ClaimType.ACCOMMODATION_PRICE else None)
    if claim == ClaimType.ACCOMMODATION_PRICE:
        named_property = bool(name and mentions(name, document.title) and mentions(name, quote)
                              and normalized(name) != normalized(destination)
                              and source.source_type in {SourceType.OFFICIAL, SourceType.OPERATOR, SourceType.LISTING})
        package_rate = re.search(r"\b(?:accommodation|hotel) package\b", quote, re.I)
        if re.search(r"\bpackage\b", quote, re.I):
            if not package_rate or not re.search(r"\bper package\b", quote, re.I):
                return Rejection.PRICE_SCOPE_AMBIGUOUS
            price_scope, name = "package", (name if named_property else f"{destination} accommodation package")
        elif named_property:
            price_scope = "property"
        elif not category or re.search(r"\b(?:hotel|room)\s+(?:at|in the)\b", quote, re.I):
            return Rejection.PRICE_SCOPE_AMBIGUOUS
        else:
            name = f"{category['category'].lower().replace(' ', '-')} accommodation"
    elif claim in {ClaimType.FOOD_PRICE, ClaimType.LOCAL_PRICE, ClaimType.FUEL_PRICE} or origin:
        name = f"{origin} to {destination}" if origin else destination
    else:
        property_page = (kind == ResearchKind.ACCOMMODATION and mentions(name, document.title)
                         and booking_type(source, name, None, destination) == BookingLinkType.PROPERTY_LISTING)
        if (not 3 <= len(name) <= 100 or not (mentions(name, quote) or property_page)
                or normalized(name) in {"hotel", "hotels", "museum", "temple", "unknown", "attraction", "restaurant"}):
            return Rejection.ENTITY_NOT_SUPPORTED
        if kind == ResearchKind.ACCOMMODATION and (
            normalized(name) == normalized(destination) or not (
                property_page or (
                    len(name.split()) >= 2
                    and re.search(r"\b(?:hotel|inn|guest\s?house|homestay|resort|hostel|rooms?)\b", quote, re.I)
                )
            )
        ):
            return Rejection.ENTITY_NOT_SUPPORTED
    if origin:
        direction = r"(?<!\w)(?:new\s+)?" + re.escape(origin) + r"\W+to\W+(?:new\s+)?" + re.escape(destination) + r"(?!\w)"
        reverse = r"(?<!\w)(?:new\s+)?" + re.escape(destination) + r"\W+to\W+(?:new\s+)?" + re.escape(origin) + r"(?!\w)"
        route_context = f"{heading} {quote}"
        if claim in {ClaimType.INTERCITY_PRICE, ClaimType.TOLL_PRICE} and not re.search(direction, route_context, re.I):
            explicit_route = re.search(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+to\s+[A-Z][a-z]+", route_context)
            if explicit_route:
                return Rejection.ROUTE_NOT_SUPPORTED
            route_context = f"{document.title} {route_context}"
        if not re.search(direction, route_context, re.I) or re.search(reverse, route_context, re.I):
            return Rejection.ROUTE_NOT_SUPPORTED
        mode_aliases = {"hired_taxi": r"taxi|cab", "own_car": r"car|vehicle", "train": r"train|rail|railway"}
        if mode and not re.search(rf"\b(?:{mode_aliases.get(mode, re.escape(mode))})\b", route_context, re.I):
            return Rejection.MODE_NOT_SUPPORTED
    low = high = None
    link = None
    package = None
    unit = PRICE_UNITS.get(claim)
    if unit:
        basis = PRICE_BASIS[claim]
        if claim == ClaimType.ACCOMMODATION_PRICE:
            basis = (r"per (?:room per )?night|nightly|a night|/night",)
            if re.search(r"per (?:bed|bunk) per night|per (?:bed|bunk)/night", quote, re.I):
                unit = "per_bed_night"
                basis = (r"budget|mid.range|premium",)
            elif re.search(r"per (?:property|apartment) per night|per (?:property|apartment)/night", quote, re.I):
                unit = "per_property_night"
                basis = (r"budget|mid.range|premium",)
            elif not re.search(r"\b(?:room|rooms)\b", quote, re.I):
                unit = "per_night"
        if claim == ClaimType.ACCOMMODATION_PRICE and price_scope == "package":
            unit, basis = "per_accommodation_package", (r"per package",)
        if claim in {ClaimType.FOOD_PRICE, ClaimType.LOCAL_PRICE}:
            daily = bool(DAILY_UNIT.search(quote) or (
                claim == ClaimType.LOCAL_PRICE and quote.lstrip().startswith("|")
                and re.search(r"(?:one|1)[ -]day", heading, re.I)
                and re.search(r"\|\s*(?:cost|budget|amount) per person\s*\|", heading, re.I)
            ))
            if claim == ClaimType.FOOD_PRICE and not daily:
                unit = ("per_meal_package" if re.search(r"per meal package", quote, re.I)
                        else "per_meal" if re.search(r"per meal|a meal", quote, re.I)
                        else "per_group_day" if re.search(r"per group per day|per day per group", quote, re.I)
                        else None)
                basis = (r"food|meals?|dhaba|thali",)
            elif claim == ClaimType.LOCAL_PRICE and not daily:
                package_terms = re.search(r"\b(\d{1,2})\s*(?:hours?|hrs?|h)\s*(?:[/&,+]|and|[-–])\s*(\d{1,3})\s*km\b",
                                          quote, re.I)
                if package_terms and re.search(r"\btaxi|cab|sedan|suv\b", context, re.I):
                    unit = "per_vehicle_package"
                    capacity = re.search(r"\b(\d{1,2})\s*(?:seats?|passengers?)\b", quote, re.I)
                    package = PackageConditions(
                        hours=int(package_terms[1]), kilometres=int(package_terms[2]),
                        capacity=int(capacity[1]) if capacity else None,
                        taxes_included=True if re.search(r"including (?:all )?taxes", quote, re.I) else
                        False if re.search(r"tax(?:es)? (?:extra|excluded)", quote, re.I) else None,
                        additional_charges="Tolls or parking extra" if re.search(
                            r"(?:tolls?|parking)[^.!?]{0,25}(?:extra|excluded)", quote, re.I) else None,
                    )
                elif re.search(r"per (?:kilometre|kilometer|km)|/km", quote, re.I):
                    unit = "per_kilometre"
                elif re.search(r"per (?:vehicle|car|cab) per day|per day per (?:vehicle|car|cab)", quote, re.I):
                    unit = "per_vehicle_day"
                elif re.search(r"per group per day|per day per group", quote, re.I):
                    unit = "per_group_day"
                elif re.search(r"per (?:vehicle|car|cab)(?: per)? (?:ride|journey|trip)", quote, re.I):
                    unit = "per_vehicle_ride"
                elif re.search(r"per (?:person|passenger)(?: per)? (?:ride|journey)|per (?:ride|journey|trip)"
                               r"|single (?:ride|journey)", quote, re.I) or (
                    re.search(r"ticket fare", quote, re.I) and not re.search(r"pass|return|round.trip", quote, re.I)
                ):
                    unit = "per_ride"
                elif re.search(r"per (?:vehicle|car|cab)\b", quote, re.I):
                    unit = "per_vehicle_ride"
                elif re.search(r"per (?:person|passenger)\b", quote, re.I):
                    unit = "per_person_fare"
                else:
                    unit = None
                basis = (r"transport|metro|bus|rickshaw|taxi|cab|sedan|fare",)
            if unit is None:
                return Rejection.PRICE_BASIS_MISSING
        if claim == ClaimType.TOLL_PRICE and re.search(r"round.trip", quote, re.I):
            unit = "per_vehicle_round_trip"
            basis = (r"tolls?", r"per (?:car|vehicle)", r"round.trip")
        if claim == ClaimType.INTERCITY_PRICE and mode == "hired_taxi":
            unit = "per_vehicle_direction"
            basis = (r"fare|price", r"per (?:vehicle|cab|taxi)", r"one.way|each way")
        elif claim == ClaimType.INTERCITY_PRICE:
            other_modes = {"flight", "bus", "taxi", "train"} - {mode}
            if (re.search(r"\b(?:round.trip|return fare|(?:per|for(?: a)?) (?:family|vehicle|couple)|onwards?)\b",
                          quote, re.I)
                    or any(mentions(other, quote) for other in other_modes)):
                return Rejection.PRICE_SCOPE_AMBIGUOUS
            if re.search(r"per group of \d{1,2}\b", quote, re.I):
                unit = "per_group_direction"
            elif re.search(r"\bgroup\b", quote, re.I):
                return Rejection.PRICE_SCOPE_AMBIGUOUS
            elif not re.search(r"\bper (?:person|adult|travell?er|passenger)\b", quote, re.I):
                if not re.search(r"\btickets? (?:costs?|rang\w+)|\btickets? (?:ranging )?between|\bper ticket\b", quote, re.I):
                    return Rejection.PRICE_BASIS_MISSING
                unit = "per_ticket_direction"
        amounts = list(PRICE.finditer(quote))
        if len(amounts) != 1 or (not amounts[0][2] and re.search(r"\bfrom\s*(?:\u20b9|INR|Rs)|\bstarting\b|\bonwards?\b", quote, re.I)):
            return Rejection.PRICE_RANGE_REQUIRED
        remainder = PRICE.sub("", quote)
        if claim == ClaimType.INTERCITY_PRICE:
            remainder = re.sub(r"\band the journey takes \d+\s*(?:hours?|hrs?|h|minutes?|mins?|m)\.?$", "",
                               remainder, flags=re.I)
        metadata = price_metadata(claim, f"{heading} {quote}")
        if claim == ClaimType.ACCOMMODATION_PRICE:
            metadata["price_scope"] = price_scope
        if metadata.get("valid_from"):
            remainder = re.sub(DATE_LABEL, "", remainder, flags=re.I)
        if unit == "per_group_direction":
            remainder = re.sub(r"per group of \d{1,2}\b", "", remainder, flags=re.I)
        if claim == ClaimType.LOCAL_PRICE and unit in {"per_vehicle_ride", "per_vehicle_day", "per_kilometre"}:
            capacity = re.search(r"\b(\d{1,2})\s*(?:seats?|passengers?)\b", quote, re.I)
            if capacity:
                package = PackageConditions(capacity=int(capacity[1]))
        if package:
            remainder = re.sub(r"\d+\s*(?:hours?|hrs?|h|km|seats?|passengers?)\b", "", remainder, flags=re.I)
        if (EXCLUDED_COST.search(quote) or re.search(r"\[\.\.\.\]|\|\||;|[.!?]\s+\S", quote)
                or re.search(r"\d", remainder)):
            return Rejection.PRICE_SCOPE_AMBIGUOUS
        if (claim == ClaimType.LOCAL_PRICE and re.search(r"\b(?:meals?|food|lodging|hotel)\b", quote, re.I)
                or claim == ClaimType.FOOD_PRICE and re.search(r"\b(?:transport|lodging|hotel)\b", quote, re.I)):
            return Rejection.PRICE_SCOPE_AMBIGUOUS
        table_basis = (claim == ClaimType.LOCAL_PRICE and quote.lstrip().startswith("|")
                       and re.search(r"\b(?:one|1)[ -]day\b", heading, re.I)
                       and re.search(r"\|\s*(?:cost|budget|amount) per person\s*\|", heading, re.I))
        basis_text = f"{heading} {quote}" if claim in {ClaimType.FOOD_PRICE, ClaimType.LOCAL_PRICE} else quote
        if table_basis:
            basis_text += " per person per day"
        if any(not re.search(pattern, basis_text, re.I) for pattern in basis):
            return Rejection.PRICE_BASIS_MISSING
        if unit == "per_traveller_day" and not table_basis and not DAILY_UNIT.match(
            quote[amounts[0].end():]
        ):
            return Rejection.PRICE_BASIS_MISSING
        first, last = amounts[0].groups()
        low, high = Decimal(first.replace(",", "")), Decimal((last or first).replace(",", ""))
        if re.search(r"[-\u2212]\s*(?:\u20b9|INR|Rs\.?)\s*\d", quote, re.I) or not 0 < low <= high:
            return Rejection.INVALID_PRICE_RANGE
        # Broad review thresholds, not price estimates or caps applied to ordinary fares.
        if (claim == ClaimType.FUEL_PRICE and (low < 20 or high > 500)) or high > low * 20:
            return Rejection.IMPLAUSIBLE_PRICE
        if claim == ClaimType.FUEL_PRICE and (
            not metadata.get("valid_from") or not metadata["valid_from"] <= source.retrieved_at.date() <= metadata["valid_to"]
            or source.retrieved_at.date() - metadata["valid_from"] > timedelta(days=45)
        ):
            return Rejection.APPLICABILITY_UNVERIFIED
        if not low.is_finite() or not high.is_finite():
            return Rejection.INVALID_PRICE_RANGE
    elif PRICE.search(quote) or re.search(r"\$\s*\d|\d\s*(?:rupees|INR)\b", quote, re.I):
        return Rejection.INCIDENTAL_PRICE
    if claim in {ClaimType.HOURS, ClaimType.RESTRICTION}:
        if (source.source_type not in {SourceType.OFFICIAL, SourceType.OPERATOR}
                or not mentions(name, document.title)):
            return Rejection.AUTHORITY_REQUIRED
        signal = (r"\b(?:opens?|closes?|opening hours|timings)\b|\b\d{1,2}:\d{2}\b" if claim == ClaimType.HOURS
                  else r"\b(?:closed|prohibited|not allowed|restricted|mandatory|only permitted)\b")
        if not re.search(signal, quote, re.I):
            return Rejection.CLAIM_OUT_OF_SCOPE
    if claim == ClaimType.PRIVATE_ROOM:
        name_pattern = r"\W+".join(map(re.escape, re.findall(r"[^\W_]+", name)))
        subject = re.search(rf"\b{name_pattern}\s+(?:in\s+{re.escape(destination)}\s+)?"
                            r"(?:offers?|has|provides?|features?|with)\b", quote, re.I)
        room_label = re.match(r"^(?:private|double|twin) rooms?\b", quote, re.I)
        if (not re.search(r"private room|double room|twin room", quote, re.I)
                or not (subject or (property_page and room_label))
                or re.search(r"\b(?:no|without|not|unavailable|dormitory.only)\b", quote, re.I)):
            return Rejection.ROOM_NOT_SUPPORTED
    if claim == ClaimType.SERVICE and not re.search(
        r"\b(?:depart\w*|arriv\w*|operates?|runs?|journey time|takes?|duration)\b", quote, re.I
    ):
        return Rejection.MODE_NOT_SUPPORTED
    transit = None
    if claim == ClaimType.SERVICE:
        duration = re.search(r"\b(?:takes?|duration(?:\s+of|:)?|journey time(?:\s+of|:)?)\s+"
                             r"(?:about\s+|approximately\s+)?(\d{1,2})\s*(hours?|hrs?|h|minutes?|mins?|m)\b"
                             r"(?:\s+(\d{1,2})\s*(?:minutes?|mins?|m)\b)?", quote, re.I)
        terminals = re.findall(r"\b(?:[A-Z][A-Za-z'-]+\s+){1,4}(?:Airport|Railway Station|Bus Stand|Bus Terminal)\b",
                               quote)
        transit = TransitDetails(
            duration_minutes=(int(duration[1]) * (60 if duration[2].lower().startswith("h") else 1)
                              + int(duration[3] or 0)) if duration else None,
            terminals=list(dict.fromkeys(terminals)),
        )
    if claim == ClaimType.BOOKING:
        link = booking_type(source, name, origin, destination)
        if link is None or link == BookingLinkType.PROVIDER_PORTAL:
            return Rejection.BOOKING_LINK_NOT_SUPPORTED
    if source.provider == Operation.WIKI and claim not in {ClaimType.ATTRACTION, ClaimType.CONTEXT}:
        return Rejection.PROVIDER_CLAIM_NOT_SUPPORTED
    visit = None
    if claim == ClaimType.ATTRACTION and source.provider == Operation.TAVILY:
        duration = re.search(r"\b(?:allow|spend|visit takes)\s+(?:about\s+)?(\d{1,2})\s*(hours?|minutes?)\b",
                             quote, re.I)
        visit = VisitDetails(
            description=quote if re.search(r"\b(?:built|features|houses|known for|located)\b", quote, re.I) else None,
            duration_minutes=(int(duration[1]) * (60 if duration[2].lower().startswith("h") else 1))
            if duration else None,
        )
    entity = Entity(id=key_for(kind, normalized(destination), normalized(name)), name=name,
                    destination=destination, kind=kind)
    condition = compact(f"{heading} {quote}") if heading else quote
    scope = Applicability(destination=destination, origin=origin, mode=mode, condition=condition,
                          **(metadata if unit else {}))
    expiry = source.retrieved_at + timedelta(
        days=2 if unit or claim == ClaimType.BOOKING else 7 if claim in {ClaimType.HOURS, ClaimType.RESTRICTION} else 30
    )
    return entity, Evidence(
        id=key_for(source.id, entity.id, claim, quote, origin, mode), source_id=source.id,
        entity_id=entity.id, claim=claim, status=EvidenceStatus.ESTIMATED if unit else EvidenceStatus.SOURCE_SUPPORTED,
        span=quote, applicability=scope, low=low, high=high, unit=unit, currency="INR" if unit else None,
        expires_at=expiry, booking_link_type=link,
        package=package, calculation_ready=(bool(unit) and price_scope == "category"
                           and claim not in {ClaimType.FUEL_PRICE, ClaimType.TOLL_PRICE}), transit=transit, visit=visit,
    )


def screen(pool: EvidencePool) -> EvidencePool:
    sources = {item.id: item for item in pool.sources}
    entities = {item.id: item for item in pool.entities}
    claims = {}
    conflicts = set(pool.conflicts)
    blocked = set()
    ranks = {SourceType.OFFICIAL: 0, SourceType.OPERATOR: 1, SourceType.LISTING: 2,
             SourceType.GUIDE: 3, SourceType.OTHER: 4}
    for item in sorted(pool.evidence, key=lambda item: (ranks[sources[item.source_id].source_type],
                                                        -sources[item.source_id].retrieved_at.timestamp(), item.id)):
        if item.low is not None:
            key = (item.entity_id, item.claim, sources[item.source_id].url, item.low, item.high,
                   item.unit, normalized(item.span), item.applicability.origin, item.applicability.mode)
        else:
            key = (item.entity_id, item.claim, item.applicability.origin, item.applicability.mode)
        existing = claims.get(key)
        if key in blocked:
            continue
        if existing is None:
            claims[key] = item
        elif (item.low, item.high) != (existing.low, existing.high) or (
            item.claim in {ClaimType.HOURS, ClaimType.RESTRICTION} and item.span != existing.span
        ):
            conflicts.add(f"{entities[item.entity_id].name}: conflicting {item.claim}")
            if ranks[sources[item.source_id].source_type] == ranks[sources[existing.source_id].source_type]:
                claims.pop(key)
                blocked.add(key)
    return EvidencePool(sources=list(sources.values()), entities=list(entities.values()),
                        evidence=list(claims.values()), conflicts=sorted(conflicts))
