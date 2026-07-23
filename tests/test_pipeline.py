from app.core.exceptions import LLMCallError, MalformedExtractionError
from app.models.schemas import ExtractedClaim
from app.services.extraction import FakeClaimAnalyzer
from app.services.pipeline import run_pipeline

SAMPLE_VIN = "1G1FY6S00N0000123"  # real checksum is invalid -- see test_vin_validator.py


def _extracted(**overrides) -> ExtractedClaim:
    defaults = dict(
        vin=SAMPLE_VIN, year=2022, make="Chevrolet", model="Bolt EV", mileage=12340,
        repair_description="Replaced high-voltage battery module", part_number="24299461",
        labor_hours=4.2, vin_valid=True, vin_issues=[],
        eligible=True, reason="Vehicle within Voltec warranty: 8yr/100k miles", warranty_type="Voltec",
    )
    defaults.update(overrides)
    return ExtractedClaim(**defaults)


def test_happy_path_runs_extract_and_validate_vin():
    result = run_pipeline("some ro text", FakeClaimAnalyzer(result=_extracted()), "claim-1")

    assert result["extracted"].vin == SAMPLE_VIN
    assert result["vin_valid"] is False  # sample VIN's real checksum is invalid
    assert result["missing_fields"] == []
    assert result["extracted"].eligible is True
    assert result["extracted"].warranty_type == "Voltec"
    assert "llm_call_error" not in result
    assert "malformed_error" not in result


def test_malformed_extraction_stops_before_validate_vin():
    analyzer = FakeClaimAnalyzer(error=MalformedExtractionError("could not parse"))
    result = run_pipeline("garbage", analyzer, "claim-2")

    assert result["malformed_error"] == "could not parse"
    assert "extracted" not in result
    assert "vin_valid" not in result


def test_llm_call_error_stops_before_validate_vin():
    analyzer = FakeClaimAnalyzer(error=LLMCallError("upstream timeout"))
    result = run_pipeline("whatever", analyzer, "claim-3")

    assert result["llm_call_error"] == "upstream timeout"
    assert "extracted" not in result


def test_missing_required_field_adds_warning():
    analyzer = FakeClaimAnalyzer(result=_extracted(
        vin=None, part_number=None, eligible=None, reason=None, warranty_type=None,
    ))
    result = run_pipeline("no vin here", analyzer, "claim-4")

    assert result["missing_fields"] == ["vin", "part_number"]
    assert result["extracted"].eligible is None
    assert any("Skipped coverage check" in w for w in result["extraction_warnings"])


def test_bad_check_digit_vin_reports_invalid_with_specific_issue():
    result = run_pipeline("some ro text", FakeClaimAnalyzer(result=_extracted()), "claim-5")

    assert result["vin_valid"] is False
    assert any("Check digit (position 9)" in issue for issue in result["vin_issues"])


def test_coverage_null_eligibility_passes_through_unchanged():
    """The pipeline doesn't re-derive coverage -- it just carries through whatever the
    analyzer's agentic loop already resolved (tested directly in test_extraction.py)."""
    analyzer = FakeClaimAnalyzer(result=_extracted(
        make="Zorpmobile", model="Xyz",
        eligible=None, reason="Unknown make/model combination: 'Zorpmobile' 'Xyz'", warranty_type=None,
    ))
    result = run_pipeline("weird make", analyzer, "claim-6")

    assert result["extracted"].eligible is None
    assert "Unknown make/model" in result["extracted"].reason
