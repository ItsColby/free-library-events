"""Pin text, links, and email HTML for representative publisher descriptions."""

import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from custom_components.free_library_events.email_render import (
    clip,
    clip_text,
    render_description,
)
from custom_components.free_library_events.model import parse_description

_BASE_URL = "https://example.test/events/123"
_TRAILER = "07/25/26, 11:00 A.M. - Charles Santore Library"
_BASELINE = Path(__file__).parent / "fixtures" / "description_baseline.json"
_CASES = json.loads(_BASELINE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("raw_html", "expected_text", "expected_links", "expected_html"),
    [row[1:] for row in _CASES],
    ids=[row[0] for row in _CASES],
)
def test_description_matches_captured_projections(
    raw_html: str,
    expected_text: str,
    expected_links: list[list[str]],
    expected_html: str,
) -> None:
    body = parse_description(raw_html, _TRAILER, _BASE_URL)

    assert body.text == expected_text
    assert [[link.label, link.url] for link in body.links] == expected_links
    assert render_description(body) == expected_html


@pytest.mark.parametrize(
    ("maximum", "expected_text", "truncated"),
    [
        (0, "", True),
        (1, "…", True),
        (4, "Fir…", True),
        (10, "First…", True),
        (16, "First, next part", False),
    ],
)
def test_clip_description_at_normalized_word_boundary(
    maximum: int, expected_text: str, truncated: bool
) -> None:
    body = parse_description("<p><strong>First,</strong></p><p>next part</p>")

    excerpt, was_truncated = clip(body, maximum)

    assert " ".join(excerpt.text.split()) == expected_text
    assert was_truncated is truncated


class _ExcerptMarkup(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.open_tags: list[str] = []
        self.hrefs: list[str | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        if tag != "br":
            self.open_tags.append(tag)
        if tag == "a":
            self.hrefs.append(dict(attrs).get("href"))

    def handle_endtag(self, tag: str) -> None:
        assert self.open_tags and self.open_tags.pop() == tag


@pytest.mark.parametrize(
    ("raw_html", "maximum", "tags", "hrefs"),
    [
        pytest.param(
            '<p><a href="/x">Register for the event</a></p>',
            10,
            ["p", "a"],
            ["https://example.test/x"],
            id="inside link text",
        ),
        pytest.param(
            "<strong>Strong emphasis</strong>",
            5,
            ["p", "strong"],
            [],
            id="inside strong",
        ),
        pytest.param("<p>First<br>second part</p>", 7, ["p"], [], id="at line break"),
        pytest.param(
            "<p>First<br>second part</p>", 14, ["p", "br"], [], id="after line break"
        ),
        pytest.param(
            "<p>First</p><p>second part</p>", 7, ["p"], [], id="at paragraph break"
        ),
        pytest.param(
            "<p>First</p><p>second part</p>",
            14,
            ["p", "p"],
            [],
            id="after paragraph break",
        ),
        pytest.param(
            "<p>Tom &amp;amp; Jerry comes</p>",
            11,
            ["p"],
            [],
            id="double escaped entity",
        ),
        pytest.param(
            "<ul><li>" * 160 + "Nested text continues" + "</li></ul>" * 160,
            8,
            ["ul", "li"] * 160,
            [],
            id="deeply nested lists",
        ),
    ],
)
def test_clip_description_balances_markup(
    raw_html: str, maximum: int, tags: list[str], hrefs: list[str]
) -> None:
    body = parse_description(raw_html, base_url=_BASE_URL)

    excerpt, was_truncated = clip(body, maximum)
    markup = _ExcerptMarkup()
    markup.feed(render_description(excerpt))
    markup.close()

    assert was_truncated
    assert (" ".join(excerpt.text.split()), was_truncated) == clip_text(
        body.text, maximum
    )
    assert not markup.open_tags
    assert markup.tags == tags
    assert markup.hrefs == hrefs
    assert [link.url for link in excerpt.links] == hrefs
