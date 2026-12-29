"""The days off and the forecast the household adds to the weekly email."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .model import LIBRARY_TIME_ZONE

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


@dataclass(frozen=True, slots=True)
class DayOffRule:
    """Which calendar entries mark a weekday off, and what the email calls it."""

    match: str
    label: str

    def marks(self, entry: CalendarEntry) -> bool:
        return bool(re.search(self.match, entry.summary, re.IGNORECASE))


@dataclass(frozen=True, slots=True)
class Household:
    """Facts read for one render; an empty one leaves the plain email."""

    calendar_failed: bool = False
    # The labels each weekday off carries, in the rules' order.
    days_off: Mapping[date, tuple[str, ...]] = field(default_factory=dict)
    forecast: Mapping[date, tuple[str, float]] = field(default_factory=dict)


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
    entries: Iterable[CalendarEntry], rules: Iterable[DayOffRule]
) -> dict[date, tuple[str, ...]]:
    """Return the labels of each weekday the rules find."""

    entries = tuple(entries)
    found: dict[date, dict[str, None]] = {}
    for rule in rules:
        for entry in filter(rule.marks, entries):
            day = entry.start.date()
            while datetime.combine(day, datetime.min.time()) < entry.end:
                if day.weekday() < 5:
                    found.setdefault(day, {})[rule.label] = None
                day += timedelta(days=1)
    return {day: tuple(labels) for day, labels in found.items()}


def _day_span(days: tuple[date, ...]) -> str:
    if len(days) == 5:
        return "all week"
    if len(days) == 1:
        return f"{days[0]:%A}"
    if (days[-1] - days[0]).days == len(days) - 1:
        return f"{days[0]:%a} - {days[-1]:%a}"
    return ", ".join(f"{day:%a}" for day in days)


def week_days_off(
    days_off: Mapping[date, tuple[str, ...]], week_start: date
) -> tuple[str, ...]:
    """Name the week's days off in one line for each label, the longest first."""

    days = [
        day
        for offset in range(5)
        if (day := week_start + timedelta(days=offset)) in days_off
    ]
    labels = dict.fromkeys(label for day in days for label in days_off[day])
    spans = [
        (label, tuple(day for day in days if label in days_off[day]))
        for label in labels
    ]
    spans.sort(key=lambda item: (-len(item[1]), item[1]))
    return tuple(f"{label} {_day_span(own)}" for label, own in spans)
