# Architecture

This document is the single place to understand *how* the "Analyze My Claim" API is built and
*why* it's built that way. For setup/run instructions see `README.md`; for the original brief and
the design doc written against it, see `REQUIREMENTS.md` / `SPEC.md`.

## Request flow

```
POST /analyze-claim
      |
      v
app/api/routes.py            -- thin: parse request, call the pipeline, translate result -> HTTP
      |
      v
app/services/pipeline.py     -- LangGraph StateGraph, 2 nodes:
      |
      |  [extract_and_find_coverage] ----(malformed / LLM call error)----> END
      |         |
      |         v
      |  [validate_vin] -----------------------------------------------> END
      |
      v
ClaimResponse (or 502 / 200-with-warnings, per SPEC.md §7)
```

`extract_and_find_coverage` (the first node) delegates to `app/services/extraction.py`'s
`ClaimAnalyzer`, which is where the single LLM conversation happens (see below). `validate_vin`
(the second node) is pure Python -- no LLM call -- and merges the model's semantic VIN read with
a deterministic ISO 3779 checksum computed in `app/services/vin_validator.py`.

`GET /claims/{claim_id}` bypasses the pipeline entirely -- it's a plain lookup against
`app/store/claims_store.py`, an in-memory dict-backed store.

## Module responsibilities

| Layer | File | Responsibility |
|---|---|---|
| API layer | `app/api/routes.py` | Parse request, call `run_pipeline()`, translate the result into HTTP status + `ClaimResponse`. No LLM calls, no business logic. |
| Orchestration | `app/services/pipeline.py` | LangGraph `StateGraph` sequencing `extract_and_find_coverage -> validate_vin`. Owns *when* things happen. |
| LLM interaction | `app/services/extraction.py` | The only place `anthropic.Anthropic()` is called. Owns the prompt, the bounded tool-use loop, response parsing/validation. |
| Tool integration | `app/services/coverage.py` | The real `check_warranty_coverage()` stub + its Anthropic tool schema. No LLM calls here -- pure deterministic logic, invoked by `extraction.py`. |
| Deterministic domain logic | `app/services/vin_validator.py` | ISO 3779 checksum math and model-year decode, fully independent of the LLM. |
| Error handling | `app/core/exceptions.py` | Typed exceptions (`MalformedExtractionError`, `LLMCallError`) raised at the source, caught and translated at each layer boundary. |
| Data contracts | `app/models/schemas.py` | Pydantic request/response models. No logic. |
| Persistence | `app/store/claims_store.py` | In-memory store behind a class, dependency-injected so tests can use isolated instances. |
| Cross-cutting | `app/core/logging_config.py` | Structured (JSON) logging setup. |

Each layer talks to the next through a typed interface (`ClaimAnalyzer` protocol, `PipelineState`,
`ClaimResponse`) rather than reaching into another layer's internals.

## LLM integration design

### One conversation, two distinct patterns

A single Claude conversation (in `AnthropicClaimAnalyzer.extract_and_find_coverage`) drives both
extraction and coverage, but the two use **deliberately different mechanisms**:

- **Extraction** uses Claude's **structured-output** feature (`output_config.format`, a JSON
  Schema) -- no tool call. The model replies with a plain-text JSON block that the app explicitly
  parses (`json.loads`) and validates (`ExtractedClaim(**data)`).
- **Coverage** uses **tool-use**: the `check_warranty_coverage` tool (schema defined in
  `coverage.py`) is declared alongside the extraction schema. If -- and only if -- the model
  confidently extracted all six fields the tool needs (vin, make, model, year, mileage,
  part_number), it's expected to call the tool instead of answering immediately.

This split is not arbitrary -- it's the result of a live experiment. Declaring a tool *and*
setting `output_config.format` in the same request and letting the model choose showed the model
treats the two as **mutually exclusive per turn**: across repeated runs, it either answered with
schema-conforming text and silently skipped the tool, or called the tool and produced no
structured text at all -- never both in one response. So getting one call to reliably do
"extract, and also propose a tool call" requires a real multi-turn loop, not a single request.

### The loop

