"""Exercise JSON extraction and truncation recovery for model responses."""

import json
from unittest.mock import patch

import pytest

from core.parsers import parse_json_array, parse_json_object


def test_direct_object_parse() -> None:
    """Decode a valid object once, without retrying via text extraction."""
    raw = '{"shot": 1}'
    with patch("core.parsers.json", wraps=json) as decoder:
        assert parse_json_object(raw) == {"shot": 1}
    decoder.loads.assert_called_once_with(raw)


def test_direct_array_parse() -> None:
    """Decode a valid array once, without retrying via text extraction."""
    raw = '[{"shot": 1}]'
    with patch("core.parsers.json", wraps=json) as decoder:
        assert parse_json_array(raw) == [{"shot": 1}]
    decoder.loads.assert_called_once_with(raw)


@pytest.mark.parametrize(
    "wrapper",
    [
        pytest.param("{}", id="plain"),
        pytest.param("  ```json\n{}\n```  ", id="json-fence"),
        pytest.param("```\n{}\n```", id="bare-fence"),
        pytest.param("Result:\n{}\nEnd of response.", id="surrounding-text"),
    ],
)
def test_complete_json(wrapper: str) -> None:
    """Read multiline objects and arrays without losing nested fields."""
    raw = '{\n  "title": "夜景",\n  "shots": [1, 2]\n}'
    expected = {"title": "夜景", "shots": [1, 2]}

    assert parse_json_object(wrapper.format(raw)) == expected
    assert parse_json_array(wrapper.format(f"[{raw}]")) == [expected]


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param('[{"shot": 1}, {"shot": 2}', id="missing-bracket"),
        pytest.param(
            '```json\n[{"shot": 1}, {"shot": 2}, {"title": "unfinished',
            id="unfinished-last-entry",
        ),
    ],
)
def test_truncated_array(raw: str) -> None:
    """Keep the complete entries of a truncated array in their original order."""
    assert parse_json_array(raw) == [{"shot": 1}, {"shot": 2}]


def test_truncated_first_entry() -> None:
    """Return no entries if the response ends inside the first array item."""
    assert parse_json_array('[{"title": "unfinished') == []


def test_truncated_object() -> None:
    """Recover the last complete field when the closing brace is missing."""
    raw = 'Result: {"shot": 1, "title": "Night",'
    assert parse_json_object(raw) == {"shot": 1, "title": "Night"}


def test_unclosed_string() -> None:
    """Close an empty string value without discarding earlier fields."""
    raw = '{"shot": 1, "title": "'
    assert parse_json_object(raw) == {"shot": 1, "title": ""}


def test_unclosed_string_with_text() -> None:
    """Preserve the text received before the response was cut off."""
    raw = '{"shot": 1, "title": "Night'
    assert parse_json_object(raw) == {"shot": 1, "title": "Night"}


def test_unclosed_string_with_escapes() -> None:
    raw = r'Result: {"title": "夜景, \"Ночь\" }'
    assert parse_json_object(raw) == {"title": '夜景, "Ночь" }'}
    assert parse_json_object('{"title": "Night\\') == {"title": "Night"}


@pytest.mark.parametrize("number", ["5", "5.", "5e-"])
def test_complete_fields_before_truncated_number(number: str) -> None:
    """Keep earlier fields even when the final number may be incomplete."""
    raw = '{"shot": 1, "title": "Night", "duration": ' + number
    assert parse_json_object(raw) == {"shot": 1, "title": "Night"}


def test_truncated_array_with_nested_object() -> None:
    """Keep complete items when the unfinished item contains a nested object."""
    raw = '[{"shot": 1}, {"meta": {"x": 1}, "title": "cut'
    assert parse_json_array(raw) == [{"shot": 1}]


def test_truncated_array_ignores_braces_in_text() -> None:
    raw = 'Shots: [ {"title": "}, {"},\n {"meta": {"x": 1}, "title": "cut }'
    assert parse_json_array(raw) == [{"title": "}, {"}]
    assert parse_json_array('[{"meta": {"x": 1}') == []


def test_recovery_does_not_pick_one_of_several_complete_containers() -> None:
    assert parse_json_object('[{"image_prompt": "raw", "shot": 1}, {"shot": 2}]') == {}
    assert parse_json_array('{"a": [{"shot": 1}], "b": [{"shot": 2}]}') == []


def test_invalid_closed_replies_are_not_truncations() -> None:
    assert parse_json_object('{"has_artifacts": false, "confidence": 1, "detail": bad}') == {}
    assert parse_json_array('[{"shot": 1}, {"shot": bad}]') == []


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("", id="empty"),
        pytest.param("  \n\t", id="whitespace"),
        pytest.param("null", id="json-null"),
        pytest.param("<html>Unavailable</html>", id="non-json-response"),
        pytest.param('[{"shot": }]', id="invalid-value"),
    ],
)
def test_unusable_input(raw: str) -> None:
    """Return the appropriate empty container when recovery fails."""
    assert parse_json_object(raw) == {}
    assert parse_json_array(raw) == []
