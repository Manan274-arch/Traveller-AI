"""Select usable research candidates before sending them to the model."""
import re
import unicodedata

from src.research.evidence import ClaimType, mentions
from src.research.executor import ResearchResult, named_attraction
from src.research.geography import distance_m, normalized
from src.schemas.itinerary import Attraction, Candidates
from src.schemas.trip import AccommodationBooking, ConfirmedTripRequirements

_HOURS = re.compile(r"\b(\d{1,2})(?::(\d\d))?\s*(am|pm)\s*(?:to|[-–])\s*"
                    r"(\d{1,2})(?::(\d\d))?\s*(am|pm)\b", re.I)


def _opening_window(text: str) -> tuple[int | None, int | None]:
    match = _HOURS.search(text)
    if match and re.search(r"daily|every day", text, re.I):
        def minute(hour: str, minutes: str | None, period: str) -> int:
            return (int(hour) % 12 + (12 if period.lower() == "pm" else 0)) * 60 + int(minutes or 0)
        start = minute(*match.groups()[:3])
        end = minute(*match.groups()[3:])
        if start < end:
            return start, end
    return None, None


def _description(text: str) -> str | None:
    cleaned = " ".join("".join(
        " " if char.isspace() else char for char in text
        if char.isspace() or not unicodedata.category(char).startswith("C")
    ).split())
    if len(cleaned) <= 240:
        return cleaned or None
    return cleaned[:239].rsplit(" ", 1)[0].rstrip() + "…"


def select_candidates(requirements: ConfirmedTripRequirements, research: ResearchResult) -> Candidates:
    attractions = []
    by_name = {}
    for entity in research.categories.attractions:
        by_name.setdefault(normalized(entity.name), []).append(entity.id)
    for entity in research.categories.attractions:
        location = research.locations.get(entity.id)
        name = entity.name.strip()
        if (not location or location.status != "verified" or location.point is None
                or not named_attraction(name)):
            continue
        if any(normalized(name) == normalized(item.name) or distance_m(item.point, location.point) < 60
               for item in attractions):
            continue
        related_ids = by_name[normalized(name)]
        evidence = [item for item in research.evidence.evidence if item.entity_id in related_ids]
        # Restrictions without a structured schedule cannot be resolved safely here.
        if any(item.claim == ClaimType.RESTRICTION and re.search(
            r"permanently closed|closed to (?:all )?(?:visitors|the public)|no public access", item.span, re.I
        ) for item in evidence):
            continue
        details = next((item.visit for item in evidence if item.visit and item.visit.description), None)
        duration = next((item.visit.duration_minutes for item in evidence
                         if item.visit and item.visit.duration_minutes is not None), None)
        hours = [item.span for item in evidence if item.claim == ClaimType.HOURS]
        opens, closes = _opening_window(hours[0]) if hours else (None, None)
        attractions.append(Attraction(
            id=entity.id, name=name, point=location.point,
            description=_description(details.description) if details and details.description else None,
            visit_minutes=min(240, max(15, duration)) if duration else 60,
            duration_estimated=True, opens_minute=opens, closes_minute=closes,
            evidence_ids=[item.id for item in evidence],
        ))
    # Suppress separate nested stops only when an original source establishes
    # that the child lies inside another verified candidate's complex.
    nested = set()
    for child in attractions:
        evidence = [row for row in research.evidence.evidence if row.id in child.evidence_ids]
        for parent in attractions:
            if child.id == parent.id or distance_m(child.point, parent.point) > 750:
                continue
            relation = re.compile(r"\b(?:part of|inside|within)\s+(?:the\s+)?"
                                  + re.escape(parent.name) + r"\b", re.I)
            if any(relation.search(row.span) and mentions(child.name, row.span) for row in evidence):
                nested.add(child.id)
                break
    if len(nested) < len(attractions):
        attractions = [item for item in attractions if item.id not in nested]
    attractions.sort(key=lambda item: -sum(
        mentions(interest, item.name + " " + (item.description or ""))
        or (interest.casefold().endswith("s") and mentions(interest[:-1], item.name))
        for interest in requirements.preferences.interests
    ))
    no_stay = requirements.accommodation and requirements.accommodation.stay_nights == 0
    hotels = [] if no_stay or any(isinstance(item, AccommodationBooking) for item in requirements.existing_bookings) else list({
        item.provider_id: item for item in research.accommodation.candidates + research.accommodation.remaining
        if all(value != "incompatible" for value in item.hard_requirements.values())
    }.values())
    # A useful hotel is close to the actual sightseeing pool, not necessarily
    # the geographic centre of a large state.
    target = research.destination_context.centroid if research.destination_context else None
    sightseeing = attractions[:12]
    def proximity(item):
        if sightseeing:
            return sum(distance_m(item.point, sight.point) for sight in sightseeing) / len(sightseeing)
        return distance_m(item.point, target) if target else 0
    category = requirements.accommodation.category if requirements.accommodation else None
    label = category.value.replace("_", " ").capitalize() + " category reported" if category else ""
    hotels.sort(key=lambda item: (
        any(value == "unverified" for value in item.hard_requirements.values()),
        "Private room reported" not in item.preference_evidence,
        label not in item.preference_evidence,
        proximity(item),
        item.indicative_room_low is None,
    ))
    return Candidates(attractions=attractions, accommodation=hotels[:5])
