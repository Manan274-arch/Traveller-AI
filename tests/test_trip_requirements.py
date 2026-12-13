from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from backend.app.db.models.trip import Trip
from backend.app.schemas.trip import (
    InferredField,
    TripDraftCreate,
    TripDraftUpdate,
    TripRequirementsDraft,
    TripRequirementsResponse,
    apply_trip_requirements_patch,
    confirm_trip_requirements,
)


@pytest.fixture
def complete_trip():
    return {
        "origin": "Delhi",
        "destination": "Jaipur",
        "duration_days": 4,
        "travel_dates": {"precision": "month", "year": 2027, "month": 2},
        "travellers": 2,
        "budget": {"amount": "40000.25"},
        "transport": {
            "return_required": True,
            "intercity": {
                "outbound": {"mode": "train", "strength": "required"},
                "return": {"mode": "train"},
            },
            "local_modes": ["walking", "public_transport"],
        },
        "accommodation": {
            "category": "mid_range", "room_type": "private",
            "room_type_strength": "required", "room_count": 1, "stay_nights": 3,
        },
        "existing_bookings": [],
    }


@pytest.fixture
def vehicle_trip(complete_trip):
    complete_trip["transport"]["intercity"] = {
        "outbound": {"mode": "own_car"},
        "return": {"mode": "own_car"},
    }
    complete_trip["transport"]["vehicle"] = {
        "fuel_type": "petrol",
        "mileage_km_per_litre": "15.5",
        "fuel_price_inr_per_litre": "102.50",
        "use_locally": True,
        "tolls_inr": None,
        "parking_inr": "0.00",
    }
    return complete_trip


@pytest.fixture
def flight_trip(complete_trip):
    booking_id = str(uuid4())
    complete_trip["transport"]["intercity"] = {
        "outbound": {"mode": "flight", "strength": "required"},
        "return": {"mode": "flight"},
    }
    complete_trip["existing_bookings"] = [{
        "id": booking_id,
        "kind": "intercity",
        "label": "Outbound flight",
        "direction": "outbound",
        "mode": "flight",
        "departs_at": "2027-02-14T08:30:00+05:30",
        "arrives_at": "2027-02-14T11:00:00+05:30",
    }]
    complete_trip["confirmed_expenses"] = [{
        "id": str(uuid4()),
        "category": "intercity_transport",
        "component": "outbound_intercity",
        "direction": "outbound",
        "booking_id": booking_id,
        "amount": "11800.25",
        "coverage": "full",
    }]
    return complete_trip


def patch(draft, **changes):
    return apply_trip_requirements_patch(
        draft, TripDraftUpdate.model_validate({"requirements": changes})
    )


def test_destination_only_draft_preserves_unknowns():
    trip = TripDraftCreate.model_validate({"requirements": {"destination": " Jaipur "}})
    assert trip.requirements.destination == "Jaipur"
    assert trip.requirements.origin is None
    assert trip.requirements.travellers is None
    assert trip.requirements.existing_bookings is None
    assert trip.requirements.confirmed_expenses == []


@pytest.mark.parametrize(
    "requirements",
    [{}, {"destination": " "}, {"destination": ["Jaipur", "Goa"]},
     {"destination": "Jaipur", "additional_destinations": ["Goa"]}],
)
def test_draft_requires_one_destination(requirements):
    with pytest.raises(ValidationError):
        TripDraftCreate.model_validate({"requirements": requirements})


@pytest.mark.parametrize("field", [
    "origin", "duration_days", "travel_dates", "travellers", "budget", "transport", "existing_bookings",
])
def test_confirmation_requires_answered_essentials(complete_trip, field):
    complete_trip.pop(field)
    draft = TripRequirementsDraft.model_validate(complete_trip)
    with pytest.raises(ValidationError, match=field):
        confirm_trip_requirements(draft)


def test_confirmation_requires_explicit_return_answer(complete_trip):
    complete_trip["transport"].pop("return_required")
    with pytest.raises(ValidationError, match="return_required"):
        confirm_trip_requirements(TripRequirementsDraft.model_validate(complete_trip))


def test_train_trip_confirms_and_retains_decimal_and_return_alias(complete_trip):
    draft = TripRequirementsDraft.model_validate(complete_trip)
    confirmed = confirm_trip_requirements(draft)
    serialized = confirmed.model_dump(mode="json")
    assert serialized["budget"]["amount"] == "40000.25"
    assert serialized["budget"]["currency"] == "INR"
    assert serialized["travel_dates"] == {"precision": "month", "year": 2027, "month": 2}
    assert serialized["transport"]["intercity"]["return"]["mode"] == "train"
    assert serialized["existing_bookings"] == []


