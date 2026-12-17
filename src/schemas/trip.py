from datetime import date, datetime, timedelta, timezone
from calendar import monthrange
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    MISSING,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)


TripText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TripDuration = Annotated[int, Field(ge=1, le=14, strict=True)]
TripBudget = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
TravellerCount = Annotated[int, Field(ge=1, le=2_147_483_647, strict=True)]


class TripStatus(StrEnum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    LEGACY_NEEDS_REVIEW = "legacy_needs_review"


class DatePrecision(StrEnum):
    EXACT = "exact"
    MONTH = "month"
    WINDOW = "window"


class IntercityMode(StrEnum):
    TRAIN = "train"
    BUS = "bus"
    FLIGHT = "flight"
    OWN_CAR = "own_car"
    HIRED_TAXI = "hired_taxi"
    NO_PREFERENCE = "no_preference"


class LocalMode(StrEnum):
    WALKING = "walking"
    PUBLIC_TRANSPORT = "public_transport"
    AUTO_RICKSHAW = "auto_rickshaw"
    HIRED_TAXI = "hired_taxi"
    RENTAL_CAR = "rental_car"
    RENTAL_SCOOTER = "rental_scooter"


class FuelType(StrEnum):
    PETROL = "petrol"
    DIESEL = "diesel"
    CNG = "cng"
    ELECTRIC = "electric"
    OTHER = "other"


class AccommodationCategory(StrEnum):
    BUDGET = "budget"
    MID_RANGE = "mid_range"
    PREMIUM = "premium"


class RoomType(StrEnum):
    PRIVATE = "private"
    SHARED = "shared"


class PreferenceStrength(StrEnum):
    PREFERRED = "preferred"
    REQUIRED = "required"


class Pace(StrEnum):
    RELAXED = "relaxed"
    BALANCED = "balanced"
    FAST = "fast"


class JourneyDirection(StrEnum):
    OUTBOUND = "outbound"
    RETURN = "return"


class BookingKind(StrEnum):
    ACCOMMODATION = "accommodation"
    INTERCITY = "intercity"
    LOCAL_TRANSPORT = "local_transport"


class ExpenseCategory(StrEnum):
    ACCOMMODATION = "accommodation"
    INTERCITY_TRANSPORT = "intercity_transport"
    LOCAL_TRANSPORT = "local_transport"
    FOOD = "food"


class ExpenseCoverage(StrEnum):
    PARTIAL = "partial"
    FULL = "full"


class ExpenseComponent(StrEnum):
    """Each value covers one disjoint cost bucket for the traveller group."""

    ACCOMMODATION = "accommodation"
    OUTBOUND_INTERCITY = "outbound_intercity"
    RETURN_INTERCITY = "return_intercity"
    LOCAL_TRANSPORT = "local_transport"
    FOOD = "food"


# Local transport includes any station/airport transfers and local car costs.
# Intercity components cover only their respective long-distance journeys.
_COMPONENT_SCOPE = {
    ExpenseComponent.ACCOMMODATION: (ExpenseCategory.ACCOMMODATION, None),
    ExpenseComponent.OUTBOUND_INTERCITY: (ExpenseCategory.INTERCITY_TRANSPORT, JourneyDirection.OUTBOUND),
    ExpenseComponent.RETURN_INTERCITY: (ExpenseCategory.INTERCITY_TRANSPORT, JourneyDirection.RETURN),
    ExpenseComponent.LOCAL_TRANSPORT: (ExpenseCategory.LOCAL_TRANSPORT, None),
    ExpenseComponent.FOOD: (ExpenseCategory.FOOD, None),
}

MoneyAmount = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
ReserveRate = Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]
RoomCount = Annotated[int, Field(ge=1, strict=True)]
StayNights = Annotated[int, Field(ge=0, le=14, strict=True)]
CalendarYear = Annotated[int, Field(ge=1, le=9999, strict=True)]
CalendarMonth = Annotated[int, Field(ge=1, le=12, strict=True)]


class RequirementsSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", serialize_by_alias=True)


class CoveredBudget(RequirementsSchema):
    amount: TripBudget
    currency: Literal["INR"] = "INR"
    reserve_rate: ReserveRate | None = None


class ExactTravelDates(RequirementsSchema):
    precision: Literal[DatePrecision.EXACT]
    start_date: date


class MonthTravelDates(RequirementsSchema):
    precision: Literal[DatePrecision.MONTH]
    year: CalendarYear
    month: CalendarMonth


class WindowTravelDates(RequirementsSchema):
    precision: Literal[DatePrecision.WINDOW]
    earliest_start: date
    latest_start: date

    @model_validator(mode="after")
    def validate_window(self) -> "WindowTravelDates":
        if self.latest_start < self.earliest_start:
            raise ValueError("latest_start must be on or after earliest_start")
        return self


TravelDates = Annotated[
    ExactTravelDates | MonthTravelDates | WindowTravelDates, Field(discriminator="precision")
]


class AccommodationRequirements(RequirementsSchema):
    category: AccommodationCategory | None = None
    category_strength: PreferenceStrength = PreferenceStrength.PREFERRED
    room_type: RoomType | None = None
    room_type_strength: PreferenceStrength = PreferenceStrength.PREFERRED
    room_count: RoomCount | None = None
    stay_nights: StayNights | None = None

    @model_validator(mode="after")
    def validate_accommodation(self) -> "AccommodationRequirements":
        if self.category is None and self.category_strength == PreferenceStrength.REQUIRED:
            raise ValueError("a required accommodation category must specify a category")
        if self.room_type is None and self.room_type_strength == PreferenceStrength.REQUIRED:
            raise ValueError("a required room type must specify a room type")
        if self.stay_nights == 0 and self.room_count is not None:
            raise ValueError("zero lodging nights cannot include a room count")
        return self


class ModePreference(RequirementsSchema):
    mode: IntercityMode
    strength: PreferenceStrength = PreferenceStrength.PREFERRED

    @model_validator(mode="after")
    def validate_strength(self) -> "ModePreference":
        if self.mode == IntercityMode.NO_PREFERENCE and self.strength == PreferenceStrength.REQUIRED:
            raise ValueError("no_preference cannot be a required mode")
        return self


class IntercityRequirements(RequirementsSchema):
    outbound: ModePreference | None = None
    return_leg: ModePreference | None = Field(default=None, alias="return")


class OwnCarRequirements(RequirementsSchema):
    fuel_type: FuelType | None = None
    mileage_km_per_litre: TripBudget | None = None
    fuel_price_inr_per_litre: TripBudget | None = None
    use_locally: bool | None = None
    tolls_inr: MoneyAmount | None = None
    parking_inr: MoneyAmount | None = None

    @model_validator(mode="after")
    def validate_fuel_units(self) -> "OwnCarRequirements":
        if self.fuel_type in {FuelType.CNG, FuelType.ELECTRIC, FuelType.OTHER} and (
            self.mileage_km_per_litre is not None or self.fuel_price_inr_per_litre is not None
        ):
            raise ValueError("litre-based inputs require a litre-based fuel type")
        return self


class TransportRequirements(RequirementsSchema):
    return_required: bool | None = Field(default=None, strict=True)
    intercity: IntercityRequirements | None = None
    local_modes: list[LocalMode] | None = None
    vehicle: OwnCarRequirements | None = None

    def selected_mode(self, direction: JourneyDirection) -> ModePreference | None:
        if self.intercity is None:
            return None
        return self.intercity.outbound if direction == JourneyDirection.OUTBOUND else self.intercity.return_leg

    @model_validator(mode="after")
    def validate_transport(self) -> "TransportRequirements":
        if self.return_required is False and self.selected_mode(JourneyDirection.RETURN) is not None:
            raise ValueError("a one-way trip cannot specify a return mode")
        if self.local_modes is not None and len(set(self.local_modes)) != len(self.local_modes):
            raise ValueError("local modes must be unique")
        return self


