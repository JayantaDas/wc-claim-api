# SPEC — "Analyze My Claim" API

## 1. Purpose
Accept unstructured warranty repair-order (RO) text, use an LLM to extract structured claim
data (incl. VIN validation), call a warranty-coverage tool, and return a structured response.

## 2. Scope
- Single FastAPI service.
- One primary endpoint: `POST /analyze-claim`.
- One bonus endpoint: `GET /claims/{claim_id}` (in-memory store).
- LLM calls go through Anthropic API (Claude), via a swappable `ClaimAnalyzer` interface.
- `check_warranty_coverage` is a stubbed tool — deterministic mock, not real logic.

## 3. Non-goals
- No real warranty business logic.
- No auth/authz.
- No persistent DB (in-memory dict is fine unless DynamoDB-local bonus is attempted).

## 4. Architecture (target layout)

```
app/
  main.py                # FastAPI app, route wiring
  api/
    routes.py            # POST /analyze-claim, GET /claims/{id}
  models/
    schemas.py           # Pydantic request/response models
  services/
    extraction.py        # ClaimAnalyzer: one conversation, structured output + tool-use loop
    vin_validator.py      # WMI/check-digit/model-year logic, independent of LLM
    coverage.py            # check_warranty_coverage (stub) + its Anthropic tool schema
    pipeline.py            # LangGraph StateGraph: extract_and_find_coverage -> validate_vin
  store/
    claims_store.py       # in-memory dict-backed store, keyed by claim_id
  core/
    exceptions.py         # custom exception types
    logging_config.py     # structured logging setup
tests/
  test_extraction.py
  test_vin_validator.py
  test_coverage.py
  test_pipeline.py
  test_api.py
README.md
NOTES.md
requirements.txt / pyproject.toml
docker-compose.yml (bonus)
```

**Separation of concerns is graded explicitly** — keep LLM prompting, VIN math, tool
integration, and the FastAPI route bodies in separate modules. Route handlers should be thin:
parse request → call services → assemble response → return.

## 5. Data contracts

### Request — `POST /analyze-claim`
```json
{ "ro_text": "string, required, non-empty" }
```

### Response — `POST /analyze-claim`
```json
{
  "claim_id": "string (server-generated UUID)",
  "vin": "string | null",
  "year": "int | null",
  "make": "string | null",
  "model": "string | null",
  "mileage": "int | null",
  "repair_description": "string | null",
  "part_number": "string | null",
  "labor_hours": "float | null",
  "vin_valid": "boolean",
  "vin_issues": ["string", "..."],
  "coverage_eligible": "boolean | null",
  "coverage_reason": "string | null",
  "warranty_type": "string | null",
  "extraction_warnings": ["string", "..."]
}
```
Nullable fields allow graceful partial failure (see §7) rather than a hard 500.

### Response — `GET /claims/{claim_id}`
Same shape as above, or 404 if not found.

## 6. LLM extraction contract
- Input: raw `ro_text`.
- Output: strict JSON matching a Pydantic `ExtractedClaim` schema — via Claude's **structured
  output** feature (`output_config.format`, a JSON Schema), explicitly parsed (`json.loads`) and
  validated (`ExtractedClaim(**data)`) in code. Structured output and the coverage tool (§6a) are
  both used in the *same* conversation (see §6a) — earlier in development they were split into
  two sequential LLM calls on the assumption that a forced tool call and `output_config.format`
  couldn't coexist in one request; a later live-API test showed that assumption only held when
  the tool was *forced*. With the tool merely declared (model decides whether to call it), both
  work fine together, so the two were consolidated back into one conversation.
- Prompt must instruct the model to:
  - Extract vin, year, make, model, mileage, repair_description, part_number, labor_hours.
  - Independently reason about VIN validity: WMI plausibility, model-year character (pos 10)
    vs. stated year, check digit (pos 9) recomputed — set `vin_valid` and populate
    `vin_issues` with specific mismatches (not just "invalid").
  - Return `null` for any field it cannot confidently extract — never fabricate.
