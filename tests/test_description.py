"""Pin text and links for representative publisher descriptions."""

import json
from pathlib import Path

import pytest

from custom_components.free_library_events.model import parse_description

_BASE_URL = "https://example.test/events/123"
_TRAILER = "07/25/26, 11:00 A.M. - Charles Santore Library"
_BASELINE = Path(__file__).parent / "fixtures" / "description_baseline.json"
_CASES = json.loads(_BASELINE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("raw_html", "expected_text", "expected_links"),
    [row[1:] for row in _CASES],
    ids=[row[0] for row in _CASES],
)
def test_description_matches_captured_projections(
    raw_html: str,
    expected_text: str,
    expected_links: list[list[str]],
) -> None:
    body = parse_description(raw_html, _TRAILER, _BASE_URL)

    assert body.text == expected_text
    assert [[link.label, link.url] for link in body.links] == expected_links