@pytest.mark.parametrize("currency", ["USD", "usd", "inr", None])
def test_new_draft_budget_requires_canonical_inr(complete_trip, currency):
    complete_trip["budget"]["currency"] = currency
    with pytest.raises(ValidationError, match="currency"):
        TripRequirementsDraft.model_validate(complete_trip)


@pytest.mark.parametrize("amount", ["0", "-1", "NaN", "Infinity"])
def test_budget_amount_must_be_positive_and_finite(complete_trip, amount):
    complete_trip["budget"]["amount"] = amount
    with pytest.raises(ValidationError, match="amount"):
        TripRequirementsDraft.model_validate(complete_trip)


@pytest.mark.parametrize("dates", [
    {"precision": "month", "year": 2027, "month": 13},
    {"precision": "month", "year": 2027, "month": 2, "start_date": "2027-02-01"},
    {"precision": "window", "earliest_start": "2027-02-19", "latest_start": "2027-02-12"},
    {"precision": "window", "earliest_start": "2027-02-19"},
    {"precision": "exact", "start_date": "2027-02-29"},
])
def test_invalid_date_shapes_and_values_are_rejected(complete_trip, dates):
    complete_trip["travel_dates"] = dates
    with pytest.raises(ValidationError, match="travel_dates"):
        TripRequirementsDraft.model_validate(complete_trip)


def test_own_car_requires_vehicle_but_allows_unknown_fuel_cost_inputs(vehicle_trip):
    draft = TripRequirementsDraft.model_validate(vehicle_trip)
    without_vehicle = patch(draft, transport={"vehicle": None})
    with pytest.raises(ValidationError, match="explicit local-use"):
        confirm_trip_requirements(without_vehicle)
    without_local_use = patch(draft, transport={"vehicle": {"use_locally": None}})
    with pytest.raises(ValidationError, match="explicit local-use"):
        confirm_trip_requirements(without_local_use)
    without_prices = patch(draft, transport={
        "vehicle": {"mileage_km_per_litre": None, "fuel_price_inr_per_litre": None}
    })
    assert confirm_trip_requirements(without_prices).transport.vehicle.use_locally is True


def test_vehicle_may_be_used_locally_with_train(complete_trip):
    complete_trip["transport"]["vehicle"] = {"use_locally": True}
    draft = TripRequirementsDraft.model_validate(complete_trip)
    assert confirm_trip_requirements(draft).transport.vehicle.use_locally is True
    with pytest.raises(ValidationError, match="local own-car use"):
        confirm_trip_requirements(patch(draft, transport={"vehicle": {"use_locally": False}}))


@pytest.mark.parametrize("fuel_type", ["cng", "electric", "other"])
def test_non_liquid_fuel_rejects_litre_inputs(vehicle_trip, fuel_type):
    vehicle_trip["transport"]["vehicle"]["fuel_type"] = fuel_type
    with pytest.raises(ValidationError, match="litre-based"):
        TripRequirementsDraft.model_validate(vehicle_trip)


def test_flight_booking_and_group_expense_confirm(flight_trip):
    confirmed = confirm_trip_requirements(TripRequirementsDraft.model_validate(flight_trip))
    assert confirmed.transport.intercity.outbound.mode == "flight"
    assert confirmed.existing_bookings[0].id == confirmed.confirmed_expenses[0].booking_id
    assert confirmed.confirmed_expenses[0].amount == Decimal("11800.25")


@pytest.mark.parametrize(("change", "message"), [
    ({"component": "outbound_flight"}, "component"),
    ({"component": "return_intercity"}, "category and direction"),
    ({"category": "food"}, "category and direction"),
    ({"direction": "return"}, "category and direction"),
    ({"booking_id": str(uuid4())}, "linked booking"),
    ({"amount": "-0.01"}, "amount"),
    ({"amount": "NaN"}, "amount"),
])
def test_expense_scope_amount_and_booking_link(flight_trip, change, message):
    flight_trip["confirmed_expenses"][0].update(change)
    with pytest.raises(ValidationError, match=message):
        TripRequirementsDraft.model_validate(flight_trip)


def test_rejects_duplicate_expense_components_even_with_distinct_ids(flight_trip):
    original = flight_trip["confirmed_expenses"][0]
    flight_trip["confirmed_expenses"].append({**original, "id": str(uuid4()), "coverage": "partial"})
    with pytest.raises(ValidationError, match="one confirmed expense per canonical component"):
        TripRequirementsDraft.model_validate(flight_trip)


