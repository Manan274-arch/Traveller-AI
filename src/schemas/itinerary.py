"""Public itinerary snapshots and generation outcomes."""
from datetime import date as CalendarDate
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.research.executor import AccommodationCandidate
from src.research.geography import DestinationContext, DestinationResolution, RouteResult
from src.schemas.trip import ConfirmedTripRequirements, ExpenseCategory, ExpenseComponent, MoneyAmount
from src.tools.providers import Point


class Attraction(BaseModel):
    id: str
    name: str
    point: Point
    description: str | None = None
    visit_minutes: int = Field(default=60, ge=15, le=240)
    duration_estimated: bool = True
    opens_minute: int | None = None
    closes_minute: int | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class Candidates(BaseModel):
    attractions: list[Attraction]
    accommodation: list[AccommodationCandidate]


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, ge=1)
    allocations: dict[ExpenseCategory, MoneyAmount] | None = None
    local_rides_per_traveller_per_day: int | None = Field(default=None, ge=1, le=20)
    local_vehicle_km_per_day: Decimal | None = Field(default=None, gt=0, le=5000, allow_inf_nan=False)
    local_vehicle_packages_per_day: int | None = Field(default=None, ge=1, le=4)
    one_ticket_per_traveller: bool = False


class Expense(BaseModel):
    component: ExpenseComponent
    status: Literal["estimated", "confirmed", "partial", "unknown", "not_applicable"]
    low: Decimal | None = None
    high: Decimal | None = None
    confirmed: Decimal = Decimal(0)
    evidence_ids: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class Budget(BaseModel):
    total: Decimal
    contingency_rate: Decimal
    planned_spending: Decimal
    reserved_budget: Decimal
    allocations: dict[ExpenseCategory, Decimal]
    expenses: list[Expense]
    confirmed_total: Decimal
    remaining_budget: Decimal
    known_low: Decimal
    known_high: Decimal
    estimated_high: Decimal | None = None
    complete: bool
    assessment: Literal["within_budget", "potential_overrun", "over_budget", "incomplete"]


class Activity(BaseModel):
    kind: Literal["visit", "meal", "buffer", "transfer"]
    title: str
    start_minute: int = Field(ge=0, lt=1440)
    end_minute: int = Field(gt=0, le=1440)
    attraction: Attraction | None = None


class RouteLeg(BaseModel):
    origin_id: str
    destination_id: str
    travel: RouteResult
    attribution: str | None = None


class ItineraryDay(BaseModel):
    number: int
    date: CalendarDate | None = None
    theme: str
    activities: list[Activity]
    routes: list[RouteLeg] = Field(default_factory=list)


class Journey(BaseModel):
    direction: Literal["outbound", "return"]
    mode: str | None = None
    estimated_minutes: int | None = None
    departs_at: AwareDatetime | None = None
    arrives_at: AwareDatetime | None = None
    booking_url: str | None = None
    link_type: Literal["booking", "search"] | None = None
    road_route: RouteResult | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class EvidenceReference(BaseModel):
    id: str
    source_url: str
    attribution: str
    retrieved_at: AwareDatetime
    claim: str


class Issue(BaseModel):
    code: str
    detail: str
    blocking: bool = False


class Itinerary(BaseModel):
    requirements: ConfirmedTripRequirements
    destination: DestinationContext
    accommodation: AccommodationCandidate | None = None
    accommodation_alternatives: list[AccommodationCandidate]
    days: list[ItineraryDay]
    attraction_alternatives: list[Attraction]
    intercity: list[Journey]
    local_modes: list[str]
    budget: Budget
    evidence: list[EvidenceReference]
    issues: list[Issue]


class CandidateCounts(BaseModel):
    researched: int = 0
    geographically_verified: int = 0
    eligible: int = 0
    supplied: int = 0
    selected: int = 0
    scheduled: int = 0
    alternatives: int = 0
    lodging_rate_units: list[str] = Field(default_factory=list)


class GenerationResult(BaseModel):
    status: Literal["generated", "budget_incomplete", "clarification_required", "generation_failed"]
    estimate_baseline: dict[ExpenseComponent, Expense] = Field(default_factory=dict, exclude=True)
    calculation_inputs: GenerationRequest | None = Field(default=None, exclude=True)
    itinerary_id: UUID | None = None
    version: int | None = None
    itinerary: Itinerary | None = None
    destination_query: str | None = None
    destination_resolution: DestinationResolution | None = None
    issues: list[Issue] = Field(default_factory=list)
    usage: dict[str, dict[str, int | float]] = Field(default_factory=dict)
    latency_seconds: float = 0
    candidate_counts: CandidateCounts = Field(default_factory=CandidateCounts)
