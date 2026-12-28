"""What the household's own calendar and forecast add to the weekly email."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .model import LIBRARY_TIME_ZONE, Event
from .programs import title_similarity

# Leaves room for a typing slip. Different storytimes are up to 0.83 alike.
SAME_TITLE = 0.9
# A longer entry marks a stay or a trip, not one appointment.
_LONGEST_CLASH = timedelta(hours=12)
_CONDITION_ICONS = {
    "clear-night": "☀️",
    "cloudy": "☁️",
    "exceptional": "⚠️",
    "fog": "🌫️",
    "hail": "🌨️",
    "lightning": "⛈️",
    "lightning-rainy": "⛈️",
    "partlycloudy": "⛅",
    "pouring": "🌧️",
    "rainy": "🌧️",
    "snowy": "🌨️",
    "snowy-rainy": "🌨️",
    "sunny": "☀️",
    "windy": "💨",
    "windy-variant": "💨",
}


@dataclass(frozen=True, slots=True)
class CalendarEntry:
    """One calendar entry in the library's wall time."""

    summary: str
    start: datetime
    end: datetime
    all_day: bool = False
    location: str = ""


@dataclass(frozen=True, slots=True)
class DayOffRule:
    """Which calendar entries mark a weekday off, for a person or for everyone."""

    match: str
    person: str = ""
    label: str = ""
    all_day: bool = False

    def marks(self, entry: CalendarEntry) -> bool:
        return (entry.all_day or not self.all_day) and bool(
            re.search(self.match, entry.summary, re.IGNORECASE)
        )


@dataclass(frozen=True, slots=True)
class DayOff:
    """The labels and people one day is off for."""

    labels: tuple[str, ...] = ()
    people: tuple[str, ...] = ()

    @property
    def tag(self) -> str:
        parts = list(self.labels)
        if len(self.people) == 1:
            parts.append(f"{self.people[0]}’s off")
        elif self.people:
            parts.append(_both(self.people))
        return _first_upper(_joined(parts))


@dataclass(frozen=True, slots=True)
class Household:
    """Facts read for one render; an empty one leaves the plain email."""

    entries: tuple[CalendarEntry, ...] = ()
    # The entries that take up time, so not the ones that mark a day off.
    busy: tuple[CalendarEntry, ...] = ()
    calendar_failed: bool = False
    days_off: Mapping[date, DayOff] = field(default_factory=dict)
    forecast: Mapping[date, tuple[str, float]] = field(default_factory=dict)


def _both(people: Sequence[str]) -> str:
    return "you’re both off" if len(people) == 2 else "everyone’s off"


def _first_upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def _joined(parts: Sequence[str]) -> str:
    """Join labels as one phrase, keeping the capital of a person's name."""

    return ", ".join(
        part if index == 0 or "’s off" in part else part[:1].lower() + part[1:]
        for index, part in enumerate(parts)
    )


def parse_entries(raw: Iterable[Mapping[str, Any]]) -> tuple[CalendarEntry, ...]:
    """Read Home Assistant's calendar response; all-day ends stay exclusive."""

    entries = []
    for item in raw:
        ends = []
        for key in ("start", "end"):
            value = str(item[key])
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is not None:
                moment = moment.astimezone(LIBRARY_TIME_ZONE).replace(tzinfo=None)
            ends.append(moment)
        entries.append(
            CalendarEntry(
                str(item.get("summary") or ""),
                ends[0],
                ends[1],
                len(str(item["start"])) == len("2026-01-01"),
                str(item.get("location") or ""),
            )
        )
    return tuple(entries)


def parse_forecast(raw: Iterable[Mapping[str, Any]]) -> dict[date, tuple[str, float]]:
    """Keep each day's daytime condition and high."""

    days: dict[date, tuple[str, float]] = {}
    for item in raw:
        if item.get("is_daytime") is False or item.get("temperature") is None:
            continue
        moment = datetime.fromisoformat(str(item["datetime"]))
        if moment.tzinfo is not None:
            moment = moment.astimezone(LIBRARY_TIME_ZONE)
        icon = _CONDITION_ICONS.get(str(item.get("condition")), "")
        days.setdefault(moment.date(), (icon, float(item["temperature"])))
    return days


