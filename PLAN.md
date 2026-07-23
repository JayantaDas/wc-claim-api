# Execution Plan — "Analyze My Claim" API

## Context
This is the WarrCloud AI take-home challenge (`REQUIREMENTS.md`). `SPEC.md` already contains a
detailed design (architecture, data contracts, error-handling table, acceptance criteria) written
against those requirements — it effectively *is* the design doc. The repo currently has only empty
scaffold directories (`app/{api,core,models,services,store}`, `tests/`) and no code, no
`requirements.txt`, no `.gitignore`, and no git remote. There's a local venv on Python 3.9.6
(no newer Python 3.10+ available on this machine — 3.9 is fine for FastAPI/Pydantic v2, no action
needed).

Decisions confirmed with the user:
- **Scope**: build the full core checklist (SPEC §8) first. After it's green, attempt two stretch
  items: **Docker/docker-compose** and a **LangGraph pipeline refactor**. Skip MCP and
  DynamoDB-local.
- **LLM key**: no `ANTHROPIC_API_KEY` yet. Build the `LLMExtractor` interface so a fake/mock
  implementation drives the app and all tests fully offline; wiring the real Anthropic client is
  code that gets written now too, just not smoke-tested against the live API until a key exists.

Goal of this plan: go from empty scaffolding to a fully working, tested service matching SPEC §8,
then layer on the two stretch items.

## Progress tracker
- [x] Phase 1 — Project setup
- [x] Phase 2 — Schemas
- [x] Phase 3 — Deterministic VIN validator
- [x] Phase 4 — LLM extraction
- [x] Phase 5 — Coverage tool integration
- [x] Phase 6 — Claims store
- [x] Phase 7 — Core cross-cutting (exceptions, logging)
- [x] Phase 8 — Routes and app wiring
- [x] Phase 9 — Tests
- [x] Phase 10 — Docs (README.md, NOTES.md)
- [x] Phase 11 — Stretch: Docker (files written; build/run NOT verified locally -- no Docker installed on this machine)
- [x] Phase 12 — Stretch: LangGraph pipeline refactor

---