class BookingBase(RequirementsSchema):
    id: UUID
    label: TripText


class AccommodationBooking(BookingBase):
    kind: Literal[BookingKind.ACCOMMODATION]
    check_in: date | None = None
    check_out: date | None = None
    breakfast_included: bool = False

    @model_validator(mode="after")
    def validate_check_out(self) -> "AccommodationBooking":
        if self.check_in is not None and self.check_out is not None and self.check_out <= self.check_in:
            raise ValueError("check_out must be after check_in")
        return self


class IntercityBooking(BookingBase):
    kind: Literal[BookingKind.INTERCITY]
    direction: JourneyDirection
    mode: IntercityMode
    departs_at: AwareDatetime | None = None
    arrives_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_journey(self) -> "IntercityBooking":
        if self.mode in {IntercityMode.NO_PREFERENCE, IntercityMode.OWN_CAR}:
            raise ValueError("an intercity booking must name a bookable transport mode")
        if self.departs_at is not None and self.arrives_at is not None and self.arrives_at <= self.departs_at:
            raise ValueError("arrives_at must be after departs_at")
        return self


class LocalTransportBooking(BookingBase):
    kind: Literal[BookingKind.LOCAL_TRANSPORT]
    scheduled_at: AwareDatetime | None = None


ExistingBooking = Annotated[
    AccommodationBooking | IntercityBooking | LocalTransportBooking, Field(discriminator="kind")
]


def booking_component(booking: ExistingBooking) -> ExpenseComponent:
    if isinstance(booking, IntercityBooking):
        if booking.direction == JourneyDirection.OUTBOUND:
            return ExpenseComponent.OUTBOUND_INTERCITY
        return ExpenseComponent.RETURN_INTERCITY
    if isinstance(booking, AccommodationBooking):
        return ExpenseComponent.ACCOMMODATION
    return ExpenseComponent.LOCAL_TRANSPORT


class ConfirmedExpense(RequirementsSchema):
    id: UUID
    category: ExpenseCategory
    component: ExpenseComponent
    direction: JourneyDirection | None = None
    booking_id: UUID | None = None
    amount: MoneyAmount
    coverage: ExpenseCoverage

    @model_validator(mode="after")
    def validate_scope(self) -> "ConfirmedExpense":
        if (self.category, self.direction) != _COMPONENT_SCOPE[self.component]:
            raise ValueError("expense category and direction must match the canonical component")
        return self


SightseeingMinute = Annotated[int, Field(ge=0, le=1439, strict=True)]


class TripPreferences(RequirementsSchema):
    arrival_day_start_minute: SightseeingMinute | None = None
    departure_day_end_minute: SightseeingMinute | None = None
    interests: list[TripText] = Field(default_factory=list)
    pace: Pace | None = None
    comfort: TripText | None = None
    spending_priorities: list[ExpenseCategory] = Field(default_factory=list)
    notes: list[TripText] = Field(default_factory=list)


