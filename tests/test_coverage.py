import pytest

from app.services.coverage import (
    COVERAGE_TOOL_NAME,
    COVERAGE_TOOL_SCHEMA,
    CoverageResult,
    check_warranty_coverage,
    get_coverage,
)

VIN = "1G1FY6S00N0000123"


def test_ev_model_is_eligible_under_voltec():
    result = check_warranty_coverage(VIN, "Chevrolet", "Bolt EV", 2022, 12340, "24299461")
    assert result["eligible"] is True
    assert result["warranty_type"] == "Voltec"
    assert "Voltec" in result["reason"]


def test_non_ev_mainstream_make_is_powertrain():
    result = check_warranty_coverage(VIN, "Chevrolet", "Malibu", 2022, 12340, "123")
    assert result["warranty_type"] == "Powertrain"


def test_other_make_is_bumper_to_bumper():
    result = check_warranty_coverage(VIN, "Volvo", "S60", 2024, 5000, "123")
    assert result["warranty_type"] == "Bumper-to-Bumper"


def test_old_high_mileage_vehicle_is_ineligible():
    result = check_warranty_coverage(VIN, "Toyota", "Camry", 2010, 150000, "123")
    assert result["eligible"] is False
    assert "exceeds" in result["reason"]


def test_invalid_vin_format_raises_value_error():
    with pytest.raises(ValueError):
        check_warranty_coverage("BADVIN", "Chevrolet", "Bolt EV", 2022, 100, "123")


def test_unknown_make_raises_value_error():
    with pytest.raises(ValueError):
        check_warranty_coverage(VIN, "Zorpmobile", "Xyz", 2022, 100, "123")


def test_get_coverage_passes_through_success():
    result = get_coverage(VIN, "Chevrolet", "Bolt EV", 2022, 12340, "24299461")
    assert isinstance(result, CoverageResult)
    assert result.eligible is True
    assert result.warranty_type == "Voltec"


def test_get_coverage_translates_bad_vin_value_error():
    result = get_coverage("BADVIN", "Chevrolet", "Bolt EV", 2022, 100, "123")
    assert result.eligible is None
    assert result.warranty_type is None
    assert "Invalid VIN format" in result.reason


def test_get_coverage_translates_unknown_make_value_error():
    result = get_coverage(VIN, "Zorpmobile", "Xyz", 2022, 100, "123")
    assert result.eligible is None
    assert "Unknown make/model" in result.reason


def test_coverage_tool_schema_matches_real_function_signature():
    """The tool schema declared here is what extraction.py's agentic loop hands to Claude
    alongside the extraction task -- keep it in sync with the real function signature."""
    assert COVERAGE_TOOL_SCHEMA["name"] == COVERAGE_TOOL_NAME == "check_warranty_coverage"
    props = COVERAGE_TOOL_SCHEMA["input_schema"]["properties"]
    assert set(props.keys()) == {"vin", "make", "model", "year", "mileage", "part_number"}
    assert set(COVERAGE_TOOL_SCHEMA["input_schema"]["required"]) == set(props.keys())
