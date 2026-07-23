from app.core.exceptions import LLMCallError, MalformedExtractionError
from app.models.schemas import ExtractedClaim
from app.services.extraction import FakeClaimAnalyzer

from .conftest import use_analyzer

SAMPLE_RO_TEXT = (
    "RO# 847291 | VIN: 1G1FY6S00N0000123 | 2022 Chevrolet Bolt EV | Mileage: 12,340 | "
    "Complaint: Battery warning light on, reduced range. | Repair: Replaced high-voltage "
    "battery module. | Parts: 24299461 (Battery Module Assembly) | Labor: 4.2 hrs | "
    "Tech: M. Rodriguez"
)


def _sample_extracted_claim(**overrides) -> ExtractedClaim:
    defaults = dict(
        vin="1G1FY6S00N0000123",
        year=2022,
        make="Chevrolet",
        model="Bolt EV",
        mileage=12340,
        repair_description="Replaced high-voltage battery module",
        part_number="24299461",
        labor_hours=4.2,
        vin_valid=True,
        vin_issues=[],
        eligible=True,
        reason="Vehicle within Voltec warranty: 8yr/100k miles",
        warranty_type="Voltec",
    )
    defaults.update(overrides)
    return ExtractedClaim(**defaults)


def test_analyze_claim_returns_documented_shape(client):
    use_analyzer(FakeClaimAnalyzer(result=_sample_extracted_claim()))

    response = client.post("/analyze-claim", json={"ro_text": SAMPLE_RO_TEXT})

    assert response.status_code == 200
    body = response.json()
    assert body["vin"] == "1G1FY6S00N0000123"
    assert body["year"] == 2022
    assert body["make"] == "Chevrolet"
    assert body["model"] == "Bolt EV"
    assert body["mileage"] == 12340
    assert body["repair_description"] == "Replaced high-voltage battery module"
    assert body["part_number"] == "24299461"
    assert body["labor_hours"] == 4.2
    assert body["coverage_eligible"] is True
    assert body["warranty_type"] == "Voltec"
    assert "claim_id" in body and body["claim_id"]
    assert body["extraction_warnings"] == []
    # internal ExtractedClaim field names must not leak into the public response
    assert "eligible" not in body
    assert "reason" not in body


def test_blank_ro_text_returns_422(client):
    response = client.post("/analyze-claim", json={"ro_text": "   "})
    assert response.status_code == 422


def test_malformed_extraction_returns_200_with_warnings(client):
    use_analyzer(FakeClaimAnalyzer(error=MalformedExtractionError("could not parse tool output")))

    response = client.post("/analyze-claim", json={"ro_text": "garbage garbage garbage"})

    assert response.status_code == 200
    body = response.json()
    assert body["vin"] is None
    assert body["coverage_eligible"] is None
    assert len(body["extraction_warnings"]) == 1
    assert "could not parse tool output" in body["extraction_warnings"][0]


def test_llm_call_error_returns_502(client):
    use_analyzer(FakeClaimAnalyzer(error=LLMCallError("upstream timeout")))

    response = client.post("/analyze-claim", json={"ro_text": SAMPLE_RO_TEXT})

    assert response.status_code == 502
    assert "upstream timeout" in response.json()["detail"]


def test_bad_check_digit_vin_reports_invalid_with_specific_issue(client):
    # SAMPLE_RO_TEXT's VIN has a real invalid checksum (position 9 is '0', computed is 'X').
    use_analyzer(FakeClaimAnalyzer(result=_sample_extracted_claim(vin_valid=True, vin_issues=[])))

    response = client.post("/analyze-claim", json={"ro_text": SAMPLE_RO_TEXT})

    body = response.json()
    assert response.status_code == 200
    assert body["vin_valid"] is False
    assert any("Check digit (position 9)" in issue for issue in body["vin_issues"])


def test_coverage_tool_value_error_surfaces_cleanly(client):
    use_analyzer(FakeClaimAnalyzer(result=_sample_extracted_claim(
        make="Zorpmobile", model="Xyz",
        eligible=None, reason="Unknown make/model combination: 'Zorpmobile' 'Xyz'", warranty_type=None,
    )))

    response = client.post("/analyze-claim", json={"ro_text": SAMPLE_RO_TEXT})

    body = response.json()
    assert response.status_code == 200
    assert body["coverage_eligible"] is None
    assert "Unknown make/model" in body["coverage_reason"]


def test_missing_vin_skips_coverage_and_adds_warning(client):
    use_analyzer(FakeClaimAnalyzer(result=_sample_extracted_claim(
        vin=None, vin_valid=False, vin_issues=[], eligible=None, reason=None, warranty_type=None,
    )))

    response = client.post("/analyze-claim", json={"ro_text": "no vin in this one"})

    body = response.json()
    assert response.status_code == 200
    assert body["vin"] is None
    assert body["coverage_eligible"] is None
    assert body["coverage_reason"] is None
    assert any("Skipped coverage check" in w for w in body["extraction_warnings"])


def test_get_claim_returns_previously_analyzed_claim(client):
    use_analyzer(FakeClaimAnalyzer(result=_sample_extracted_claim()))
    created = client.post("/analyze-claim", json={"ro_text": SAMPLE_RO_TEXT}).json()

    response = client.get(f"/claims/{created['claim_id']}")

    assert response.status_code == 200
    assert response.json()["claim_id"] == created["claim_id"]


def test_get_claim_404_for_unknown_id(client):
    response = client.get("/claims/does-not-exist")
    assert response.status_code == 404
