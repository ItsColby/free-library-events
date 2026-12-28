"""Locations, official links and calendar URLs shared by email and calendars."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Sequence

from .model import (
    AGE_CATEGORY_ORDER,
    TIMEZONE,
    Branch,
    Event,
    event_calendar_span,
    format_calendar_timestamp,
    has_positive_claim,
)

MAX_DISPLAY_TITLE_LENGTH = 180
MAX_CALENDAR_DETAILS_CHARS = 1_200
MAX_CALENDAR_URL_LENGTH = 4_096


_CONDITIONAL_LOCATION_LABEL = "Location depends on weather"
_CONDITIONAL_LOCATION_DETAILS = (
    f"{_CONDITIONAL_LOCATION_LABEL}; check the official listing"
)
_WEATHER_LOCATION_CONDITION_RE = re.compile(
    r"\b(?:cooler|warmer) weather\b|"
    r"\b(?:if|when|in(?: case of)?|during)\s+(?:the\s+)?"
    r"(?:(?:unfavorable|inclement|bad|rainy|cold|hot|wet)\s+)?weather\b|"
    r"\b(?:depending on|based on) (?:the )?weather\b|"
    r"\bif it rains\b|\bin case of rain\b",
    re.IGNORECASE,
)
_WEATHER_LOCATION_SUBJECT = (
    r"(?:we(?:['\u2019]ll)?|it(?:['\u2019]ll)?|"
    r"(?:(?:the|this|our)\s+)?(?:program|event|storytime))"
)
_WEATHER_LOCATION_MOVE = (
    rf"\b{_WEATHER_LOCATION_SUBJECT}\s+(?:(?:will|may|might|could|can)\s+)?(?:be\s+)?"
    r"(?:moves?|moved|relocat(?:e|es|ed))\s+"
    r"(?:(?:the\s+)?(?:event|program|storytime)\s+)?"
    r"(?:indoors?|outdoors?|inside|outside|to|into)\b"
)
_WEATHER_LOCATION_SETTING = (
    rf"\b{_WEATHER_LOCATION_SUBJECT}\s+(?:(?:will|may|might|could|can)\s+)?"
    r"(?:meet|gather|stay|be|is|are|held|(?:take|takes) place|"
    r"have (?:the )?(?:storytime|program|event))\s+(?:held\s+)?"
    r"(?:indoors?|outdoors?|inside|outside|in|at)\b"
)


def event_location_note(event: Event) -> str:
    """Explain a conditional physical venue, excluding cancellation-only wording."""

    if event.modality == "online":
        return ""
    for clause in re.split(
        r"[.!;\n]+|\b(?:but|however)\b",
        f"{event.title}\n{event.description}",
        flags=re.IGNORECASE,
    ):
        conditional_weather = _WEATHER_LOCATION_CONDITION_RE.search(clause)
        if not (
            conditional_weather or re.search(r"\bweather\b", clause, re.IGNORECASE)
        ) or re.search(r"\bregardless of (?:the )?weather\b", clause, re.IGNORECASE):
            continue
        if (
            conditional_weather
            and has_positive_claim(_WEATHER_LOCATION_SETTING, clause)
        ) or (
            (
                conditional_weather
                or re.search(r"\b(?:may|might|could)\b", clause, re.IGNORECASE)
            )
            and has_positive_claim(_WEATHER_LOCATION_MOVE, clause)
        ):
            return f"{_CONDITIONAL_LOCATION_DETAILS} before traveling."
    return ""


def event_calendar_location(event: Event) -> str:
    """Return a precise address or a truthful online/conditional location label."""

    if event.modality == "online":
        return "Online"
    if event_location_note(event):
        location = _CONDITIONAL_LOCATION_DETAILS
    elif event.venue:
        location = f"{event.venue}, Philadelphia, PA"
    else:
        room = f", {event.room}" if event.room else ""
        location = f"{event.branch.name}{room}, {event.branch.address}"
    return f"{location} (hybrid)" if event.modality == "hybrid" else location


def related_link_lines(event: Event) -> list[str]:
    """Format related links from the RSS description as plain text."""

    unique_links = dict.fromkeys((link.label, link.url) for link in event.links)
    return [f"Related: {label}: {url}" for label, url in unique_links]


def event_details_url(event: Event) -> str:
    """Return the event page or the closest official calendar fallback."""

    return event.link or event.branch.calendar_url


def google_calendar_url(
    event: Event,
    duration_minutes: int,
    *,
    compact: bool = False,
) -> str:
    """Return a bounded creation URL, or omit it if required context cannot fit."""

    start, end = event_calendar_span(event, duration_minutes)
    location_note = event_location_note(event)
    context_parts = (
        [location_note, f"Hosted by {event.branch.name}"] if location_note else []
    )
    required_parts = [f"Official event details: {event_details_url(event)}"]
    if event.end_at is None:
        required_parts.append(
            "No end time was found in the parsed feed. This link uses "
            f"{duration_minutes} minutes as a fallback; check the listing before saving."
        )
    parameters = {
        "action": "TEMPLATE",
        "text": bounded_text(event.title, MAX_DISPLAY_TITLE_LENGTH),
        "dates": f"{format_calendar_timestamp(start)}/{format_calendar_timestamp(end)}",
        "ctz": TIMEZONE,
        "location": event_calendar_location(event),
        "details": "",
    }
    base = "https://calendar.google.com/calendar/render?"

    def render_url(description: str, links: Sequence[str] = ()) -> str:
        parameters["details"] = "\n\n".join(
            part
            for part in (*context_parts, description, *links, *required_parts)
            if part
        )
        return base + urllib.parse.urlencode(parameters)

    url = render_url("")
    if len(url) > MAX_CALENDAR_URL_LENGTH:
        return ""
    if compact:
        return url

    description = bounded_text(event.description, MAX_CALENDAR_DETAILS_CHARS)
    url = render_url(description)
    while len(url) > MAX_CALENDAR_URL_LENGTH and description:
        overflow = len(url) - MAX_CALENDAR_URL_LENGTH
        description = bounded_text(
            description, max(0, len(description) - overflow - 32)
        )
        url = render_url(description)
    links: list[str] = []
    for link in related_link_lines(event):
        candidate = render_url(description, (*links, link))
        if len(candidate) > MAX_CALENDAR_URL_LENGTH:
            break
        links.append(link)
        url = candidate
    return url


def _maps_search_url(query: str) -> str:
    return "https://www.google.com/maps/search/?" + urllib.parse.urlencode(
        {"api": "1", "query": query}
    )


def directions_url(branch: Branch) -> str:
    return _maps_search_url(f"{branch.name}, {branch.address}")


def event_directions_url(event: Event) -> str:
    """Return directions only when the physical destination is not conditional."""

    if event.modality == "online" or event_location_note(event):
        return ""
    if not event.venue:
        return directions_url(event.branch)
    return _maps_search_url(f"{event.venue}, Philadelphia, PA")


def bounded_text(value: str, maximum: int) -> str:
    """Shorten display text at a word boundary and mark the omission."""

    normalized = " ".join(value.split())
    if len(normalized) <= maximum:
        return normalized
    if maximum <= 1:
        return "\N{HORIZONTAL ELLIPSIS}" if maximum else ""
    clipped = normalized[: maximum - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
    clipped = (clipped or normalized[: maximum - 1]).rstrip()
    return clipped + "\N{HORIZONTAL ELLIPSIS}"


def event_age_categories(event: Event) -> tuple[str, ...]:
    """Return every published age category in stable display order."""

    return tuple(
        sorted(
            dict.fromkeys(event.age_categories),
            key=lambda category: AGE_CATEGORY_ORDER.get(
                category, len(AGE_CATEGORY_ORDER)
            ),
        )
    )