def test_rejects_duplicate_expense_ids_across_components(flight_trip):
    expense = flight_trip["confirmed_expenses"][0]
    flight_trip["confirmed_expenses"].append({
        "id": expense["id"], "component": "food", "category": "food",
        "coverage": "partial", "amount": "10",
    })
    with pytest.raises(ValidationError, match="expense IDs must be unique"):
        TripRequirementsDraft.model_validate(flight_trip)


def test_zero_expense_is_distinct_from_unknown(flight_trip):
    flight_trip["confirmed_expenses"][0]["amount"] = "0"
    draft = TripRequirementsDraft.model_validate(flight_trip)
    assert draft.confirmed_expenses[0].amount == Decimal(0)
    with pytest.raises(ValidationError, match="amount"):
        patch(draft, confirmed_expenses=[{**flight_trip["confirmed_expenses"][0], "amount": None}])


def test_full_expense_cannot_reference_only_one_of_multiple_component_bookings(flight_trip):
    booking = flight_trip["existing_bookings"][0]
    flight_trip["existing_bookings"].append({**booking, "id": str(uuid4())})
    with pytest.raises(ValidationError, match="multiple bookings"):
        TripRequirementsDraft.model_validate(flight_trip)
    flight_trip["confirmed_expenses"][0]["booking_id"] = None
    assert confirm_trip_requirements(TripRequirementsDraft.model_validate(flight_trip)).confirmed_expenses


@pytest.mark.parametrize(("change", "message"), [
    ({"direction": "return"}, "one-way"),
    ({"mode": "train"}, "required mode"),
    ({"mode": "own_car"}, "bookable"),
    ({"departs_at": "2027-02-14T08:30:00"}, "timezone"),
    ({"arrives_at": "2027-02-14T08:00:00+05:30"}, "after departs_at"),
])
def test_booking_conflicts_and_timezones(flight_trip, change, message):
    flight_trip["confirmed_expenses"] = []
    if change.get("direction") == "return":
        flight_trip["transport"]["return_required"] = False
        flight_trip["transport"]["intercity"].pop("return")
    flight_trip["existing_bookings"][0].update(change)
    with pytest.raises(ValidationError, match=message):
        TripRequirementsDraft.model_validate(flight_trip)


def test_zero_lodging_nights_conflict_with_booking(complete_trip):
    complete_trip["accommodation"] = {"stay_nights": 0}
    complete_trip["existing_bookings"] = [{
        "id": str(uuid4()), "kind": "accommodation", "label": "Booked stay",
    }]
    with pytest.raises(ValidationError, match="zero lodging nights"):
        TripRequirementsDraft.model_validate(complete_trip)


def test_hard_inference_blocks_confirmation_but_soft_inference_does_not(complete_trip):
    draft = TripRequirementsDraft.model_validate(complete_trip)
    with pytest.raises(ValueError, match="unconfirmed requirement inferences: budget"):
        confirm_trip_requirements(draft, (InferredField.BUDGET, InferredField.PREFERENCES))
    assert confirm_trip_requirements(draft, (InferredField.PREFERENCES,))


def test_nested_vehicle_patch_retains_siblings_and_is_non_mutating(vehicle_trip):
    draft = TripRequirementsDraft.model_validate(vehicle_trip)
    updated = patch(draft, transport={"vehicle": {"fuel_price_inr_per_litre": "104.25"}})
    expected = draft.model_dump()
    expected["transport"]["vehicle"]["fuel_price_inr_per_litre"] = Decimal("104.25")
    assert updated.model_dump() == expected
    assert draft.transport.vehicle.fuel_price_inr_per_litre == Decimal("102.50")
    cleared = patch(updated, transport={"vehicle": {"fuel_price_inr_per_litre": None}})
    assert cleared.transport.vehicle.fuel_price_inr_per_litre is None
    assert cleared.transport.vehicle.mileage_km_per_litre == Decimal("15.5")


def test_patch_replaces_lists_and_distinguishes_empty_bookings_from_unknown(complete_trip):
    draft = TripRequirementsDraft.model_validate(complete_trip)
    assert patch(draft) == draft
    assert patch(draft, transport={"vehicle": {}}, travel_dates={}) == draft
    unknown = patch(draft, existing_bookings=None, transport={"local_modes": ["walking"]})
    assert unknown.existing_bookings is None
    assert unknown.transport.local_modes == ["walking"]
    assert patch(unknown, existing_bookings=[]).existing_bookings == []


