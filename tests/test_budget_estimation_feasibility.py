from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from feasibility.budget_estimation import Price, Proposals, aggregate, metrics, validate_output


def test_range_metrics_and_point_reference():
    ref = Price(D(100), D(200), "person_day", "reference")
    result = metrics(Price(D(75), D(125), "person_day", "model_approximation"), ref)
    assert result["midpoint_error_pct"].quantize(D(".01")) == D("33.33")
    assert result["reference_coverage_pct"] == 25
    assert result["relative_width"] == D(".5")
    assert result["upper_shortfall"] == 75
    assert metrics(Price(D(30), D(79), "person_day", "model_approximation"), ref)["severe_underestimate"]
    point = Price(D(100), D(100), "person_day", "reference")
    assert metrics(point, point)["reference_coverage_pct"] == 100
    assert metrics(point, point)["relative_width"] is None
    assert metrics(None, ref) is None
    assert metrics(Price(D(100), D(200), "person_ride", "model_approximation"), ref) is None


def test_output_provenance_and_missing_or_incompatible_rows():
    data = {"estimates": [
        {"item": "food", "unit": "person_day", "low": 100, "high": 200, "evidence_id": "1"},
        {"item": "outbound", "unit": "person_ride", "low": 10, "high": 20, "evidence_id": None},
        {"item": "lodging", "unit": "room_night", "low": None, "high": None, "evidence_id": None},
    ]}
    units = {"food": "person_day", "outbound": "person_journey", "lodging": "room_night"}
    evidence = {"1": ("food", "person_day", D(100), D(200), "example.org")}
    accepted, failed = validate_output(Proposals.model_validate(data), units, evidence)
    assert accepted["food"].provenance == "direct_research"
    assert failed == {"outbound": "duplicate_or_incompatible_unit", "lodging": "unavailable"}
    data["estimates"][0]["high"] = 300
    assert validate_output(Proposals.model_validate(data), units, evidence)[1]["food"] == "unsupported_evidence_reference"
    data["estimates"][0]["evidence_id"] = None
    assert validate_output(Proposals.model_validate(data), units, evidence)[0]["food"].provenance == "model_approximation"
    with pytest.raises(ValidationError):
        Proposals.model_validate({"estimates": [{"item": "unrecognised"}]})


def test_aggregate_uses_decimal_and_leaves_unavailable_components_unknown():
    prices = {"lodging": Price(D("199.99"), D("299.99"), "room_night", "model_approximation")}
    assert aggregate(prices, {"lodging": ("room_night", 6), "food": ("person_day", 8)}) == {
        "lodging": [D("1199.94"), D("1799.94")], "food": None,
    }
