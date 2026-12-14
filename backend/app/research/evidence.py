"""Claim-level grounding for public research. Model output is only a proposal."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from urllib.parse import unquote, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl

from backend.app.research.geography import normalized
from backend.app.tools.providers import Operation


class ResearchKind(StrEnum):
    DESTINATION = "destination"
    ATTRACTIONS = "attractions"
    ACCOMMODATION = "accommodation"
    OUTBOUND = "outbound"
    RETURN = "return"
    LOCAL = "local"
    FOOD = "food"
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
}
PRICE_UNITS = {
    ClaimType.ACCOMMODATION_PRICE: "per_room_night",
    ClaimType.INTERCITY_PRICE: "per_traveller_direction",
    ClaimType.LOCAL_PRICE: "per_traveller_day",
    ClaimType.FOOD_PRICE: "per_traveller_day",
}
PRICE = re.compile(r"(?:\u20b9|\bINR|\bRs\.?)\s*([\d,]+(?:\.\d+)?)(?:\s*(?:to|[-\u2013\u2014]|and(?=\s+(?:\u20b9|INR|Rs\.?)))\s*(?:\u20b9|INR|Rs\.?)?\s*([\d,]+(?:\.\d+)?))?", re.I)
EXCLUDED_COST = re.compile(r"attraction|entry fee|admission|paid activit|shopping|miscellaneous|souvenir|restaurant menu", re.I)
PRICE_BASIS = {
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
            if 3 <= len(compact(text)) <= 400:
                passages.append(Passage(key_for(snapshot, start, end)[:16], document, start, end, context))
            for amount in PRICE.finditer(text):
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
    UNKNOWN_REFERENCE = "unknown_reference"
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
    INCIDENTAL_PRICE = "incidental_price"
    AUTHORITY_REQUIRED = "authority_required"
    ROOM_NOT_SUPPORTED = "room_not_supported"
    BOOKING_LINK_NOT_SUPPORTED = "booking_link_not_supported"
    PROVIDER_CLAIM_NOT_SUPPORTED = "provider_claim_not_supported"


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
        r"(?i:\b(?:food|meals|transport|room|hotel)\s+(?:in|for)\s+)([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)",
        f"{heading} {quote}",
    )
    if other_city and not mentions(destination, other_city[1]):
        return Rejection.DESTINATION_NOT_SUPPORTED
    category = (LODGING_CATEGORY.search(quote) or NIGHTLY_CATEGORY.search(quote)
                or LODGING_CATEGORY.search(f"{heading}: {quote}")
                if claim == ClaimType.ACCOMMODATION_PRICE else None)
    if claim == ClaimType.ACCOMMODATION_PRICE:
        if not category or re.search(r"\b(?:hotel|room)\s+(?:at|in the)\b", quote, re.I):
            return Rejection.PRICE_SCOPE_AMBIGUOUS
        name = f"{category['category'].lower().replace(' ', '-')} accommodation"
    elif claim in {ClaimType.FOOD_PRICE, ClaimType.LOCAL_PRICE} or origin:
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
        if not re.search(direction, route_context, re.I) or re.search(reverse, route_context, re.I):
            return Rejection.ROUTE_NOT_SUPPORTED
        if mode and not (re.search(r"\b(?:taxi|cab)\b", route_context, re.I) if mode == "hired_taxi"
                         else mentions(mode.replace("_", " "), route_context)):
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
        if claim in {ClaimType.FOOD_PRICE, ClaimType.LOCAL_PRICE}:
            daily = bool(DAILY_UNIT.search(quote) or (
                claim == ClaimType.LOCAL_PRICE and quote.lstrip().startswith("|")
                and re.search(r"(?:one|1)[ -]day", heading, re.I)
                and re.search(r"\|\s*(?:cost|budget|amount) per person\s*\|", heading, re.I)
            ))
            if claim == ClaimType.FOOD_PRICE and not daily:
                unit = ("per_meal" if re.search(r"per meal|a meal", quote, re.I)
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
                elif re.search(r"per (?:ride|journey|trip)|single (?:ride|journey)|ticket fare", quote, re.I):
                    unit = "per_ride"
                else:
                    unit = None
                basis = (r"transport|metro|bus|rickshaw|taxi|cab|sedan|fare",)
            if unit is None:
                return Rejection.PRICE_BASIS_MISSING
        if claim == ClaimType.INTERCITY_PRICE and mode == "hired_taxi":
            unit = "per_vehicle_direction"
            basis = (r"fare|price", r"per (?:vehicle|cab|taxi)", r"one.way|each way")
        elif claim == ClaimType.INTERCITY_PRICE:
            other_modes = {"flight", "bus", "taxi", "train"} - {mode}
            if (re.search(r"\b(?:round.trip|return fare|group|(?:per|for(?: a)?) (?:family|vehicle|couple)|onwards?)\b",
                          quote, re.I)
                    or any(mentions(other, quote) for other in other_modes)):
                return Rejection.PRICE_SCOPE_AMBIGUOUS
            if not re.search(r"\bper (?:person|adult|travell?er)\b", quote, re.I):
                if not re.search(r"\btickets? (?:costs?|rang\w+)|\btickets? (?:ranging )?between|\bper ticket\b", quote, re.I):
                    return Rejection.PRICE_BASIS_MISSING
                unit = "per_ticket_direction"
        amounts = list(PRICE.finditer(quote))
        if len(amounts) != 1 or (not amounts[0][2] and re.search(r"\bfrom\b|\bstarting\b|\bonwards?\b", quote, re.I)):
            return Rejection.PRICE_RANGE_REQUIRED
        remainder = PRICE.sub("", quote)
        if claim == ClaimType.INTERCITY_PRICE:
            remainder = re.sub(r"\band the journey takes \d+\s*(?:hours?|hrs?|h|minutes?|mins?|m)\.?$", "",
                               remainder, flags=re.I)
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
        if not 0 < low <= high:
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
    scope = Applicability(destination=destination, origin=origin, mode=mode, condition=condition)
    expiry = source.retrieved_at + timedelta(
        days=2 if unit or claim == ClaimType.BOOKING else 7 if claim in {ClaimType.HOURS, ClaimType.RESTRICTION} else 30
    )
    return entity, Evidence(
        id=key_for(source.id, entity.id, claim, quote, origin, mode), source_id=source.id,
        entity_id=entity.id, claim=claim, status=EvidenceStatus.ESTIMATED if unit else EvidenceStatus.SOURCE_SUPPORTED,
        span=quote, applicability=scope, low=low, high=high, unit=unit, currency="INR" if unit else None,
        expires_at=expiry, booking_link_type=link,
        package=package, calculation_ready=bool(unit), transit=transit, visit=visit,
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