class TripRequirementsDraft(RequirementsSchema):
    destination: TripText
    origin: TripText | None = None
    duration_days: TripDuration | None = None
    travel_dates: TravelDates | None = None
    travellers: TravellerCount | None = None
    budget: CoveredBudget | None = None
    transport: TransportRequirements | None = None
    accommodation: AccommodationRequirements | None = None
    existing_bookings: list[ExistingBooking] | None = None
    confirmed_expenses: list[ConfirmedExpense] = Field(default_factory=list)
    preferences: TripPreferences = Field(default_factory=TripPreferences)
    hard_constraints: list[TripText] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_trip_consistency(self) -> "TripRequirementsDraft":
        bookings = self.existing_bookings or []
        booking_by_id = {booking.id: booking for booking in bookings}
        if len(booking_by_id) != len(bookings):
            raise ValueError("booking IDs must be unique")

        for booking in bookings:
            if isinstance(booking, AccommodationBooking) and (
                self.accommodation is not None and self.accommodation.stay_nights == 0
            ):
                raise ValueError("zero lodging nights conflict with an accommodation booking")
            if not isinstance(booking, IntercityBooking) or self.transport is None:
                continue
            if self.transport.return_required is False and booking.direction == JourneyDirection.RETURN:
                raise ValueError("a one-way trip cannot include a return booking")
            preference = self.transport.selected_mode(booking.direction)
            if preference is not None and preference.strength == PreferenceStrength.REQUIRED and preference.mode != booking.mode:
                raise ValueError("an intercity booking conflicts with a required mode")

        if len({expense.id for expense in self.confirmed_expenses}) != len(self.confirmed_expenses):
            raise ValueError("confirmed expense IDs must be unique")
        if len({expense.component for expense in self.confirmed_expenses}) != len(self.confirmed_expenses):
            raise ValueError("only one confirmed expense per canonical component is allowed")

        for expense in self.confirmed_expenses:
            if (self.transport is not None and self.transport.return_required is False
                    and expense.component == ExpenseComponent.RETURN_INTERCITY):
                raise ValueError("a one-way trip cannot include a return expense")
            if expense.booking_id is None:
                continue
            linked = booking_by_id.get(expense.booking_id)
            if linked is None or booking_component(linked) != expense.component:
                raise ValueError("linked booking must exist and match the expense component")
            if expense.coverage == ExpenseCoverage.FULL and sum(
                booking_component(booking) == expense.component for booking in bookings
            ) > 1:
                raise ValueError("a full component expense covering multiple bookings must be unlinked")
        return self


class ConfirmedTransportRequirements(TransportRequirements):
    return_required: bool = Field(strict=True)

    @model_validator(mode="after")
    def validate_vehicle_for_confirmation(self) -> "ConfirmedTransportRequirements":
        selected = [self.selected_mode(direction) for direction in JourneyDirection]
        intercity_own_car = any(option is not None and option.mode == IntercityMode.OWN_CAR for option in selected)
        if intercity_own_car and (self.vehicle is None or self.vehicle.use_locally is None):
            raise ValueError("own-car travel requires a vehicle and an explicit local-use choice")
        if self.vehicle is not None and not intercity_own_car and self.vehicle.use_locally is not True:
            raise ValueError("vehicle requirements need own-car intercity travel or local own-car use")
        return self


class ConfirmedTripRequirements(TripRequirementsDraft):
    origin: TripText
    duration_days: TripDuration
    travel_dates: TravelDates
    travellers: TravellerCount
    budget: CoveredBudget
    transport: ConfirmedTransportRequirements
    existing_bookings: list[ExistingBooking]

    @model_validator(mode="after")
    def validate_confirmed_booking_order(self) -> "ConfirmedTripRequirements":
        outbound_arrivals = [
            booking.arrives_at for booking in self.existing_bookings
            if isinstance(booking, IntercityBooking)
            and booking.direction == JourneyDirection.OUTBOUND
            and booking.arrives_at is not None
        ]
        return_departures = [
            booking.departs_at for booking in self.existing_bookings
            if isinstance(booking, IntercityBooking)
            and booking.direction == JourneyDirection.RETURN
            and booking.departs_at is not None
        ]
        if outbound_arrivals and return_departures and min(return_departures) < max(outbound_arrivals):
            raise ValueError("return departure cannot precede outbound arrival")
        return self


class InferredField(StrEnum):
    DESTINATION = "destination"
    ORIGIN = "origin"
    DURATION = "duration_days"
    DATES = "travel_dates"
    TRAVELLERS = "travellers"
    BUDGET = "budget"
    TRANSPORT = "transport"
    ACCOMMODATION = "accommodation"
    BOOKINGS = "existing_bookings"
    HARD_CONSTRAINTS = "hard_constraints"
    PREFERENCES = "preferences"


