"""Exercise JSON extraction and truncation recovery for model responses."""

import pytest

from core.parsers import parse_json_array, parse_json_object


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