def test_patch_cannot_leave_an_expense_linked_to_a_removed_booking(flight_trip):
    draft = TripRequirementsDraft.model_validate(flight_trip)
    with pytest.raises(ValidationError, match="linked booking"):
        patch(draft, existing_bookings=[])
    assert patch(draft, existing_bookings=[], confirmed_expenses=[]).existing_bookings == []


def test_switching_date_precision_replaces_old_fields(complete_trip):
    draft = TripRequirementsDraft.model_validate(complete_trip)
    assert patch(draft, travel_dates={"month": 3}).travel_dates.model_dump() == {
        "precision": "month", "year": 2027, "month": 3,
    }
    updated = patch(draft, travel_dates={
        "precision": "window", "earliest_start": "2027-02-12", "latest_start": "2027-02-19",
    })
    assert "year" not in updated.travel_dates.model_dump()
    with pytest.raises(ValidationError, match="start_date"):
        patch(updated, travel_dates={"precision": "exact"})


def test_merged_patch_revalidates_mode_and_return_consistency(complete_trip):
    draft = TripRequirementsDraft.model_validate(complete_trip)
    with pytest.raises(ValidationError, match="one-way"):
        patch(draft, transport={"return_required": False})
    one_way = patch(draft, transport={"return_required": False, "intercity": {"return": None}})
    assert one_way.transport.intercity.outbound == draft.transport.intercity.outbound
    assert one_way.transport.intercity.return_leg is None


@pytest.mark.parametrize("payload", [
    {"status": "confirmed"},
    {"requirements": {"inferred_fields": []}},
    {"requirements": {"destination": None}},
    {"requirements": {"transport": {"vehicle": {"unexpected": 4}}}},
    {"requirements": {"transport": {"vehicle": {"use_locally": "false"}}}},
])
def test_patch_rejects_server_managed_unknown_and_invalid_fields(payload):
    with pytest.raises(ValidationError):
        TripDraftUpdate.model_validate(payload)


def test_legacy_orm_row_keeps_original_currency_budget_destinations_and_date():
    now = datetime.now(UTC)
    row = Trip(
        id=uuid4(), created_at=now, updated_at=now, origin="Delhi", destination="Goa",
        duration_days=5, travellers=2, start_date=None, total_budget=Decimal("200.1234"),
        currency="USD", additional_destinations=["Pune"], travel_preferences=["Museums"],
        hard_constraints=["No overnight buses", {"original": " keep spacing "}],
    )
    adapter = TypeAdapter(TripRequirementsResponse)
    revised = adapter.validate_python({
        "status": "legacy_needs_review",
        "id": row.id,
        "created_at": now,
        "updated_at": now,
        "legacy_requirements": row,
        "review_reasons": ["Budget scope and additional destination need review"],
    })
    legacy = revised.legacy_requirements.model_dump()
    assert legacy["currency"] == "USD"
    assert legacy["total_budget"] == Decimal("200.1234")
    assert legacy["additional_destinations"] == ["Pune"]
    assert legacy["start_date"] is None
    assert legacy["hard_constraints"] == row.hard_constraints


def test_confirmation_rejects_return_departure_before_outbound_arrival(flight_trip):
    flight_trip["existing_bookings"].append({
        "id": str(uuid4()),
        "kind": "intercity",
        "label": "Return flight",
        "direction": "return",
        "mode": "flight",
        "departs_at": "2027-02-14T05:15:00+00:00",
    })
    draft = TripRequirementsDraft.model_validate(flight_trip)
    with pytest.raises(ValidationError, match="return departure cannot precede outbound arrival"):
        confirm_trip_requirements(draft)


def test_response_variants_distinguish_incomplete_and_confirmed_requirements(complete_trip):
    adapter = TypeAdapter(TripRequirementsResponse)
    now = datetime.now(UTC)
    common = {"id": uuid4(), "created_at": now, "updated_at": now}
    draft = adapter.validate_python({
        **common, "status": "draft", "requirements": {"destination": "Jaipur"},
        "inferred_fields": ["destination"],
    })
    assert draft.requirements.travellers is None
    assert draft.inferred_fields == [InferredField.DESTINATION]
    confirmed = adapter.validate_python({
        **common, "status": "confirmed", "requirements": complete_trip,
    })
    assert confirmed.requirements.travellers == 2
    with pytest.raises(ValidationError, match="origin"):
        adapter.validate_python({
            **common, "status": "confirmed", "requirements": {"destination": "Jaipur"},
        })
