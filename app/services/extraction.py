"""LLM-backed extraction of structured claim data from raw RO text, with warranty coverage
determined via a genuine agentic tool-use loop within the same conversation.

`ClaimAnalyzer` is the swappable interface: `AnthropicClaimAnalyzer.extract_and_find_coverage`
runs a single continuous conversation, turn by turn:
  1. First turn: the model is asked to extract fields (Claude's structured-output feature,
     `output_config.format`) and is given the `check_warranty_coverage` tool. If -- and only
     if -- vin/make/model/year/mileage/part_number were all confidently extracted, the model is
     expected to call that tool with those values instead of answering immediately.
  2. If the model calls the tool, the app executes the REAL `check_warranty_coverage()` function
     against the model's proposed arguments (never trusting a model-invented result) and sends
     the real result back as a `tool_result`, continuing the conversation.
  3. The model then produces its final structured-output extraction answer in a follow-up turn.
     The app -- not the model -- attaches the real coverage result (computed in step 2) to that
     final ExtractedClaim before returning it, so eligible/reason/warranty_type are always
     exactly what check_warranty_coverage() returned, with zero reliance on the model correctly
     transcribing a value back into its own JSON.
This is a real (bounded) agentic loop -- the model can keep calling tools, up to a small
iteration cap -- not two independent, unrelated LLM calls. `FakeClaimAnalyzer` is a deterministic
stand-in for tests and offline dev.
"""

import json
import logging
from typing import Optional, Protocol

import anthropic
from pydantic import ValidationError

from app.core.exceptions import LLMCallError, MalformedExtractionError
from app.models.schemas import ExtractedClaim
from app.services.coverage import COVERAGE_TOOL_NAME, COVERAGE_TOOL_SCHEMA, CoverageResult, get_coverage

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-4-8"
MAX_LOOP_ITERATIONS = 3

_EXTRACTED_CLAIM_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "vin": {"type": ["string", "null"], "description": "The 17-character VIN, if present."},
        "year": {"type": ["integer", "null"], "description": "Model year of the vehicle."},
        "make": {"type": ["string", "null"], "description": "Vehicle make, e.g. Chevrolet."},
        "model": {"type": ["string", "null"], "description": "Vehicle model, e.g. Bolt EV."},
        "mileage": {"type": ["integer", "null"], "description": "Odometer mileage."},
        "repair_description": {
            "type": ["string", "null"],
            "description": "Description of the repair performed.",
        },
        "part_number": {"type": ["string", "null"], "description": "Part number used in the repair."},
        "labor_hours": {"type": ["number", "null"], "description": "Labor hours billed."},
        "vin_valid": {
            "type": "boolean",
            "description": (
                "Your independent assessment of VIN validity based on WMI plausibility, "
                "the model-year character (position 10) vs. the stated year, and the "
                "check digit (position 9) recomputed by you."
            ),
        },
        "vin_issues": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Specific mismatches found (e.g. 'Check digit (position 9) does not match "
                "calculated value'). Empty if no issues found."
            ),
        },
    },
    "required": [
        "vin", "year", "make", "model", "mileage", "repair_description",
        "part_number", "labor_hours", "vin_valid", "vin_issues",
    ],
    "additionalProperties": False,
}

_SYSTEM_PROMPT = f"""You are a meticulous automotive warranty-claims analyst. Given the unstructured \
text of a repair order (RO), extract structured claim data and independently validate the \
vehicle's VIN.

Extract: vin, year, make, model, mileage, repair_description, part_number, labor_hours.

Independently assess VIN validity:
- WMI (first 3 characters) plausibility against the stated make.
- Model-year character (position 10) consistency with the stated year.
- Check digit (position 9): recompute it yourself using the standard ISO 3779 transliteration
  and weighting, and compare it to the actual character at position 9.
Set vin_valid accordingly and populate vin_issues with specific mismatches (e.g. "Check digit
(position 9) does not match calculated value"), not just the word "invalid". If there are no
issues, vin_issues must be an empty array.

If you cannot confidently extract a field, return null for it -- never fabricate or guess a
plausible-looking value.

Before giving your final answer: if vin, make, model, year, mileage, and part_number were ALL
confidently extracted (none of them null), call the {COVERAGE_TOOL_NAME} tool with those exact
values to determine warranty eligibility. If any of them is null, do not call the tool at all --
just give your final answer directly. The application will attach the coverage result to your
answer itself, so you do not need to report it.

Respond with only the JSON object matching the required schema -- no other text.

Example 1 -- all six coverage fields present, so call the tool:
RO text: "RO# 100 | VIN: 1FTFW1ET1EFA00001 | 2014 Ford F-150 | Mileage: 45,000 | Repair: \
Replaced brake pads | Parts: BP4521 | Labor: 1.5 hrs"
Since vin, make, model, year, mileage, and part_number are all known, call {COVERAGE_TOOL_NAME}
with: {{"vin": "1FTFW1ET1EFA00001", "make": "Ford", "model": "F-150", "year": 2014, \
"mileage": 45000, "part_number": "BP4521"}}
Then, once you have that result, give your final answer: {{"vin": "1FTFW1ET1EFA00001", \
"year": 2014, "make": "Ford", "model": "F-150", "mileage": 45000, \
"repair_description": "Replaced brake pads", "part_number": "BP4521", "labor_hours": 1.5, \
"vin_valid": true, "vin_issues": []}}

Example 2 -- no VIN in the text, so do NOT call the tool:
RO text: "RO# 200 | 2020 Honda Civic | Mileage: 22,000 | Repair: Replaced air filter | \
Parts: AF200 | Labor: 0.3 hrs"
vin is null, so skip {COVERAGE_TOOL_NAME} entirely and answer directly: {{"vin": null, \
"year": 2020, "make": "Honda", "model": "Civic", "mileage": 22000, \
"repair_description": "Replaced air filter", "part_number": "AF200", "labor_hours": 0.3, \
"vin_valid": false, "vin_issues": ["VIN not present in RO text"]}}"""