def find_days_off(
    entries: Iterable[CalendarEntry], rules: Sequence[DayOffRule]
) -> dict[date, DayOff]:
    """Return the weekdays the rules find, labels and people in the rules' order."""

    found: dict[date, set[int]] = {}
    for entry in entries:
        for index, rule in enumerate(rules):
            if not rule.marks(entry):
                continue
            last = entry.end.date() - timedelta(days=1) if entry.all_day else None
            day = entry.start.date()
            while True:
                if day.weekday() < 5:
                    found.setdefault(day, set()).add(index)
                day += timedelta(days=1)
                if last is None or day > last:
                    break
    return {
        day: DayOff(
            tuple(
                dict.fromkeys(rules[i].label for i in sorted(hits) if rules[i].label)
            ),
            tuple(
                dict.fromkeys(rules[i].person for i in sorted(hits) if rules[i].person)
            ),
        )
        for day, hits in found.items()
    }


def _day_span(days: Sequence[date]) -> str:
    if len(days) == 5:
        return "all week"
    if len(days) == 1:
        return f"{days[0]:%A}"
    if (days[-1] - days[0]).days == len(days) - 1:
        return f"{days[0]:%a} - {days[-1]:%a}"
    return ", ".join(f"{day:%a}" for day in days)


def week_days_off(days_off: Mapping[date, DayOff], week_start: date) -> tuple[str, ...]:
    """Name the week's days off in the fewest phrases, the longest first."""

    days = [
        day
        for offset in range(5)
        if (day := week_start + timedelta(days=offset)) in days_off
    ]
    spans: dict[str, tuple[date, ...]] = {}
    for label in dict.fromkeys(x for day in days for x in days_off[day].labels):
        spans[label] = tuple(d for d in days if label in days_off[d].labels)
    people = dict.fromkeys(x for day in days for x in days_off[day].people)
    together: dict[tuple[date, ...], list[str]] = {}
    for person in people:
        own = tuple(d for d in days if person in days_off[d].people)
        together.setdefault(own, []).append(person)
    for own, names in together.items():
        spans[f"{names[0]}’s off" if len(names) == 1 else _both(names)] = own
    ordered = sorted(spans.items(), key=lambda item: (-len(item[1]), item[1]))
    return tuple(f"{label} {_day_span(own)}" for label, own in ordered)


def join_days_off(phrases: Sequence[str]) -> str:
    return _first_upper(_joined(phrases))


def on_calendar(
    event: Event, end: datetime, entries: Iterable[CalendarEntry]
) -> CalendarEntry | None:
    """Return the entry that already holds this outing, however it was typed."""

    street = event.branch.address.split(",", 1)[0].casefold()
    for entry in entries:
        if entry.start.date() != event.event_date:
            continue
        overlaps = entry.start < end and event.starts_at < entry.end
        if (overlaps or entry.all_day) and (
            title_similarity(entry.summary, event.title) >= SAME_TITLE
            or (not entry.all_day and street in entry.location.casefold())
        ):
            return entry
    return None


def clash(
    event: Event, end: datetime, entries: Iterable[CalendarEntry]
) -> CalendarEntry | None:
    """Return the first timed entry that overlaps the event."""

    overlapping = [
        entry
        for entry in entries
        if not entry.all_day
        and entry.end - entry.start <= _LONGEST_CLASH
        and entry.start < end
        and event.starts_at < entry.end
    ]
    return min(overlapping, key=lambda entry: entry.start, default=None)


def past_visits(
    title: str, entries: Iterable[CalendarEntry], known: Iterable[date], today: date
) -> int:
    """Count the past year's outings to a program, from the calendar and by hand."""

    earliest = today - timedelta(days=365)
    days = {
        entry.start.date()
        for entry in entries
        if title_similarity(entry.summary, title) >= SAME_TITLE
    } | set(known)
    return sum(earliest <= day < today for day in days)


def assumed_end(event: Event, minutes: int) -> datetime:
    """Return the stated end, or one only good enough to compare with a calendar."""

    return event.end_at or event.starts_at + timedelta(minutes=minutes)