def structure_hard_constraints(trip: TripRequirementsDraft) -> TripRequirementsDraft:
    """Apply only literal, unambiguous constraints that match existing fields."""
    terms = {value.strip().casefold().rstrip(".") for value in trip.hard_constraints}
    if not terms:
        return trip
    values = trip.model_dump(by_alias=True)
    accommodation = values["accommodation"]
    if {"private room required", "private room only"} & terms:
        if accommodation is None:
            accommodation = values["accommodation"] = {}
        if accommodation.get("room_type") in {None, "private"}:
            accommodation.update(room_type="private", room_type_strength="required")
    modes = [mode for mode in IntercityMode if mode != IntercityMode.NO_PREFERENCE
             and mode.value.replace("_", " ") + " only" in terms]
    transport = values["transport"]
    if len(modes) == 1 and transport and transport["return_required"] is not None:
        legs = transport["intercity"] or {}
        sides = ("outbound", "return") if transport["return_required"] else ("outbound",)
        if all(not legs.get(side) or legs[side]["mode"] in {modes[0], IntercityMode.NO_PREFERENCE} for side in sides):
            for side in sides:
                legs[side] = {"mode": modes[0], "strength": "required"}
            transport["intercity"] = legs
    return TripRequirementsDraft.model_validate(values)


def unresolved_hard_constraints(trip: TripRequirementsDraft) -> list[str]:
    """A text requirement is resolved only by an equivalent required field."""
    accommodation = trip.accommodation
    matched = set()
    if accommodation and accommodation.room_type == "private" and accommodation.room_type_strength == "required":
        matched.update({"private room required", "private room only"})
    if trip.transport:
        outbound = trip.transport.selected_mode(JourneyDirection.OUTBOUND)
        returning = trip.transport.selected_mode(JourneyDirection.RETURN)
        if (outbound and outbound.strength == "required"
                and (trip.transport.return_required is False or (
                    trip.transport.return_required and returning and returning.strength == "required"
                    and returning.mode == outbound.mode))):
            matched.add(outbound.mode.value.replace("_", " ") + " only")
    return [value for value in trip.hard_constraints if value.strip().casefold().rstrip(".") not in matched]


def confirm_trip_requirements(
    draft: TripRequirementsDraft, inferred_fields: tuple[InferredField, ...] = ()
) -> ConfirmedTripRequirements:
    """Build a confirmed snapshot only from an explicitly accepted, complete draft."""
    pending = set(inferred_fields) - {InferredField.PREFERENCES}
    if pending:
        raise ValueError("unconfirmed requirement inferences: " + ", ".join(sorted(pending)))
    return ConfirmedTripRequirements.model_validate(draft.model_dump())


def planning_review_fields(trip: TripRequirementsDraft, *, today: date | None = None) -> list[str]:
    """Generation-only checks: old saved versions remain readable."""
    today = today or datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    missing = []
    dates = trip.travel_dates
    if isinstance(dates, ExactTravelDates) and dates.start_date < today:
        missing.append("travel_dates")
    elif isinstance(dates, MonthTravelDates) and date(dates.year, dates.month, monthrange(dates.year, dates.month)[1]) < today:
        missing.append("travel_dates")
    elif isinstance(dates, WindowTravelDates) and dates.latest_start < today:
        missing.append("travel_dates")
    transport = trip.transport
    if not transport:
        return missing
    booked = {booking.direction for booking in trip.existing_bookings or []
              if isinstance(booking, IntercityBooking)}
    outbound = transport.selected_mode(JourneyDirection.OUTBOUND)
    returning = transport.selected_mode(JourneyDirection.RETURN)
    outbound_known = bool(outbound and outbound.mode != IntercityMode.NO_PREFERENCE)
    if not outbound_known and JourneyDirection.OUTBOUND not in booked:
        missing.append("transport.intercity.outbound.mode")
    if transport.return_required and JourneyDirection.RETURN not in booked and (
        (returning and returning.mode == IntercityMode.NO_PREFERENCE) or
        (not returning and not outbound_known and JourneyDirection.OUTBOUND not in booked)
    ):
        missing.append("transport.intercity.return.mode")
    return missing