class ClaimAnalyzer(Protocol):
    def extract_and_find_coverage(self, ro_text: str, claim_id: Optional[str] = None) -> ExtractedClaim: ...


class AnthropicClaimAnalyzer:
    """ClaimAnalyzer backed by the real Anthropic API: one conversation, a bounded tool-use loop."""

    def __init__(self, client: Optional[anthropic.Anthropic] = None, model: str = DEFAULT_MODEL) -> None:
        self._client = client or anthropic.Anthropic()
        self._model = model

    def extract_and_find_coverage(self, ro_text: str, claim_id: Optional[str] = None) -> ExtractedClaim:
        messages = [{"role": "user", "content": ro_text}]
        coverage: Optional[CoverageResult] = None
        log_extra = {"claim_id": claim_id}

        for _ in range(MAX_LOOP_ITERATIONS):
            try:
                response = self._client.messages.create(
                    model=self._model,
                    max_tokens=4096,
                    system=_SYSTEM_PROMPT,
                    tools=[COVERAGE_TOOL_SCHEMA],
                    output_config={"format": {"type": "json_schema", "schema": _EXTRACTED_CLAIM_JSON_SCHEMA}},
                    messages=messages,
                )
            except anthropic.AnthropicError as exc:
                logger.error(
                    "Anthropic API call failed: %s", exc,
                    extra={**log_extra, "reason": "llm_call_error"},
                )
                raise LLMCallError(str(exc)) from exc

            if response.stop_reason == "max_tokens":
                logger.warning(
                    "LLM response was truncated at max_tokens before completing",
                    extra={**log_extra, "reason": "max_tokens_truncated"},
                )
                raise MalformedExtractionError("LLM response was truncated before it could finish (max_tokens)")

            tool_use_block = next((b for b in response.content if b.type == "tool_use"), None)

            if tool_use_block is not None:
                try:
                    coverage = get_coverage(claim_id=claim_id, **tool_use_block.input)
                except Exception as exc:
                    # The model's tool-call arguments are untrusted input -- a missing/extra/
                    # wrong-typed key here should degrade gracefully, not crash the request.
                    logger.warning(
                        "Coverage tool call had malformed arguments: %s", exc,
                        extra={**log_extra, "reason": "malformed_tool_arguments"},
                    )
                    raise MalformedExtractionError(f"Coverage tool call had malformed arguments: {exc}") from exc
                messages.append({"role": "assistant", "content": response.content})
                messages.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": tool_use_block.id,
                        "content": json.dumps({
                            "eligible": coverage.eligible,
                            "reason": coverage.reason,
                            "warranty_type": coverage.warranty_type,
                        }),
                    }],
                })
                continue  # loop again for the model's final answer

            text_block = next((b for b in response.content if b.type == "text"), None)
            if text_block is None:
                logger.warning(
                    "LLM response contained no text block and no tool_use",
                    extra={**log_extra, "reason": "no_text_no_tool_use"},
                )
                raise MalformedExtractionError("LLM did not return a text response")

            try:
                data = json.loads(text_block.text)
            except json.JSONDecodeError as exc:
                logger.warning(
                    "LLM output was not valid JSON: %s", exc,
                    extra={**log_extra, "reason": "invalid_json"},
                )
                raise MalformedExtractionError(f"LLM output was not valid JSON: {exc}") from exc

            try:
                extracted = ExtractedClaim(**data)
            except ValidationError as exc:
                logger.warning(
                    "LLM output failed schema validation: %s", exc,
                    extra={**log_extra, "reason": "schema_validation_failed"},
                )
                raise MalformedExtractionError(str(exc)) from exc

            if coverage is not None:
                extracted.eligible = coverage.eligible
                extracted.reason = coverage.reason
                extracted.warranty_type = coverage.warranty_type

            logger.info(
                "Extraction succeeded",
                extra={**log_extra, "vin_valid": extracted.vin_valid, "coverage_computed": coverage is not None},
            )
            return extracted

        logger.error(
            "LLM did not produce a final answer within the tool-use loop",
            extra={**log_extra, "reason": "loop_exhausted", "max_iterations": MAX_LOOP_ITERATIONS},
        )
        raise MalformedExtractionError(
            f"LLM did not produce a final answer within {MAX_LOOP_ITERATIONS} tool-use turns"
        )


class FakeClaimAnalyzer:
    """Deterministic, offline ClaimAnalyzer for tests and dev without an API key.

    Configure with exactly one of `result` (returned on every call) or `error` (raised on every
    call). Set `eligible`/`reason`/`warranty_type` directly on the `result` ExtractedClaim to
    simulate a resolved coverage outcome.
    """

    def __init__(self, result: Optional[ExtractedClaim] = None, error: Optional[Exception] = None) -> None:
        self._result = result
        self._error = error

    def extract_and_find_coverage(self, ro_text: str, claim_id: Optional[str] = None) -> ExtractedClaim:
        if self._error is not None:
            raise self._error
        return self._result if self._result is not None else ExtractedClaim()
