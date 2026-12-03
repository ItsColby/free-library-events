"""Deterministic age-filtered calendar event projection."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from .const import (
    CONF_BIRTH_DATE,
    CONF_CALENDAR_DURATION,
    CONF_FILTER_MODE,
)
from .email_render import (
    event_age_categories,
    event_calendar_location,
    event_details_url,
    event_location_note,
    related_link_lines,
)
from .matching import classify_event, include_fit
from .model import Event, event_calendar_span, event_identity, event_is_active


@dataclass(frozen=True, slots=True)
class LibraryCalendarItem:
    """One filtered event shared by the HA calendar and iCalendar feed."""

    start: datetime
    end: datetime
    summary: str
    description: str
    location: str
    uid: str
    url: str


_MEMO_LIMIT = 8
# Retain the events tuple so its id cannot be reused while cached.
_memo: dict[
    tuple[int, date, str, int],
    tuple[tuple[Event, ...], tuple[LibraryCalendarItem, ...]],
] = {}


def build_calendar_items(
    events: Iterable[Event], config: Mapping[str, object]
) -> tuple[LibraryCalendarItem, ...]:
    """Project calendar items once per source snapshot and matching settings."""

    birth_date = date.fromisoformat(str(config[CONF_BIRTH_DATE]))
    filter_mode = str(config[CONF_FILTER_MODE])
    duration = int(str(config[CONF_CALENDAR_DURATION]))
    snapshot = tuple(events)
    key = id(snapshot), birth_date, filter_mode, duration
    if (hit := _memo.get(key)) is not None:
        return hit[1]

    items: list[LibraryCalendarItem] = []
    for event in snapshot:
        if not event_is_active(event):
            continue
        fit = classify_event(event, birth_date)
        if not include_fit(fit, filter_mode):
            continue
        start, end = event_calendar_span(event, duration)
        details_url = event_details_url(event)
        description_parts = [event.description]
        categories = event_age_categories(event)
        if categories:
            description_parts.append(f"Library age listing: {' · '.join(categories)}")
        location_note = event_location_note(event)
        if location_note:
            description_parts.append(location_note)
        if (event.venue or location_note) and event.modality != "online":
            description_parts.append(f"Hosted by {event.branch.name}")
        description_parts.extend(related_link_lines(event))
        description_parts.append(f"Official details: {details_url}")
        if not event.end_at:
            description_parts.append(
                "No end time was found in the parsed feed. This calendar entry uses "
                f"{duration} minutes as a fallback; check the official listing for its duration."
            )
        items.append(
            LibraryCalendarItem(
                start=start,
                end=end,
                summary=event.title,
                description="\n\n".join(description_parts),
                location=event_calendar_location(event),
                uid=event_identity(event),
                url=details_url,
            )
        )
    projected = tuple(sorted(items, key=lambda item: item.start))
    if len(_memo) >= _MEMO_LIMIT:
        del _memo[next(iter(_memo))]
    _memo[key] = (snapshot, projected)
    return projected
