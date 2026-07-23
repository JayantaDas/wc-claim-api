# WarrCloud — AI Developer Take-Home Code Challenge

## Candidate assignment: "Analyze My Claim" API with LLM + tool integration

### Overview

Build a small API that takes in unstructured warranty claim text and uses an LLM to extract
structured data, then calls a domain tool to check coverage eligibility.

- **Time expectation**: 2–4 hours
- **AI coding agents**: Encouraged (Claude Code, Cursor, Copilot, etc.)

We are expected to use AI coding tools. The evaluation is on the ability to direct AI agents
effectively, make good architectural decisions, and deliver a working system — not on typing
every line from memory.

### Scenario

A warranty claims adjuster pastes the text from a repair order (RO) into the system. The RO
contains unstructured information about the vehicle, the repair performed, and the parts used.
The API needs to:

1. Extract structured claim data from the unstructured RO text using an LLM.
2. Call a provided Python tool to check warranty coverage eligibility.
3. Return a structured response with the extracted data and coverage determination.

## Requirements

### 1. API endpoint

- **Framework**: FastAPI, Flask, or another lightweight Python web framework.
- **Endpoint**: `POST /analyze-claim`

**Request JSON**
```json
{
  "ro_text": "RO# 847291 | VIN: 1G1FY6S00N0000123 | 2022 Chevrolet Bolt EV | Mileage: 12,340 | Complaint: Battery warning light on, reduced range. | Repair: Replaced high-voltage battery module. | Parts: 24299461 (Battery Module Assembly) | Labor: 4.2 hrs | Tech: M. Rodriguez"
}
```

**Response JSON**
```json
{
  "vin": "1G1FY6S00N0000123",
  "year": 2022,
  "make": "Chevrolet",
  "model": "Bolt EV",
  "mileage": 12340,
  "repair_description": "Replaced high-voltage battery module",
  "part_number": "24299461",
  "labor_hours": 4.2,
  "coverage_eligible": true,
  "coverage_reason": "Vehicle within Voltec warranty: 8yr/100k miles"
}
```

### 2. LLM usage

Use a language model (e.g. Claude via Anthropic API, OpenAI GPT, a local LLM, etc.) to extract
the following fields from the unstructured RO text:

| Field | Type | Example |
|---|---|---|
| vin | string | 1G1FY6S00N0000123 |
| year | int | 2022 |
| make | string | Chevrolet |
| model | string | Bolt EV |
| mileage | int | 12340 |
| repair_description | string | Replaced high-voltage battery module |
| part_number | string | 24299461 |
| labor_hours | float | 4.2 |
| vin_valid | boolean | false |
| vin_issues | array | ["Check digit (position 9) does not match calculated value"] |

The prompt, few-shot examples, or structured output features may be adjusted as needed. Parse
the output and validate the format. Handle cases where extraction fails gracefully.

In addition to extracting fields, the LLM should validate whether the VIN is consistent with
the extracted make, model, and year using standard VIN decoding logic (WMI, model year
character, etc.). Include a `vin_valid` boolean and a `vin_issues` array describing any
mismatches.

### 3. Tool integration

The following Python function is provided as a module:

```python
def check_warranty_coverage(
    vin: str,
    make: str,
    model: str,
    year: int,
    mileage: int,
    part_number: str
) -> dict:
    """
    Checks warranty coverage eligibility for a vehicle
    and repair.
    Returns:
    {
        "eligible": bool,
        "reason": str,
        "warranty_type": str  # e.g. "Voltec",
                                # "Powertrain", "Bumper-to-Bumper"
    }
    Raises:
        ValueError: If VIN format is invalid or
        make/model combination is unknown.
    """
```

- Use the extracted fields as arguments to this function.
- Include the coverage result in the API response.
- **Note**: This function does not need to be implemented — write a reasonable stub/mock that
  returns plausible results for testing. The evaluation is on tool integration, not on
  implementing warranty logic.

## What we're evaluating

| Area | What we're looking for |
|---|---|
| Architecture | Clean separation of concerns: API layer, LLM interaction, tool integration, error handling |
| LLM integration | Effective prompting, structured output parsing, graceful failure handling |
| Code quality | Type hints, Pydantic models, clear naming, appropriate comments |
| Error handling | What happens when the LLM returns garbage? When the VIN is malformed? When the tool raises? |
| AI tool usage | Evidence of using AI coding agents productively. Include a brief note on what tools were used and how. |

## Bonus (optional enhancements)

Not required, but will strengthen the submission:

- Use LangChain or LangGraph to model the extraction → validation → coverage-check pipeline.
- Refactor to use MCP.
- Add a second endpoint (`GET /claims/{claim_id}`) that retrieves a previously analyzed claim
  from an in-memory store or DynamoDB-local.
- Add basic VIN validation (VINs are 17 characters, follow a checksum pattern).
- Dockerize the application with a working `docker-compose.yml`.
- Write unit tests for the extraction parsing and error cases.
- Add structured logging that would be useful in a production debugging scenario.

## Submission instructions

1. Push code to a GitHub repository (public or private — invite the reviewer if private).
2. Include a `README.md` with setup instructions, how to run, and any design decisions worth
   noting.
3. Include a brief section (in the README or a separate `NOTES.md`) on which AI coding tools
   were used and how they helped.
4. Aim to submit within 5 days of receiving the challenge.