CLARIFICATION_QUESTIONS = {
    "origin": "Which city are you leaving from?",
    "destination": "Where would you like to go?",
    "duration_days": "How many days will you travel?",
    "travel_dates": "When would you like to travel? Please give upcoming dates.",
    "travellers": "How many people are travelling?",
    "budget": "What is your total group budget in rupees?",
    "budget.amount": "What is your total group budget in rupees?",
    "transport": "How would you like to travel, and do you need a return journey?",
    "transport.return_required": "Will you need a return journey, or is this a one-way trip?",
    "transport.intercity.outbound.mode": "How will you travel to the destination: train, bus, flight, your own car or taxi?",
    "transport.intercity.return.mode": "How will you travel back?",
    "transport.vehicle.use_locally": "Will you use your own car at the destination too?",
    "existing_bookings": "Have you already booked any accommodation or transport?",
    "accommodation.room_count": "How many rooms will your group need?",
}


def clarification_questions(fields: list[str]) -> str:
    questions = []
    for field in fields:
        path = field.removeprefix("requirements.")
        question = CLARIFICATION_QUESTIONS.get(path)
        if question is None and path.startswith("travel_dates."):
            question = CLARIFICATION_QUESTIONS["travel_dates"]
        if question is None:
            question = "Could you review the highlighted trip details or edit them directly?"
        if question not in questions:
            questions.append(question)
    return " ".join(questions)


class TripDraftCreate(RequirementsSchema):
    requirements: TripRequirementsDraft


class CoveredBudgetPatch(RequirementsSchema):
    amount: TripBudget | MISSING = MISSING
    currency: Literal["INR"] | MISSING = MISSING
    reserve_rate: ReserveRate | None | MISSING = MISSING


class TravelDatesPatch(RequirementsSchema):
    precision: DatePrecision | MISSING = MISSING
    start_date: date | MISSING = MISSING
    year: CalendarYear | MISSING = MISSING
    month: CalendarMonth | MISSING = MISSING
    earliest_start: date | MISSING = MISSING
    latest_start: date | MISSING = MISSING


class AccommodationRequirementsPatch(RequirementsSchema):
    category: AccommodationCategory | None | MISSING = MISSING
    category_strength: PreferenceStrength | MISSING = MISSING
    room_type: RoomType | None | MISSING = MISSING
    room_type_strength: PreferenceStrength | MISSING = MISSING
    room_count: RoomCount | None | MISSING = MISSING
    stay_nights: StayNights | None | MISSING = MISSING


class ModePreferencePatch(RequirementsSchema):
    mode: IntercityMode | MISSING = MISSING
    strength: PreferenceStrength | MISSING = MISSING


class IntercityRequirementsPatch(RequirementsSchema):
    outbound: ModePreferencePatch | None | MISSING = MISSING
    return_leg: ModePreferencePatch | None | MISSING = Field(default=MISSING, alias="return")


class OwnCarRequirementsPatch(RequirementsSchema):
    fuel_type: FuelType | None | MISSING = MISSING
    mileage_km_per_litre: TripBudget | None | MISSING = MISSING
    fuel_price_inr_per_litre: TripBudget | None | MISSING = MISSING
    use_locally: bool | None | MISSING = Field(default=MISSING, strict=True)
    tolls_inr: MoneyAmount | None | MISSING = MISSING
    parking_inr: MoneyAmount | None | MISSING = MISSING


class TransportRequirementsPatch(RequirementsSchema):
    return_required: bool | None | MISSING = Field(default=MISSING, strict=True)
    intercity: IntercityRequirementsPatch | None | MISSING = MISSING
    local_modes: list[LocalMode] | None | MISSING = MISSING
    vehicle: OwnCarRequirementsPatch | None | MISSING = MISSING


