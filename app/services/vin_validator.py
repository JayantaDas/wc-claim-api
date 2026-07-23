"""Deterministic, LLM-independent VIN validation (ISO 3779).

This module is intentionally free of any LLM dependency: it recomputes the VIN
check digit and decodes the model-year character using the standard algorithm,
so there is a ground-truth answer to compare the LLM's semantic assessment
against.
"""

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

VIN_LENGTH = 17

# ISO 3779 transliteration table. I, O, Q are intentionally absent — they are
# not valid VIN characters (too easily confused with 1/0/0).
_TRANSLITERATION = {
    "0": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
    "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
    "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
    "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9,
}

# Position weights 1-17 (0-indexed here). Position 9 (index 8) is the check
# digit itself, hence weight 0.
_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]

# Model-year character (position 10), in cycle order starting at 1980.
# The cycle repeats every 30 years (e.g. "N" -> 1992 or 2022).
_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"


@dataclass
class VinValidationResult:
    is_check_digit_valid: Optional[bool] = None
    computed_check_digit: Optional[str] = None
    year_char_matches: Optional[bool] = None
    issues: List[str] = field(default_factory=list)


def compute_check_digit(vin: str) -> str:
    """Compute the expected check digit (position 9) for a 17-char, all-valid-char VIN."""
    total = sum(_TRANSLITERATION[char] * weight for char, weight in zip(vin, _WEIGHTS))
    remainder = total % 11
    return "X" if remainder == 10 else str(remainder)


def _decode_year_offset(year_char: str) -> Optional[int]:
    index = _YEAR_CODES.find(year_char)
    return index if index != -1 else None


def validate_vin(vin: Optional[str], year: Optional[int] = None) -> VinValidationResult:
    """Deterministically validate a VIN's structure, check digit, and model-year character.

    Treated as ground truth for the checksum; the LLM's output is treated as
    ground truth for make/model/year semantic plausibility. See
    `merge_vin_validation` for how the two are combined.
    """
    if not vin or not vin.strip():
        return VinValidationResult(issues=["VIN is missing"])

    vin_upper = vin.strip().upper()

    if len(vin_upper) != VIN_LENGTH:
        return VinValidationResult(
            issues=[f"VIN length is {len(vin_upper)}, expected {VIN_LENGTH}"]
        )

    invalid_chars = sorted({c for c in vin_upper if c not in _TRANSLITERATION})
    if invalid_chars:
        return VinValidationResult(
            issues=[f"VIN contains invalid character(s): {', '.join(invalid_chars)}"]
        )

    computed = compute_check_digit(vin_upper)
    actual = vin_upper[8]
    check_digit_valid = computed == actual

    issues: List[str] = []
    if not check_digit_valid:
        issues.append(
            f"Check digit (position 9) is '{actual}', expected '{computed}' "
            "based on ISO 3779 calculation"
        )

    year_char_matches: Optional[bool] = None
    if year is not None:
        year_char = vin_upper[9]
        offset = _decode_year_offset(year_char)
        if offset is None:
            year_char_matches = False
            issues.append(
                f"Model-year character (position 10) '{year_char}' is not a "
                "recognized model-year code"
            )
        else:
            year_char_matches = (year - 1980 - offset) % 30 == 0
            if not year_char_matches:
                issues.append(
                    f"Model-year character (position 10) '{year_char}' does not "
                    f"correspond to stated year {year}"
                )

    return VinValidationResult(
        is_check_digit_valid=check_digit_valid,
        computed_check_digit=computed,
        year_char_matches=year_char_matches,
        issues=issues,
    )


def merge_vin_validation(
    llm_vin_valid: bool,
    llm_vin_issues: List[str],
    deterministic: VinValidationResult,
) -> Tuple[bool, List[str]]:
    """Combine the LLM's semantic assessment with the deterministic checksum result.

    Deterministic result is ground truth for the checksum (position 9) and the
    model-year character (position 10); the LLM's issues are kept for anything
    else (WMI plausibility, make/model/year semantic mismatches). This avoids
    double-counting: if the LLM also flagged the checksum, its checksum-related
    issue text is dropped in favor of the deterministic one.
    """
    checksum_keywords = ("check digit", "checksum")
    semantic_issues = [
        issue
        for issue in llm_vin_issues
        if not any(keyword in issue.lower() for keyword in checksum_keywords)
    ]

    merged_issues: List[str] = []
    seen = set()
    for issue in [*semantic_issues, *deterministic.issues]:
        if issue not in seen:
            merged_issues.append(issue)
            seen.add(issue)

    # vin_valid is always consistent with vin_issues: valid iff no issues were found,
    # from either the deterministic checksum/year-char check or the LLM's semantic read.
    merged_valid = len(merged_issues) == 0

    return merged_valid, merged_issues
