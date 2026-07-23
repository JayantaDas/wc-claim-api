# Analyze WC Claim API

A small FastAPI service that takes unstructured warranty repair-order (RO) text, uses an LLM
(Claude) to extract structured claim data — including an independent VIN validity assessment —
and calls a (stubbed) warranty-coverage tool to determine eligibility.

See `SPEC.md` for the full design and `REQUIREMENTS.md` for the original take-home brief.

## Setup

```bash
python3 -m venv venv          # already present in this repo
venv/bin/pip install -r requirements.txt
cp .env.example .env
# then edit .env and set ANTHROPIC_API_KEY=sk-ant-...
```

An `ANTHROPIC_API_KEY` is only required to exercise the real `AnthropicClaimAnalyzer`. The test
suite and local dev both work without one, via `FakeClaimAnalyzer` (see Design decisions below).

## Run

```bash
venv/bin/uvicorn app.main:app --reload
```

The API is then available at `http://127.0.0.1:8000`. Interactive docs (Swagger UI) at
`http://127.0.0.1:8000/docs`.

### Example requests

```bash
curl -s -X POST http://127.0.0.1:8000/analyze-claim \
  -H "Content-Type: application/json" \
  -d '{
    "ro_text": "RO# 847291 | VIN: 1G1FY6S00N0000123 | 2022 Chevrolet Bolt EV | Mileage: 12,340 | Complaint: Battery warning light on, reduced range. | Repair: Replaced high-voltage battery module. | Parts: 24299461 (Battery Module Assembly) | Labor: 4.2 hrs | Tech: M. Rodriguez"
  }'
```

```bash
curl -s http://127.0.0.1:8000/claims/<claim_id-from-the-response-above>
```

## Docker

```bash
cp .env.example .env   # set ANTHROPIC_API_KEY if you want the real extractor
docker compose up --build
```

The API is then available at `http://localhost:8000`, same as running locally.

## Tests

```bash
venv/bin/pytest -v
```

53 tests across VIN validation, extraction (including a mocked Anthropic client), the coverage
stub, the LangGraph pipeline, and full API request/response flows — all offline, no API key
required.

## Architecture

```
app/
  main.py                # FastAPI app, .env loading, logging init, route wiring
  api/routes.py           # POST /analyze-claim, GET /claims/{id} -- thin handlers
  models/schemas.py       # Pydantic request/response models
  services/
    extraction.py         # ClaimAnalyzer: one conversation, structured output + a tool-use loop
    vin_validator.py       # Deterministic ISO 3779 VIN math, independent of the LLM
    coverage.py             # check_warranty_coverage stub + its Anthropic tool schema
    pipeline.py              # LangGraph orchestration: extract_and_find_coverage -> validate_vin
  store/claims_store.py   # In-memory dict-backed store, keyed by claim_id
  core/
    exceptions.py          # MalformedExtractionError, LLMCallError
    logging_config.py      # Structured (JSON) logging setup
tests/
  test_vin_validator.py
  test_extraction.py
  test_coverage.py
  test_pipeline.py
  test_api.py
```

## Design decisions

- **Hybrid VIN validation.** The LLM is asked to reason semantically about VIN plausibility (WMI
  vs. make, model-year character vs. stated year, and its own check-digit read), but the actual
  ISO 3779 check-digit math and model-year decode are also computed deterministically in
  `vin_validator.py` and merged with the LLM's output. The deterministic result is treated as
  ground truth for the checksum and model-year character; the LLM's read is kept for anything
  else (WMI/make/model plausibility). `vin_valid` is always exactly "no issues found" across both
  sources — this consistency was actually caught and fixed during development, when a manual
  smoke test surfaced a case where the old logic reported `vin_valid: true` while still listing
  an issue.
- **One conversation, two deliberately different mechanisms.** `AnthropicClaimAnalyzer
  .extract_and_find_coverage` runs a single, bounded (max 3 turns) tool-use loop that does both
  jobs in one continuous exchange:
  - **Extraction** uses Claude's **structured-output** feature (`output_config.format`, a JSON
    Schema), so the model's final answer is schema-conforming JSON that the app still explicitly
    parses (`json.loads`) and validates (`ExtractedClaim(**data)`) rather than trusting blindly.
  - **Coverage** uses **tool-use**: the model is given the `check_warranty_coverage` tool and
    instructed to call it only when vin/make/model/year/mileage/part_number were all confidently
    extracted. If it calls the tool, the app executes the *real* stub function against the
    model's proposed arguments, feeds the real result back as a `tool_result`, and the model's
    subsequent turn produces the final structured-output extraction. The app — not the model —
    attaches the real `eligible`/`reason`/`warranty_type` onto that final `ExtractedClaim`, so
    those fields are always exactly what `check_warranty_coverage()` returned, never something
    the model transcribed itself.
  - **Why one call, not two:** an earlier version of this ran extraction and coverage as two
    separate sequential LLM calls, reasoning that combining `output_config.format` with a
    declared tool in one request wouldn't work reliably. Live testing against the real API
    disproved that — the model handles a tool declared alongside a structured-output schema fine,
    calling the tool first and returning schema-conforming JSON on the turn after the tool
    result — so the two were consolidated into the single agentic loop described above, cutting
    the LLM calls needed for a claim with all six coverage fields present from two to one.
  - `FakeClaimAnalyzer` is a deterministic stand-in used by the whole test suite and as a
    local-dev fallback (configurable to return a canned result or raise), so nothing about running
    or testing the service depends on having a live API key.
- **LangGraph orchestration (stretch).** `app/services/pipeline.py` sequences
  `extract_and_find_coverage -> validate_vin` as a `StateGraph` instead of the route handler
  calling each service directly. There's no separate `check_coverage` node — coverage is resolved
  inside the single agentic loop above, so the graph only needs a conditional edge routing
  straight to `END` when extraction fails (malformed output or an LLM call error). `routes.py`
  stays thin: build a `claim_id`, call `run_pipeline(...)`, translate the resulting state into an
  HTTP response.
- **Error handling philosophy** (see SPEC.md §7 for the full table): client input problems and
  downstream tool problems degrade to null fields + warnings with an HTTP 200, rather than
  crashing the request. Only a malformed/garbage LLM response, an unresolvable VIN, or a coverage
  tool `ValueError` are handled this way; only a genuine LLM *call* failure (timeout, API error)
  returns a 502, and only empty/whitespace `ro_text` returns a 422 (via Pydantic validation).
- **In-memory claims store.** `InMemoryClaimsStore` is a plain class (not bare module state) so
  tests can use isolated instances instead of sharing global state across test cases.

## AI tool usage

See `NOTES.md`.
