from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class AnalyzeClaimRequest(BaseModel):
    """Request body for POST /analyze-claim."""

    ro_text: str

    @field_validator("ro_text")
    @classmethod
    def ro_text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("ro_text must not be empty or whitespace-only")
        return value


class ExtractedClaim(BaseModel):
    """Structured output target for the LLM extraction call, plus the coverage determination
    attached afterward by application code (not the model -- see extraction.py).

    Extraction fields are nullable so the model can signal "couldn't confidently extract this"
    rather than fabricating a value. `eligible`/`reason`/`warranty_type` stay None whenever the
    model never called the coverage tool (missing required field, or it judged the data
    insufficient); when it does call the tool, these three are set directly from the real
    `check_warranty_coverage()` result -- never from anything the model wrote itself.
    """

    vin: Optional[str] = None
    year: Optional[int] = None
    make: Optional[str] = None
    model: Optional[str] = None
    mileage: Optional[int] = None
    repair_description: Optional[str] = None
    part_number: Optional[str] = None
    labor_hours: Optional[float] = None
    vin_valid: bool = False
    vin_issues: List[str] = Field(default_factory=list)
    eligible: Optional[bool] = None
    reason: Optional[str] = None
    warranty_type: Optional[str] = None


class ClaimResponse(ExtractedClaim):
    """Response body for both POST /analyze-claim and GET /claims/{claim_id}.

    `eligible`/`reason` from ExtractedClaim are excluded from serialization here -- the public
    contract keeps the documented `coverage_eligible`/`coverage_reason` names (REQUIREMENTS.md's
    example response), populated from those same values. `warranty_type` is shared as-is; no
    rename needed.
    """

    claim_id: str
    eligible: Optional[bool] = Field(default=None, exclude=True)
    reason: Optional[str] = Field(default=None, exclude=True)
    coverage_eligible: Optional[bool] = None
    coverage_reason: Optional[str] = None
    extraction_warnings: Optional[List[str]] = Field(default_factory=list)
