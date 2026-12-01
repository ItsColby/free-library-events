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
# Keyed by snapshot identity plus the three config inputs. Each value keeps the
# events tuple alive, so an id() match is always the same object. A refresh
# swaps the tuple, which changes the key.
_memo: dict[
    tuple[int, date, str, int],
    tuple[tuple[Event, ...], tuple[LibraryCalendarItem, ...]],
] = {}


def cached_calendar_items(
    events: tuple[Event, ...], config: Mapping[str, object]
) -> tuple[LibraryCalendarItem, ...]:
    """Return build_calendar_items(), classifying each snapshot only once."""

    key = (
        id(events),
        date.fromisoformat(str(config[CONF_BIRTH_DATE])),
        str(config[CONF_FILTER_MODE]),
        int(str(config[CONF_CALENDAR_DURATION])),
    )
    hit = _memo.get(key)
    if hit is not None and hit[0] is events:
        return hit[1]
    items = build_calendar_items(events, config)
    if len(_memo) >= _MEMO_LIMIT:
        del _memo[next(iter(_memo))]
    _memo[key] = (events, items)
    return items


def build_calendar_items(
    events: Iterable[Event], config: Mapping[str, object]
) -> tuple[LibraryCalendarItem, ...]:
    """Project normalized source events into deterministic calendar items."""

    birth_date = date.fromisoformat(str(config[CONF_BIRTH_DATE]))
    filter_mode = str(config[CONF_FILTER_MODE])
    duration = int(str(config[CONF_CALENDAR_DURATION]))
    items: list[LibraryCalendarItem] = []
    for event in events:
        if not event_is_active(event):
            continue
        fit = classify_event(event, birth_date)
        if not include_fit(fit, filter_mode):
            continue
        start, end = event_calendar_span(event, duration)
        if event.end_at:
            end_note = None
        else:
            end_note = (
                "No end time was found in the parsed feed. This calendar entry uses "
                f"{duration} minutes as a fallback; check the official listing for its duration."
            )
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
        description_parts.extend(
            [*related_link_lines(event), f"Official details: {details_url}"]
        )
        if end_note:
            description_parts.append(end_note)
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
    return tuple(sorted(items, key=lambda item: item.start))
