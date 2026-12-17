from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.schemas.itinerary import GenerationResult, LocalUsage
from src.schemas.trip import (
    ConfirmedExpense, ExpenseCategory, ExpenseComponent, LocalMode, MoneyAmount, OwnCarRequirementsPatch,
    Pace, TripDraftUpdate, TripDuration,
)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


class Expenses(Action):
    kind: Literal["expenses"]
    expenses: list[ConfirmedExpense] = Field(default_factory=list, max_length=5)
    remove_components: set[ExpenseComponent] = Field(default_factory=set)


class Allocation(Action):
    kind: Literal["allocation"]
    allocations: dict[ExpenseCategory, MoneyAmount] | None
    reserve_rate: Annotated[MoneyAmount, Field(le=1)] | None = None


class Vehicle(Action):
    kind: Literal["vehicle"]
    vehicle: OwnCarRequirementsPatch


class LocalUsageChange(Action):
    kind: Literal["local_usage"]
    usage: LocalUsage


class AttractionReplacement(Action):
    kind: Literal["replace_attraction"]
    attraction_id: str
    alternative_id: str


class AccommodationReplacement(Action):
    kind: Literal["replace_accommodation"]
    alternative_id: str


class DaySchedule(Action):
    kind: Literal["schedule"]
    day: int = Field(ge=1, le=14)
    attraction_ids: list[str] = Field(max_length=4)


class PaceChange(Action):
    kind: Literal["pace"]
    pace: Pace


class LocalTransport(Action):
    kind: Literal["local_transport"]
    modes: list[LocalMode]


class DurationChange(Action):
    kind: Literal["duration"]
    duration_days: TripDuration


class RequirementsChange(Action):
    kind: Literal["requirements"]
    changes: TripDraftUpdate


Refinement = Annotated[
    Expenses | Allocation | Vehicle | LocalUsageChange | AttractionReplacement | AccommodationReplacement
    | DaySchedule | PaceChange | LocalTransport | DurationChange | RequirementsChange,
    Field(discriminator="kind"),
]


class Restoration(Action):
    version: int = Field(ge=1)


class RefinementResult(BaseModel):
    status: Literal["confirmation_required", "clarification_required", "modified", "budget_incomplete", "unchanged"]
    result: GenerationResult | None = None
    detail: str | None = None
