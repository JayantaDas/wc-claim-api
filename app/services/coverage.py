"""Warranty coverage tool integration.

`check_warranty_coverage` is the stub specified by REQUIREMENTS.md -- a
deterministic mock, not real warranty business logic. `get_coverage` wraps it
and translates a `ValueError` (bad VIN/make/model) into null-eligibility +
a reason string, per SPEC §7, so callers never need to catch `ValueError`.

The tool schema below (`COVERAGE_TOOL_NAME` / `COVERAGE_TOOL_SCHEMA`) is declared
here and consumed by `app/services/extraction.py`'s agentic tool-use loop, which
gives Claude this tool and, if the model calls it, executes this module's real
function against the model's proposed arguments and feeds the real result back.
This module only holds the deterministic function and its schema -- it does not
call the LLM itself.
"""

import logging
from dataclasses import dataclass
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)

_KNOWN_MAKES = {
    "chevrolet", "gmc", "buick", "cadillac", "ford", "lincoln", "toyota", "lexus",
    "honda", "acura", "nissan", "infiniti", "hyundai", "kia", "tesla", "volkswagen",
    "audi", "bmw", "mercedes-benz", "subaru", "mazda", "jeep", "ram", "dodge",
    "chrysler", "volvo", "rivian", "polestar",
}

_POWERTRAIN_MAKES = {
    "chevrolet", "gmc", "buick", "cadillac", "ford", "lincoln", "toyota", "lexus",
    "honda", "acura", "ram", "dodge", "jeep", "chrysler",
}

_EV_MODEL_MARKERS = (
    "ev", "bolt", "leaf", "model 3", "model s", "model x", "model y",
    "id.4", "ioniq", "e-tron", "mach-e",
)

# (max_years, max_miles, warranty_type)
_VOLTEC_COVERAGE = (8, 100_000, "Voltec")
_POWERTRAIN_COVERAGE = (5, 60_000, "Powertrain")
_BUMPER_TO_BUMPER_COVERAGE = (3, 36_000, "Bumper-to-Bumper")


def check_warranty_coverage(
    vin: str,
    make: str,
    model: str,
    year: int,
    mileage: int,
    part_number: str,
) -> dict:
    """Checks warranty coverage eligibility for a vehicle and repair.

    Stub/mock per REQUIREMENTS.md -- deterministic and plausible, not real
    warranty logic. Returns {"eligible": bool, "reason": str, "warranty_type": str}.

    Raises:
        ValueError: If the VIN format is invalid or the make/model combination
        is unrecognized.
    """
    if not vin or len(vin.strip()) != 17:
        raise ValueError(f"Invalid VIN format: {vin!r}")

    make_key = (make or "").strip().lower()
    if make_key not in _KNOWN_MAKES:
        raise ValueError(f"Unknown make/model combination: {make!r} {model!r}")

    model_key = (model or "").strip().lower()
    is_ev = make_key == "tesla" or any(marker in model_key for marker in _EV_MODEL_MARKERS)

    if is_ev:
        max_years, max_miles, warranty_type = _VOLTEC_COVERAGE
    elif make_key in _POWERTRAIN_MAKES:
        max_years, max_miles, warranty_type = _POWERTRAIN_COVERAGE
    else:
        max_years, max_miles, warranty_type = _BUMPER_TO_BUMPER_COVERAGE

    vehicle_age = date.today().year - year
    eligible = vehicle_age <= max_years and mileage <= max_miles

    if eligible:
        reason = f"Vehicle within {warranty_type} warranty: {max_years}yr/{max_miles // 1000}k miles"
    else:
        reason = (
            f"Vehicle exceeds {warranty_type} warranty limits "
            f"({max_years}yr/{max_miles // 1000}k miles): age {vehicle_age}yr, mileage {mileage}"
        )

    return {"eligible": eligible, "reason": reason, "warranty_type": warranty_type}


@dataclass
class CoverageResult:
    eligible: Optional[bool]
    reason: Optional[str]
    warranty_type: Optional[str]


def get_coverage(
    vin: str,
    make: str,
    model: str,
    year: int,
    mileage: int,
    part_number: str,
    *,
    claim_id: Optional[str] = None,
) -> CoverageResult:
    """Calls the coverage tool and translates a ValueError into null eligibility."""
    try:
        result = check_warranty_coverage(vin, make, model, year, mileage, part_number)
    except ValueError as exc:
        logger.warning(
            "check_warranty_coverage rejected the claim's data: %s", exc,
            extra={"claim_id": claim_id, "vin": vin, "make": make, "model": model},
        )
        return CoverageResult(eligible=None, reason=str(exc), warranty_type=None)

    return CoverageResult(
        eligible=result["eligible"],
        reason=result["reason"],
        warranty_type=result["warranty_type"],
    )


COVERAGE_TOOL_NAME = "check_warranty_coverage"

COVERAGE_TOOL_SCHEMA = {
    "name": COVERAGE_TOOL_NAME,
    "description": (
        "Checks warranty coverage eligibility for a vehicle and repair. Call this only when "
        "vin, make, model, year, mileage, and part_number were all confidently extracted "
        "(none of them null) -- pass those exact values."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "vin": {"type": "string", "description": "17-character VIN."},
            "make": {"type": "string", "description": "Vehicle make."},
            "model": {"type": "string", "description": "Vehicle model."},
            "year": {"type": "integer", "description": "Model year."},
            "mileage": {"type": "integer", "description": "Odometer mileage."},
            "part_number": {"type": "string", "description": "Part number used in the repair."},
        },
        "required": ["vin", "make", "model", "year", "mileage", "part_number"],
    },
}