```
messages = [user: ro_text]
loop (bounded, MAX_LOOP_ITERATIONS = 3):
    call Claude with: system prompt, tools=[check_warranty_coverage schema],
                       output_config.format=<extraction JSON schema>, messages
    if stop_reason == "max_tokens":
        raise MalformedExtractionError   # truncated before finishing
    if response has a tool_use block:
        coverage = get_coverage(**tool_use.input)      # execute the REAL stub function
        append assistant turn + tool_result(coverage) to messages
        continue                                        # loop again for the final answer
    else:
        parse the text block as JSON -> ExtractedClaim
        if coverage was computed above:
            attach coverage.eligible / .reason / .warranty_type onto ExtractedClaim
        return ExtractedClaim
raise MalformedExtractionError   # loop exhausted without a final answer
```

Concretely, for a repair order with a complete VIN/make/model/year/mileage/part_number, this is
two Claude calls (turn 1 calls the tool, turn 2 gives the final extraction JSON); for one with
missing coverage-relevant fields, it's one call (the model answers directly, per the prompt's
"if any of them is null, do not call the tool at all" instruction).

### Why the app computes coverage, not the model

When `tool_use_block` appears, the app calls `get_coverage()` -- the real, deterministic
`check_warranty_coverage()` stub -- using the model's *proposed* arguments, and sends that real
result back as the `tool_result`. This is the only place the actual coverage computation happens;
the model cannot execute the function itself, it only decides *whether* and *with what
arguments* to call it.

The app attaches that real `CoverageResult` onto the parsed `ExtractedClaim` directly, in code,
after the model's final answer comes back -- the model is never asked to restate
`eligible`/`reason`/`warranty_type` itself. `_EXTRACTED_CLAIM_JSON_SCHEMA` (the model-facing
schema) only has the 10 extraction fields; those three exist on the `ExtractedClaim` Pydantic
model purely for the app's own use. This guarantees the API response is always exactly what
`check_warranty_coverage()` computed, with no dependence on the model correctly transcribing it.

### VIN validation is deliberately *not* a tool call

Unlike coverage, VIN validity is never delegated to the model via tool-use. The model still
reasons about VIN plausibility semantically (WMI vs. stated make, its own read of the check
digit) as part of its normal extraction output (`vin_valid`/`vin_issues` fields) -- but the
*authoritative* checksum and model-year-character checks are computed deterministically in
`vin_validator.py`, entirely independent of the LLM, and merged with the model's semantic read in
`pipeline.py`'s `validate_vin` node:

- **Deterministic result** (`validate_vin()`) is ground truth for the checksum (ISO 3779, position
  9) and the model-year character (position 10).
- **Model's semantic read** is kept for anything else (WMI/make/model plausibility).
- **`merge_vin_validation()`** combines both, de-duplicating overlapping issue text, with the
  invariant that `vin_valid` is always exactly "no issues found" from either source.

## Data contracts: internal vs. public schema

`ExtractedClaim` (internal, LLM-facing extraction target) and `ClaimResponse` (public API
contract) are related but intentionally diverge on naming:

- `ExtractedClaim` has `eligible` / `reason` / `warranty_type`.
- `ClaimResponse(ExtractedClaim)` redeclares `eligible` and `reason` with `Field(exclude=True)` --
  present as real attributes (so `routes.py` can still read them off an `ExtractedClaim`-typed
  object) but excluded from JSON serialization -- and separately declares the public
  `coverage_eligible` / `coverage_reason` fields, populated from those same values in
  `routes.py`. `warranty_type` is shared as-is since there's no naming collision.

This keeps the public response shape stable (matching REQUIREMENTS.md's documented example:
`coverage_eligible`, `coverage_reason`) independent of how the internal extraction model is
structured.

## Error handling (SPEC.md §7)

