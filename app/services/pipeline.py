"""LangGraph orchestration of the analyze-claim pipeline: extract_and_find_coverage -> validate_vin.

Coverage is resolved inside the single agentic conversation loop (see
app/services/extraction.py -- ClaimAnalyzer.extract_and_find_coverage), so there is no separate
check_coverage node here. `validate_vin` still runs deterministically in this app's own code (not
a tool call) and merges with the model's semantic VIN read, same as before.
"""

import logging
from typing import List, TypedDict

from langgraph.graph import END, StateGraph

from app.core.exceptions import LLMCallError, MalformedExtractionError
from app.models.schemas import ExtractedClaim
from app.services.extraction import ClaimAnalyzer
from app.services.vin_validator import merge_vin_validation, validate_vin

logger = logging.getLogger(__name__)

_COVERAGE_REQUIRED_FIELDS = ("vin", "year", "make", "model", "mileage", "part_number")


class PipelineState(TypedDict, total=False):
    ro_text: str
    analyzer: ClaimAnalyzer
    claim_id: str

    extracted: ExtractedClaim
    malformed_error: str
    llm_call_error: str

    vin_valid: bool
    vin_issues: List[str]
    missing_fields: List[str]
    extraction_warnings: List[str]


def _extract_and_find_coverage_node(state: PipelineState) -> dict:
    try:
        extracted = state["analyzer"].extract_and_find_coverage(state["ro_text"], state.get("claim_id"))
    except MalformedExtractionError as exc:
        logger.warning(
            "Extraction returned malformed output", extra={"claim_id": state.get("claim_id")}, exc_info=True
        )
        return {"malformed_error": str(exc)}
    except LLMCallError as exc:
        logger.error("LLM call failed", extra={"claim_id": state.get("claim_id")}, exc_info=True)
        return {"llm_call_error": str(exc)}
    return {"extracted": extracted}


def _route_after_extract(state: PipelineState) -> str:
    if state.get("llm_call_error") or state.get("malformed_error"):
        return "end"
    return "validate_vin"


def _validate_vin_node(state: PipelineState) -> dict:
    extracted = state["extracted"]
    deterministic = validate_vin(extracted.vin, extracted.year)
    vin_valid, vin_issues = merge_vin_validation(extracted.vin_valid, extracted.vin_issues, deterministic)

    missing_fields = [f for f in _COVERAGE_REQUIRED_FIELDS if getattr(extracted, f) is None]
    warnings: List[str] = []
    if missing_fields:
        warnings.append(f"Skipped coverage check: missing extracted field(s) {', '.join(missing_fields)}")

    return {
        "vin_valid": vin_valid,
        "vin_issues": vin_issues,
        "missing_fields": missing_fields,
        "extraction_warnings": warnings,
    }


def _build_pipeline():
    graph = StateGraph(PipelineState)
    graph.add_node("extract_and_find_coverage", _extract_and_find_coverage_node)
    graph.add_node("validate_vin", _validate_vin_node)

    graph.set_entry_point("extract_and_find_coverage")
    graph.add_conditional_edges(
        "extract_and_find_coverage", _route_after_extract, {"validate_vin": "validate_vin", "end": END}
    )
    graph.add_edge("validate_vin", END)

    return graph.compile()


_compiled_pipeline = _build_pipeline()


def run_pipeline(ro_text: str, analyzer: ClaimAnalyzer, claim_id: str) -> PipelineState:
    initial_state: PipelineState = {
        "ro_text": ro_text,
        "analyzer": analyzer,
        "claim_id": claim_id,
        "extraction_warnings": [],
    }
    return _compiled_pipeline.invoke(initial_state)
