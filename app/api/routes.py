"""POST /analyze-claim and GET /claims/{claim_id}.

Route handlers stay thin: parse request -> call services -> assemble response -> return.
All the error-handling behavior here implements the table in SPEC.md §7. Orchestration of the
extract_and_find_coverage -> validate_vin sequence lives in app/services/pipeline.py (LangGraph).
"""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException

from app.models.schemas import AnalyzeClaimRequest, ClaimResponse
from app.services.extraction import AnthropicClaimAnalyzer, ClaimAnalyzer
from app.services.pipeline import run_pipeline
from app.store.claims_store import InMemoryClaimsStore, claims_store

logger = logging.getLogger(__name__)

router = APIRouter()

_default_analyzer: ClaimAnalyzer = AnthropicClaimAnalyzer()


def get_claim_analyzer() -> ClaimAnalyzer:
    return _default_analyzer


def get_claims_store() -> InMemoryClaimsStore:
    return claims_store


@router.post("/analyze-claim", response_model=ClaimResponse)
def analyze_claim(
    request: AnalyzeClaimRequest,
    analyzer: ClaimAnalyzer = Depends(get_claim_analyzer),
    store: InMemoryClaimsStore = Depends(get_claims_store),
) -> ClaimResponse:
    claim_id = str(uuid.uuid4())
    logger.info("Received analyze-claim request", extra={"claim_id": claim_id})
    result = run_pipeline(request.ro_text, analyzer, claim_id)

    if result.get("llm_call_error"):
        logger.error(
            "analyze-claim returning 502",
            extra={"claim_id": claim_id, "reason": result["llm_call_error"]},
        )
        raise HTTPException(status_code=502, detail=f"LLM call failed: {result['llm_call_error']}")

    if result.get("malformed_error"):
        logger.warning(
            "analyze-claim returning 200 with extraction warnings",
            extra={"claim_id": claim_id, "reason": result["malformed_error"]},
        )
        claim = ClaimResponse(
            claim_id=claim_id,
            extraction_warnings=[f"Extraction failed: {result['malformed_error']}"],
        )
        store.save(claim)
        return claim

    extracted = result["extracted"]

    claim = ClaimResponse(
        claim_id=claim_id,
        vin=extracted.vin,
        year=extracted.year,
        make=extracted.make,
        model=extracted.model,
        mileage=extracted.mileage,
        repair_description=extracted.repair_description,
        part_number=extracted.part_number,
        labor_hours=extracted.labor_hours,
        vin_valid=result["vin_valid"],
        vin_issues=result["vin_issues"],
        coverage_eligible=extracted.eligible,
        coverage_reason=extracted.reason,
        warranty_type=extracted.warranty_type,
        extraction_warnings=result.get("extraction_warnings", []),
    )
    store.save(claim)
    logger.info(
        "analyze-claim completed",
        extra={
            "claim_id": claim_id,
            "vin_valid": claim.vin_valid,
            "coverage_eligible": claim.coverage_eligible,
        },
    )
    return claim


@router.get("/claims/{claim_id}", response_model=ClaimResponse)
def get_claim(
    claim_id: str,
    store: InMemoryClaimsStore = Depends(get_claims_store),
) -> ClaimResponse:
    claim = store.get(claim_id)
    if claim is None:
        logger.warning("Claim not found", extra={"claim_id": claim_id})
        raise HTTPException(status_code=404, detail="Claim not found")
    return claim
