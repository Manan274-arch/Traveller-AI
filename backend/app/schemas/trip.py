from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import MISSING, BaseModel, ConfigDict, Field, StringConstraints


TripText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TripDuration = Annotated[int, Field(ge=1, le=14, strict=True)]
TripBudget = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
CurrencyCode = Annotated[
    str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")
]
TravellerCount = Annotated[int, Field(ge=1, strict=True)]


class TripCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: TripText
    destination: TripText
    additional_destinations: list[TripText] = Field(default_factory=list)
    start_date: date | None = None
    duration_days: TripDuration
    total_budget: TripBudget
    currency: CurrencyCode
    travellers: TravellerCount = 1
    travel_preferences: list[TripText] = Field(default_factory=list)
    hard_constraints: list[TripText] = Field(default_factory=list)


class TripUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: TripText | MISSING = MISSING
    destination: TripText | MISSING = MISSING
    additional_destinations: list[TripText] | MISSING = MISSING
    start_date: date | None | MISSING = MISSING
    duration_days: TripDuration | MISSING = MISSING
    total_budget: TripBudget | MISSING = MISSING
    currency: CurrencyCode | MISSING = MISSING
    travellers: TravellerCount | MISSING = MISSING
    travel_preferences: list[TripText] | MISSING = MISSING
    hard_constraints: list[TripText] | MISSING = MISSING


class TripResponse(TripCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime
    updated_at: datetime


class TripListResponse(BaseModel):
    items: list[TripResponse]
    total: int
    limit: int
    offset: int
