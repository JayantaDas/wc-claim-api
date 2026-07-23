from app.services.vin_validator import compute_check_digit, merge_vin_validation, validate_vin

# Real check-digit-valid VIN (classic NHTSA example), used as the "known good" fixture.
GOOD_VIN = "1M8GDM9AXKP042788"

# Sample VIN from REQUIREMENTS.md -- happens to have an invalid real checksum, which
# makes it a convenient built-in "bad VIN" fixture (position 9 is '0', computed is 'X').
SAMPLE_RO_VIN = "1G1FY6S00N0000123"


def test_valid_vin_passes_checksum():
    result = validate_vin(GOOD_VIN)
    assert result.is_check_digit_valid is True
    assert result.issues == []


def test_compute_check_digit_matches_known_value():
    assert compute_check_digit(GOOD_VIN) == "X"


def test_deliberately_wrong_check_digit_reports_specific_issue():
    result = validate_vin(SAMPLE_RO_VIN)
    assert result.is_check_digit_valid is False
    assert any("Check digit (position 9)" in issue for issue in result.issues)


def test_model_year_char_mismatch():
    # 'N' at position 10 decodes to 1992/2022; stated year 2020 does not match.
    result = validate_vin(SAMPLE_RO_VIN, year=2020)
    assert result.year_char_matches is False
    assert any("Model-year character" in issue for issue in result.issues)


def test_model_year_char_match():
    result = validate_vin(SAMPLE_RO_VIN, year=2022)
    assert result.year_char_matches is True


def test_missing_vin():
    result = validate_vin(None)
    assert result.issues == ["VIN is missing"]
    assert result.is_check_digit_valid is None


def test_wrong_length():
    result = validate_vin("SHORT123")
    assert "expected 17" in result.issues[0]


def test_invalid_characters():
    bad_char_vin = SAMPLE_RO_VIN[:7] + "O" + SAMPLE_RO_VIN[8:]
    assert len(bad_char_vin) == 17
    result = validate_vin(bad_char_vin)
    assert "invalid character" in result.issues[0]


def test_merge_prefers_deterministic_checksum_over_llm_claim():
    deterministic = validate_vin(SAMPLE_RO_VIN)  # checksum invalid
    valid, issues = merge_vin_validation(True, [], deterministic)
    assert valid is False
    assert any("Check digit" in issue for issue in issues)


def test_merge_keeps_llm_semantic_issue():
    deterministic = validate_vin(GOOD_VIN)  # checksum valid, no year given
    valid, issues = merge_vin_validation(False, ["WMI does not match stated make Chevrolet"], deterministic)
    assert valid is False
    assert "WMI does not match stated make Chevrolet" in issues


def test_merge_all_clean_is_valid():
    deterministic = validate_vin(GOOD_VIN)
    valid, issues = merge_vin_validation(True, [], deterministic)
    assert valid is True
    assert issues == []


def test_merge_drops_duplicate_llm_checksum_issue():
    deterministic = validate_vin(SAMPLE_RO_VIN)  # checksum invalid
    valid, issues = merge_vin_validation(False, ["Check digit seems wrong"], deterministic)
    assert valid is False
    assert "Check digit seems wrong" not in issues
    assert sum("Check digit" in issue for issue in issues) == 1


def test_merge_reports_invalid_when_only_year_char_mismatches():
    # Checksum-valid VIN, but a stated year that doesn't match position 10.
    deterministic = validate_vin(GOOD_VIN, year=1900)
    valid, issues = merge_vin_validation(True, [], deterministic)
    assert valid is False
    assert any("Model-year character" in issue for issue in issues)