- The VIN check-digit math should ALSO be computed deterministically in
  `services/vin_validator.py` (standard ISO 3779 weighting/transliteration), and merged with
  the LLM's semantic assessment. Treat the deterministic check as ground truth for the
  checksum; treat the LLM's output as ground truth for semantic make/model/year plausibility.
  This hybrid is a design decision worth calling out in NOTES.md.

## 6a. Coverage tool-call contract
- `check_warranty_coverage` is invoked via Claude **tool-use**, declared (not forced) alongside
  `output_config.format` in the **same conversation** as extraction — a single bounded
  (max 3-turn) agentic loop in `ClaimAnalyzer.extract_and_find_coverage`, not a separate LLM call
  and not called directly from route code. The prompt instructs the model to call the tool only
  when vin/make/model/year/mileage/part_number were all confidently extracted (none null); if any
  is null, the model skips the tool and answers directly.
- If the model calls the tool, the application executes the real (stub) `check_warranty_coverage`
  function client-side against the model's tool-call arguments — the standard Anthropic tool-use
  pattern (model decides/formats the call, application executes it) — and sends the real result
  back as a `tool_result`, so the model's next turn can produce its final structured-output
  answer. The function's actual return value, not any model commentary, is what the API returns:
  the application attaches `eligible`/`reason`/`warranty_type` onto the parsed `ExtractedClaim` in
  code, never trusting the model to transcribe them itself.
- `ClaimAnalyzer` is the swappable interface (mirroring the old `LLMExtractor`):
  `AnthropicClaimAnalyzer` runs the real loop against the Anthropic API; `FakeClaimAnalyzer`
  returns a canned `ExtractedClaim` (with coverage fields pre-set as needed) or raises, no LLM
  involved, for tests/offline dev.
- If the LLM call itself fails (network/timeout/API error), that's an `LLMCallError` → 502, same
  as a plain extraction failure. If the model's tool-call arguments are malformed (missing/wrong
  type) or the response is truncated at `max_tokens` before finishing, that's a
  `MalformedExtractionError` → 200 with warnings (§7) rather than a crash. Coverage tool
  `ValueError`s (bad VIN/make/model) still degrade to null eligibility + a reason string, same as
  before.

## 7. Error handling (explicitly graded)
| Failure | Behavior |
|---|---|
| LLM returns non-JSON / malformed JSON | Catch, log, return response with extraction fields null, `extraction_warnings` populated, HTTP 200 (partial success) — not a 500. |
| LLM call raises (timeout, API error) | Catch, log, return HTTP 502 with a clear error body. |
| Required field missing after extraction (e.g. no VIN at all) | Still return 200 with nulls + warning; do NOT call the coverage tool. |
| `check_warranty_coverage` raises `ValueError` (bad VIN/make/model) | Catch, set `coverage_eligible: null`, `coverage_reason` = translated message, HTTP 200. |
| Empty/whitespace `ro_text` in request | HTTP 422 via Pydantic validation. |

Rule of thumb: **client input problems and downstream tool problems should not crash the
request** — degrade to null fields + warnings wherever possible. Only genuine server errors
(unhandled exceptions) should 500.

## 8. Acceptance criteria
- [ ] `POST /analyze-claim` with the sample RO from the PDF returns the documented example
      response shape (values may differ slightly by LLM run, but all fields populated).
- [ ] Malformed/garbage `ro_text` does not crash the service; returns 200 with warnings.
- [ ] VIN with a deliberately wrong check digit returns `vin_valid: false` with a specific
      issue string.
- [ ] `check_warranty_coverage` stub raising `ValueError` is caught and surfaced cleanly.
- [ ] `GET /claims/{claim_id}` returns a previously analyzed claim; 404 for unknown id.
- [ ] Unit tests cover: successful extraction, malformed LLM output, invalid VIN, tool
      exception path.
- [ ] README explains setup/run; NOTES.md explains AI tool usage per submission instructions.

## 9. Out-of-scope stretch (only after core is done and tested)
LangGraph pipeline refactor, MCP refactor, Docker, DynamoDB-local — attempt only if time
remains after the checklist in §8 is fully green.