## Phase 1 — Project setup
- `requirements.txt` (or `pyproject.toml`): `fastapi`, `uvicorn[standard]`, `pydantic>=2`,
  `anthropic`, `python-dotenv`, `pytest`, `httpx` (needed by FastAPI's `TestClient`).
- `.env.example` with `ANTHROPIC_API_KEY=` placeholder; real `.env` stays untracked.
- `.gitignore`: `venv/`, `__pycache__/`, `.env`, `.DS_Store`.
- Install deps into the existing `venv` (`venv/bin/pip install -r requirements.txt`).

## Phase 2 — Schemas (`app/models/schemas.py`)
- `AnalyzeClaimRequest`: `ro_text: str` with a validator rejecting empty/whitespace-only input
  (drives the 422 in SPEC §7).
- `ExtractedClaim`: the LLM's structured-output target — vin, year, make, model, mileage,
  repair_description, part_number, labor_hours, vin_valid, vin_issues — all extraction fields
  `Optional` so the model can return `null` instead of fabricating.
- `ClaimResponse`: full response shape from SPEC §5 (adds `claim_id`, `coverage_eligible`,
  `coverage_reason`, `warranty_type`, `extraction_warnings` on top of `ExtractedClaim`'s fields).

## Phase 3 — Deterministic VIN validator (`app/services/vin_validator.py`)
Pure, LLM-independent functions per SPEC §6:
- ISO 3779 check-digit computation: transliteration table (letters → digits, I/O/Q excluded),
  position weights 8-7-6-5-4-3-2-10-0-9-8-7-6-5-4-3-2, compare computed check char against
  position 9.
- Model-year character (position 10) decode, compared against the stated `year`.
- Returns a small result object (e.g. `is_check_digit_valid`, `computed_check_digit`,
  `year_char_matches`, `issues: list[str]`) with specific, human-readable mismatch strings — not
  just "invalid".
- A `merge_vin_validation(llm_result, deterministic_result) -> (vin_valid, vin_issues)` helper:
  deterministic result is ground truth for the checksum; LLM result is ground truth for
  make/model/year semantic plausibility. Document this hybrid rationale (goes into NOTES.md too).

## Phase 4 — LLM extraction (`app/services/extraction.py`)
- `LLMExtractor` Protocol/ABC: `extract(ro_text: str) -> ExtractedClaim`.
- `AnthropicLLMExtractor`: real implementation using the `anthropic` SDK with a forced tool-use
  call (tool schema mirrors `ExtractedClaim`) so output is structured JSON, not free-text+regex.
  Prompt instructs the model per SPEC §6 (extract fields, reason about WMI/model-year/check-digit
  semantically, return `null` rather than guessing).
  - Malformed/unparseable tool output → raise a distinct `MalformedExtractionError` (caught by the
    route, not the process).
  - Network/timeout/API errors from the SDK → raise `LLMCallError` (mapped to HTTP 502).
- `FakeLLMExtractor` (used by tests and as the default wiring until a real key exists): returns
  canned/configurable `ExtractedClaim` results or raises the two error types on demand, so the
  whole app is testable with zero network calls.

## Phase 5 — Coverage tool integration (`app/services/coverage.py`)
- `check_warranty_coverage(vin, make, model, year, mileage, part_number) -> dict`: the
  stub/mock from REQUIREMENTS — deterministic plausible logic (e.g. EV makes → "Voltec"-style
  warranty by age/mileage thresholds, others → "Powertrain"/"Bumper-to-Bumper"), raising
  `ValueError` for invalid VIN format or unrecognized make/model, matching the documented
  interface exactly (so it's a drop-in if WarrCloud swaps in the real one).
- A thin wrapper that calls the stub, catches `ValueError`, and translates it into
  `coverage_eligible=None` + a clean `coverage_reason` message (SPEC §7 row 4).

## Phase 6 — Claims store (`app/store/claims_store.py`)
- In-memory `dict[str, ClaimResponse]` keyed by server-generated `uuid4` claim_id.
- `save(claim: ClaimResponse) -> None`, `get(claim_id: str) -> ClaimResponse | None`.

## Phase 7 — Core cross-cutting (`app/core/`)
- `exceptions.py`: `MalformedExtractionError`, `LLMCallError`, plus whatever coverage-layer
  exception is needed.
- `logging_config.py`: structured (JSON-ish) logging setup, called from `main.py`; log
  extraction failures, tool exceptions, and request outcomes with the claim_id for traceability.

## Phase 8 — Routes and app wiring (`app/api/routes.py`, `app/main.py`)
Route handlers stay thin: parse → call services → assemble → return.
- `POST /analyze-claim`: request validation (422 via schema) → `extractor.extract()` → on
  `MalformedExtractionError` return 200 with null extraction fields + `extraction_warnings`
  populated, **skip** the coverage call → on `LLMCallError` return 502 → on success, merge VIN
  validation (Phase 3), and only call the coverage service if a VIN was extracted (missing VIN →
  200 + warning, no coverage call per SPEC §7 row 3) → catch `ValueError` from the coverage layer
  (Phase 5) → persist via claims_store (Phase 6) → return `ClaimResponse`.
- `GET /claims/{claim_id}`: lookup, 404 if absent.
- `main.py`: FastAPI app instance, router inclusion, logging init, `.env` loading, and the default
  `AnthropicLLMExtractor` wiring (overridable via FastAPI dependency override in tests, so
  `FakeLLMExtractor` is swapped in for `test_api.py`).

## Phase 9 — Tests (`tests/`)
- `test_vin_validator.py`: correct check digit, deliberately wrong check digit (specific issue
  string), model-year char mismatch.
- `test_extraction.py`: `FakeLLMExtractor` happy path, malformed-output path, call-raises path.
- `test_coverage.py`: plausible eligible/ineligible results, `ValueError` translation.
- `test_api.py` (FastAPI `TestClient` + dependency override to `FakeLLMExtractor`): the sample RO
  from REQUIREMENTS.md returns the documented shape; empty/whitespace `ro_text` → 422; garbage
  `ro_text` → 200 with warnings; bad-check-digit VIN → `vin_valid: false` + specific issue; coverage
  `ValueError` path → 200 with null eligibility; `GET /claims/{id}` success + 404 for unknown id.
  These map 1:1 to the SPEC §8 acceptance checklist.

## Phase 10 — Docs
- `README.md`: setup/run instructions (venv, `pip install -r requirements.txt`, set
  `ANTHROPIC_API_KEY` in `.env`, `uvicorn app.main:app --reload`), example `curl` requests, and the
  key design decisions (hybrid VIN validation, swappable extractor, error-handling philosophy).
- `NOTES.md`: AI tool usage section — drafted accurately based on what's actually used this
  session (Claude Code) rather than fabricated.

## Phase 11 — Stretch: Docker (only after Phase 9 is fully green)
- `Dockerfile` (slim Python base, copy app, install deps, `uvicorn` entrypoint).
- `docker-compose.yml`: single service, port 8000 exposed, `.env` passed through for
  `ANTHROPIC_API_KEY`. No other services needed (no persistent DB in scope).

## Phase 12 — Stretch: LangGraph pipeline refactor (only after Phase 11) — DONE
- `app/services/pipeline.py`: a `StateGraph` (`langgraph` 0.6.x, added to `requirements.txt`)
  with nodes `extract -> validate_vin -> check_coverage`. Conditional edges route straight to
  `END` when extraction fails (`malformed_error`/`llm_call_error` in state) or when
  `validate_vin` finds a field the coverage tool needs is missing (`missing_fields` in state) --
  same behavior as the pre-LangGraph manual sequencing, just expressed as graph structure.
  `routes.py::analyze_claim` calls `run_pipeline(ro_text, extractor, coverage_checker, claim_id)`
  and translates the returned state dict into an HTTP response/status code; the extractor and
  coverage checker instances (both FastAPI-injected, overridable in tests) are carried in the
  graph's state rather than closed over, so the same compiled graph works for every request.
  New `tests/test_pipeline.py` (6 tests) exercises the graph directly (happy path, malformed
  extraction, LLM call error, missing-field skip, bad-checksum VIN, coverage `ValueError`); all
  45 pre-existing tests continued to pass unchanged through the new orchestration. 51 tests total.
  (Superseded by Post-refactor #4 below, which collapses this back to 2 nodes -- see that entry
  for the current shape of `pipeline.py`.)

## Post-Phase-10 refactor: extraction/coverage LLM interaction patterns swapped
Requested after the core checklist (Phases 1-10) was already green, before starting the Docker/
LangGraph stretch phases:
- **Extraction no longer uses tool-use.** `AnthropicLLMExtractor` (`app/services/extraction.py`)
  now uses Claude's structured-output feature (`output_config.format`, a JSON Schema) instead of
  a forced tool call; the response's text block is parsed (`json.loads`) and validated
  (`ExtractedClaim(**data)`) explicitly in code, with the same `MalformedExtractionError`/
  `LLMCallError` split as before.
- **Coverage now goes through tool-use.** A new `CoverageChecker` interface
  (`app/services/coverage.py`) mirrors `LLMExtractor`: `AnthropicCoverageChecker` gives Claude the
  `check_warranty_coverage` tool schema, forces a tool call, then executes the real stub function
  client-side against the model's tool-call arguments. `FakeCoverageChecker` calls the stub
  directly (no LLM) for tests/offline dev. `routes.py` gained a `get_coverage_checker` dependency
  alongside `get_extractor`, both overridable in tests.
- Updated: `SPEC.md` §6/§6a, `README.md` design decisions, `tests/conftest.py` (defaults the test
  client to `FakeCoverageChecker`), and the extraction/coverage test files. All 45 tests pass;
  re-verified end-to-end via `TestClient` with both services mocked.

## Post-refactor #2: collapsed to 1 LLM call per request (extraction + coverage combined)
Requested after Phase 12 (LangGraph) was done, to cut the per-request LLM call count from 2 to 1.
User explicitly ruled out making `validate_vin` a tool call (it stays exactly as-is: deterministic
checksum computed in the app's own code, merged with the model's semantic read) and clarified
`check_warranty_coverage` should only be included as a tool call when its input parameters are
valid.
- **`app/services/extraction.py` rewritten**: `LLMExtractor`/`AnthropicLLMExtractor`/
  `FakeLLMExtractor` replaced by `ClaimAnalyzer`/`AnthropicClaimAnalyzer`/`FakeClaimAnalyzer`
  (method: `extract_and_find_coverage`). One Claude call declares two tools --
  `record_extracted_claim` and `check_warranty_coverage` (schema imported from `coverage.py`) --
  with `tool_choice: "any"`, prompting the model to always call the extraction tool and to also
  call the coverage tool in the same turn when all 6 of its fields are non-null. The model's
  coverage tool call only ever supplies *arguments* -- the app always executes the real
  `check_warranty_coverage()` stub against them (or against the extracted fields directly, as a
  fallback, if the model had complete data but didn't call the tool -- this fired for real in live
  testing against a fictitious make). Eligibility is therefore always ground truth, never guessed.
- **`app/services/coverage.py` trimmed**: `CoverageChecker`/`AnthropicCoverageChecker`/
  `FakeCoverageChecker` removed (no longer a separate LLM-calling step); `check_warranty_coverage`,
  `get_coverage`, `CoverageResult` unchanged; the tool schema is now exported as
  `COVERAGE_TOOL_NAME`/`COVERAGE_TOOL_SCHEMA` for `extraction.py` to import.
- **`app/models/schemas.py`**: `ExtractedClaim` gained `eligible`/`reason`/`warranty_type`.
  `ClaimResponse` redeclares `eligible`/`reason` with `Field(exclude=True)` so they stay internal
  attributes but never serialize -- the public contract keeps `coverage_eligible`/`coverage_reason`
  unchanged (verified via `.model_dump()` before building on it).
- **`app/services/pipeline.py` simplified** to 2 nodes: `extract_and_find_coverage -> validate_vin`
  (no more separate `check_coverage` node/LLM call). **`app/api/routes.py`** now has one
  `get_claim_analyzer` dependency instead of `get_extractor` + `get_coverage_checker`.
- Rewrote `tests/conftest.py`, `test_extraction.py`, `test_coverage.py`, `test_pipeline.py`,
  `test_api.py` for the new architecture. 49 tests pass. Live-verified against the real API: exactly
  one `POST api.anthropic.com/v1/messages` per request (confirmed via log inspection) for both the
  happy path and edge cases (missing VIN, unknown make -- including the fallback path actually
  triggering).

## Post-refactor #3: reverted #2 -- back to 2 LLM calls, coverage as the only tool call
Asked to confirm whether `output_config.format` (structured output) could be used in the LLM call.
A live experiment settled it: declaring a tool alongside `output_config.format` in one request
showed the model treats them as mutually exclusive per turn (repeated runs either answered with
schema text and silently skipped the tool, or called the tool with no structured text at all --
never both). Given that, the user clarified the actual want: exactly **one tool call — the
coverage tool — run after extraction**; extraction itself should NOT be a tool call. That is
precisely the architecture from right before Post-refactor #2, so it was restored file-for-file
rather than re-derived:
- `app/models/schemas.py`: `ExtractedClaim`/`ClaimResponse` back to their pre-#2 shape (no
  `eligible`/`reason`/`warranty_type` on `ExtractedClaim`, no `Field(exclude=True)`).
- `app/services/extraction.py`: back to `LLMExtractor`/`AnthropicLLMExtractor` (structured output,
  `output_config.format`, no tools) / `FakeLLMExtractor`.
- `app/services/coverage.py`: `CoverageChecker`/`AnthropicCoverageChecker` (exactly one forced
  tool call, run as a second LLM call after extraction) / `FakeCoverageChecker` restored;
  `check_warranty_coverage`/`get_coverage`/`CoverageResult` were never touched.
- `app/services/pipeline.py`: back to 3 nodes (`extract -> validate_vin -> check_coverage`).
  `app/api/routes.py`: back to `get_extractor` + `get_coverage_checker` dependencies.
- `tests/conftest.py`, `test_extraction.py`, `test_coverage.py`, `test_pipeline.py`, `test_api.py`
  restored to match (this test suite shape has more coverage-checker-specific tests than #2's,
  hence 51 vs 49). Live-verified: exactly 2 `POST api.anthropic.com/v1/messages` calls per request,
  in the correct order (extraction, then the forced coverage tool call), confirmed via log
  inspection.

## Post-refactor #4 (final): re-consolidated to 1 LLM call -- #3's mutual-exclusivity premise
didn't hold up under closer live testing
The #3 experiment forced the tool call (`tool_choice`) *and* always declared it, on every request
-- that combination is what collided with `output_config.format`. Re-tested with the tool merely
*declared* (not forced) and only expected to be called conditionally (model's own choice, per the
prompt, when all 6 coverage fields are non-null), alongside `output_config.format` for the final
answer: the model handled both fine in one conversation -- calling the tool on the turn it has
enough data, then returning schema-conforming JSON on the very next turn once the `tool_result`
comes back. That reopened the 1-call design, this time built as a genuine bounded (max 3-turn)
agentic loop rather than a single forced-everything request:
- `app/services/extraction.py`: `LLMExtractor`/`AnthropicLLMExtractor`/`FakeLLMExtractor` replaced
  again by `ClaimAnalyzer`/`AnthropicClaimAnalyzer`/`FakeClaimAnalyzer`
  (`extract_and_find_coverage`). One conversation: turn 1 gets `output_config.format` +
  `tools=[check_warranty_coverage schema]` (declared, not forced); if the model calls the tool,
  the app executes the real stub against its arguments and sends back a real `tool_result`; the
  model's next turn produces the final structured-output JSON. The app attaches the real
  `eligible`/`reason`/`warranty_type` onto the parsed `ExtractedClaim` in code, never trusting
  anything the model might say about the outcome.
- `app/services/coverage.py`: `CoverageChecker`/`AnthropicCoverageChecker`/`FakeCoverageChecker`
  removed again (no longer a separate LLM-calling step); `check_warranty_coverage`, `get_coverage`,
  `CoverageResult` untouched; tool schema exported as `COVERAGE_TOOL_NAME`/`COVERAGE_TOOL_SCHEMA`.
- `app/services/pipeline.py` back to 2 nodes (`extract_and_find_coverage -> validate_vin`).
  `app/api/routes.py` back to one `get_claim_analyzer` dependency.
- Two new failure modes surfaced by live testing against the real model and handled explicitly
  (both raise `MalformedExtractionError` rather than crashing or returning a confusing error):
  a response truncated at `max_tokens` before finishing (`stop_reason == "max_tokens"`), and a
  tool call with missing/wrong-typed arguments (`get_coverage(**tool_use_block.input)` raising).
- `tests/conftest.py`, `test_extraction.py`, `test_coverage.py`, `test_pipeline.py`, `test_api.py`
  rewritten for `ClaimAnalyzer`, plus new tests for the two failure modes above. 53 tests total,
  all passing. Live-verified: exactly one `POST api.anthropic.com/v1/messages` call per request
  for the happy path (confirmed via log inspection), with the tool called mid-conversation when
  warranted.
- `SPEC.md` §6/§6a and `README.md`'s design-decisions section were updated to describe this final
  architecture instead of #3's.

## Verification
1. `venv/bin/pip install -r requirements.txt`.
2. `venv/bin/pytest -v` — all tests green, covering every SPEC §8 bullet.
3. Manual smoke test with the app wired to `FakeLLMExtractor` (no key needed):
   `venv/bin/uvicorn app.main:app --reload`, then `curl` the sample RO from REQUIREMENTS.md,
   a garbage `ro_text`, a bad-check-digit VIN, and `GET /claims/{id}` (found + 404).
4. Once a real `ANTHROPIC_API_KEY` is available: switch `main.py`'s default extractor to
   `AnthropicLLMExtractor` (already implemented in Phase 4) and repeat step 3 against the live API.
5. If Docker phase done: `docker compose up --build`, repeat the `curl` checks against the
   containerized service.
6. If LangGraph phase done: rerun the full `pytest` suite against the graph-based orchestration to
   confirm no regressions.