class TripPreferencesPatch(RequirementsSchema):
    arrival_day_start_minute: SightseeingMinute | None | MISSING = MISSING
    departure_day_end_minute: SightseeingMinute | None | MISSING = MISSING
    interests: list[TripText] | MISSING = MISSING
    pace: Pace | None | MISSING = MISSING
    comfort: TripText | None | MISSING = MISSING
    spending_priorities: list[ExpenseCategory] | MISSING = MISSING
    notes: list[TripText] | MISSING = MISSING


class TripRequirementsPatch(RequirementsSchema):
    destination: TripText | MISSING = MISSING
    origin: TripText | None | MISSING = MISSING
    duration_days: TripDuration | None | MISSING = MISSING
    travel_dates: TravelDatesPatch | None | MISSING = MISSING
    travellers: TravellerCount | None | MISSING = MISSING
    budget: CoveredBudgetPatch | None | MISSING = MISSING
    transport: TransportRequirementsPatch | None | MISSING = MISSING
    accommodation: AccommodationRequirementsPatch | None | MISSING = MISSING
    existing_bookings: list[ExistingBooking] | None | MISSING = MISSING
    confirmed_expenses: list[ConfirmedExpense] | MISSING = MISSING
    preferences: TripPreferencesPatch | MISSING = MISSING
    hard_constraints: list[TripText] | MISSING = MISSING


class TripDraftUpdate(RequirementsSchema):
    requirements: TripRequirementsPatch = Field(default_factory=TripRequirementsPatch)


def _merge_requirements(current: dict, changes: dict) -> dict:
    merged = current.copy()
    for key, value in changes.items():
        if isinstance(value, dict) and not value:
            continue
        if not isinstance(value, dict) or not isinstance(current.get(key), dict):
            merged[key] = value
        elif key == "travel_dates" and "precision" in value and value["precision"] != current[key]["precision"]:
            merged[key] = value
        else:
            merged[key] = _merge_requirements(current[key], value)
    return merged


def apply_trip_requirements_patch(
    draft: TripRequirementsDraft, patch: TripDraftUpdate
) -> TripRequirementsDraft:
    """Merge typed objects, replace lists, and revalidate without mutating the input."""
    return TripRequirementsDraft.model_validate(
        _merge_requirements(draft.model_dump(), patch.requirements.model_dump(exclude_unset=True))
    )


class TripRequirementsResponseBase(RequirementsSchema):
    id: UUID
    created_at: AwareDatetime
    updated_at: AwareDatetime


class TripDraftResponse(TripRequirementsResponseBase):
    status: Literal[TripStatus.DRAFT] = TripStatus.DRAFT
    requirements: TripRequirementsDraft
    inferred_fields: list[InferredField] = Field(default_factory=list)


class TripConfirmedResponse(TripRequirementsResponseBase):
    status: Literal[TripStatus.CONFIRMED] = TripStatus.CONFIRMED
    requirements: ConfirmedTripRequirements


class LegacyTripRequirements(RequirementsSchema):
    """Preserve values accepted by revision 0001 for display and archival."""

    model_config = ConfigDict(from_attributes=True)

    origin: str
    destination: str
    additional_destinations: list[JsonValue]
    start_date: date | None
    duration_days: int
    total_budget: Decimal
    currency: str
    travellers: int
    travel_preferences: list[JsonValue]
    hard_constraints: list[JsonValue]


class LegacyTripResponse(TripRequirementsResponseBase):
    status: Literal[TripStatus.LEGACY_NEEDS_REVIEW] = TripStatus.LEGACY_NEEDS_REVIEW
    legacy_requirements: LegacyTripRequirements
    review_reasons: Annotated[list[TripText], Field(min_length=1)]


TripRequirementsResponse = Annotated[
    TripDraftResponse | TripConfirmedResponse | LegacyTripResponse, Field(discriminator="status")
]


class TripRequirementsListResponse(RequirementsSchema):
    items: list[TripRequirementsResponse]
    total: int
    limit: int
    offset: int
