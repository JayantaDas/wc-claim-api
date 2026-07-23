import json
from unittest.mock import MagicMock

import anthropic
import httpx
import pytest

from app.core.exceptions import LLMCallError, MalformedExtractionError
from app.models.schemas import ExtractedClaim
from app.services.extraction import AnthropicClaimAnalyzer, FakeClaimAnalyzer

VIN = "1G1FY6S00N0000123"

_EXTRACTION_ARGS = {
    "vin": VIN, "year": 2022, "make": "Chevrolet", "model": "Bolt EV",
    "mileage": 12340, "repair_description": "Replaced high-voltage battery module",
    "part_number": "24299461", "labor_hours": 4.2, "vin_valid": False,
    "vin_issues": ["Check digit (position 9) does not match calculated value"],
}


def test_fake_analyzer_returns_configured_result():
    claim = ExtractedClaim(vin=VIN, year=2022)
    analyzer = FakeClaimAnalyzer(result=claim)
    assert analyzer.extract_and_find_coverage("anything") is claim


def test_fake_analyzer_default_returns_empty_claim():
    analyzer = FakeClaimAnalyzer()
    result = analyzer.extract_and_find_coverage("anything")
    assert result.vin is None
    assert result.eligible is None


def test_fake_analyzer_raises_configured_malformed_error():
    analyzer = FakeClaimAnalyzer(error=MalformedExtractionError("bad json"))
    with pytest.raises(MalformedExtractionError):
        analyzer.extract_and_find_coverage("anything")


def test_fake_analyzer_raises_configured_call_error():
    analyzer = FakeClaimAnalyzer(error=LLMCallError("timeout"))
    with pytest.raises(LLMCallError):
        analyzer.extract_and_find_coverage("anything")


def _tool_use_block(name: str, input_dict: dict, tool_id: str = "toolu_1"):
    block = MagicMock()
    block.type = "tool_use"
    block.name = name
    block.input = input_dict
    block.id = tool_id
    return block


def _text_block(text: str):
    block = MagicMock()
    block.type = "text"
    block.text = text
    return block


def _response(*blocks, stop_reason="end_turn"):
    response = MagicMock()
    response.content = list(blocks)
    response.stop_reason = stop_reason
    return response


def test_analyzer_two_turn_loop_attaches_real_coverage_result_in_code():
    """The model's final JSON never carries eligible/reason/warranty_type -- the app attaches
    the real CoverageResult (computed from the tool_use_block's arguments) itself."""
    mock_client = MagicMock()
    mock_client.messages.create.side_effect = [
        _response(_tool_use_block("check_warranty_coverage", {
            "vin": VIN, "make": "Chevrolet", "model": "Bolt EV",
            "year": 2022, "mileage": 12340, "part_number": "24299461",
        }), stop_reason="tool_use"),
        _response(_text_block(json.dumps(_EXTRACTION_ARGS))),
    ]

    analyzer = AnthropicClaimAnalyzer(client=mock_client)
    result = analyzer.extract_and_find_coverage("some RO text")

    assert mock_client.messages.create.call_count == 2
    assert result.vin == VIN
    assert result.eligible is True
    assert result.warranty_type == "Voltec"
    assert "Voltec" in result.reason

    # second call must include the tool_result continuing the same conversation
    _, second_kwargs = mock_client.messages.create.call_args_list[1]
    roles = [m["role"] for m in second_kwargs["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert second_kwargs["messages"][-1]["content"][0]["type"] == "tool_result"


def test_analyzer_single_turn_when_model_skips_tool_call():
    incomplete_args = dict(_EXTRACTION_ARGS, vin=None, part_number=None)
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(_text_block(json.dumps(incomplete_args)))

    result = AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("no vin here")

    assert mock_client.messages.create.call_count == 1
    assert result.vin is None
    assert result.eligible is None


def test_analyzer_attaches_null_eligibility_from_a_real_value_error():
    final_args = dict(_EXTRACTION_ARGS, make="Zorpmobile", model="Xyz")
    mock_client = MagicMock()
    mock_client.messages.create.side_effect = [
        _response(_tool_use_block("check_warranty_coverage", {
            "vin": VIN, "make": "Zorpmobile", "model": "Xyz",
            "year": 2022, "mileage": 12340, "part_number": "24299461",
        }), stop_reason="tool_use"),
        _response(_text_block(json.dumps(final_args))),
    ]

    result = AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("weird make")

    assert result.eligible is None
    assert "Unknown make/model" in result.reason


def test_analyzer_raises_malformed_when_no_text_and_no_tool_use():
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response()

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_malformed_on_invalid_json():
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(_text_block("not valid json {{{"))

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_malformed_on_schema_violation():
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(
        _text_block(json.dumps({"vin": "123", "year": "not-a-number"}))
    )

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_malformed_on_max_tokens_truncation():
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(_text_block("{}"), stop_reason="max_tokens")

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_llm_call_error_on_api_error():
    mock_client = MagicMock()
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    mock_client.messages.create.side_effect = anthropic.APIConnectionError(request=request)

    with pytest.raises(LLMCallError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_malformed_after_exhausting_loop_iterations():
    """If the model keeps calling the tool forever instead of ever finishing, give up
    rather than looping indefinitely."""
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(_tool_use_block("check_warranty_coverage", {
        "vin": VIN, "make": "Chevrolet", "model": "Bolt EV",
        "year": 2022, "mileage": 12340, "part_number": "24299461",
    }), stop_reason="tool_use")

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_malformed_on_incomplete_tool_call_arguments():
    """The model's tool-call arguments are untrusted -- a missing required key must degrade
    gracefully (MalformedExtractionError), not crash with a raw TypeError."""
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(_tool_use_block("check_warranty_coverage", {
        "vin": VIN, "make": "Chevrolet", "model": "Bolt EV",
        "year": 2022, "mileage": 12340,
        # part_number missing
    }), stop_reason="tool_use")

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")


def test_analyzer_raises_malformed_on_wrong_typed_tool_call_arguments():
    """A wrong-typed argument (year as a string) should also degrade gracefully rather than
    crash with a raw TypeError from inside check_warranty_coverage's date arithmetic."""
    mock_client = MagicMock()
    mock_client.messages.create.return_value = _response(_tool_use_block("check_warranty_coverage", {
        "vin": VIN, "make": "Chevrolet", "model": "Bolt EV",
        "year": "not-a-year", "mileage": 12340, "part_number": "24299461",
    }), stop_reason="tool_use")

    with pytest.raises(MalformedExtractionError):
        AnthropicClaimAnalyzer(client=mock_client).extract_and_find_coverage("some RO text")