| Failure | Behavior |
|---|---|
| Empty/whitespace `ro_text` | HTTP 422 via Pydantic validation (`AnalyzeClaimRequest`). |
| LLM call raises (timeout, API error, overloaded) | Caught as `LLMCallError` in `extraction.py`, HTTP 502 with a clear error body. |
| LLM output truncated (`stop_reason == "max_tokens"`) | Raised explicitly as `MalformedExtractionError` (distinct message) rather than falling through to a confusing "no content" error. |
| LLM returns non-JSON / schema-invalid JSON / no text and no tool_use | Caught as `MalformedExtractionError`; response has all extraction fields null, `extraction_warnings` populated, HTTP 200 (partial success), not a 500. |
| Required field missing after extraction (e.g. no VIN) | 200 with nulls + a warning; the coverage tool is not called at all (checked in `validate_vin` node via `missing_fields`). |
| `check_warranty_coverage` raises `ValueError` (bad VIN/make/model) | Caught in `get_coverage()`, translated to `eligible=None` + a reason string, HTTP 200. |
| Model's tool-call arguments are missing/wrong-typed | Caught around `get_coverage(**tool_use_block.input)`, raised as `MalformedExtractionError` instead of a raw `TypeError`/500. |
| Agentic loop never produces a final answer within `MAX_LOOP_ITERATIONS` | `MalformedExtractionError` -- a safety net against a runaway tool-calling loop. |

Rule of thumb: client input problems and downstream tool problems degrade to null fields +
warnings, never a crash. Only a genuine LLM *call* failure is a 502; only truly malformed/unusable
LLM output is `MalformedExtractionError`.

## Structured logging

Every log line is JSON (`app/core/logging_config.py`'s `JsonFormatter`) and `claim_id` is threaded
from `routes.py` (where it's generated) through `pipeline.py` and into
`ClaimAnalyzer.extract_and_find_coverage(ro_text, claim_id)` and `get_coverage(..., claim_id=...)`,
so every log line for a given request -- across all four modules -- can be correlated by
`claim_id` alone. Failure logs also carry a structured `reason` code (e.g. `invalid_json`,
`schema_validation_failed`, `max_tokens_truncated`, `malformed_tool_arguments`, `loop_exhausted`,
`llm_call_error`) instead of only free-text inside the exception message, so a production
dashboard/alert can filter or count by failure type without parsing tracebacks. `routes.py` logs
the request's arrival and its final outcome (200 success, 200-with-warnings, 502, or 404), tying
the internal failure to the actual client-visible response.

## Testing strategy

- `tests/test_vin_validator.py` -- pure deterministic checksum/year-char logic, no mocking needed.
- `tests/test_coverage.py` -- the real stub function's business rules, plus the tool schema's
  shape (kept in sync with the function signature by a dedicated test).
- `tests/test_extraction.py` -- `AnthropicClaimAnalyzer`'s loop against a mocked `anthropic.Client`
  (multi-turn responses via `side_effect`), covering: two-turn tool-call path, single-turn skip
  path, `ValueError` translation, malformed output, `max_tokens` truncation, API errors, and loop
  exhaustion. Also a `FakeClaimAnalyzer` for use everywhere else.
- `tests/test_pipeline.py` -- the `StateGraph` itself, using `FakeClaimAnalyzer` so no network
  call is ever made; verifies routing (malformed/LLM-error short-circuit, missing-field warning).
- `tests/test_api.py` -- full HTTP request/response via `TestClient`, with `FakeClaimAnalyzer`
  dependency-injected in place of the real Anthropic-backed one.

All 51 tests run fully offline. The real `AnthropicClaimAnalyzer` path is exercised only via
manual live smoke-testing against the actual API (see `README.md`), not in the automated suite.

## Docker

`Dockerfile` (python:3.11-slim) installs `requirements.txt` then copies `app/`; `docker-compose.yml`
builds it, maps port 8000, and passes `.env` through for `ANTHROPIC_API_KEY`. Validated (in the
absence of a local Docker install) by installing `requirements.txt` fresh into an isolated venv,
copying only `app/` into an isolated directory, and running the exact `uvicorn app.main:app`
command the container's `CMD` uses -- confirmed a clean import and successful request handling
with zero dependency drift from the dev environment.

## Known limitations / open items

- **Occasional `max_tokens` truncation.** Combining `tools` + `output_config.format` can need more
  headroom than either alone; `max_tokens` is set to 4096 and `stop_reason == "max_tokens"` is
  handled explicitly (`MalformedExtractionError`), but truncation can still recur under heavier
  model reasoning. Next lever if it becomes frequent: raise `max_tokens` further or tighten the
  prompt.
- **Model tool-call consistency.** The model doesn't call `check_warranty_coverage` with perfect
  consistency even when all required fields are present. This degrades gracefully (coverage is
  left null, no crash), but means coverage results aren't 100% deterministic from the outside --
  only the *computation* is deterministic once the tool is actually called.
