"""Select usable research candidates before sending them to the model."""
import re

from src.research.evidence import ClaimType, mentions
from src.research.executor import ResearchResult, named_attraction
from src.research.geography import distance_m, normalized
from src.schemas.itinerary import Attraction, Candidates
from src.schemas.trip import ConfirmedTripRequirements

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


def select_candidates(requirements: ConfirmedTripRequirements, research: ResearchResult) -> Candidates:
    attractions = []
    for entity in research.categories.attractions:
        location = research.locations.get(entity.id)
        name = entity.name.strip()
        if (not location or location.status != "verified" or location.point is None
                or not named_attraction(name)):
            continue
        if any(normalized(name) == normalized(item.name) or distance_m(item.point, location.point) < 60
               for item in attractions):
            continue
        evidence = [item for item in research.evidence.evidence if item.entity_id == entity.id]
        # Restrictions without a structured schedule cannot be resolved safely here.
        if any(item.claim == ClaimType.RESTRICTION for item in evidence):
            continue
        details = next((item.visit for item in evidence if item.visit and item.visit.description), None)
        duration = next((item.visit.duration_minutes for item in evidence
                         if item.visit and item.visit.duration_minutes is not None), None)
        hours = [item.span for item in evidence if item.claim == ClaimType.HOURS]
        opens, closes = _opening_window(hours[0]) if hours else (None, None)
        if hours and opens is None:
            continue
        attractions.append(Attraction(
            id=entity.id, name=name, point=location.point,
            description=(f"Visit {name} in {entity.destination}." if details else None),
            visit_minutes=min(240, max(15, duration)) if duration else 60,
            duration_estimated=True, opens_minute=opens, closes_minute=closes,
            evidence_ids=[item.id for item in evidence],
        ))
    attractions.sort(key=lambda item: -sum(
        mentions(interest, item.name)
        or (interest.casefold().endswith("s") and mentions(interest[:-1], item.name))
        for interest in requirements.preferences.interests
    ))
    hotels = sorted(research.accommodation.candidates,
                    key=lambda item: sum(value == "unverified" for value in item.hard_requirements.values()))
    return Candidates(attractions=attractions, accommodation=hotels[:5])
