"""Synthetic builders shared by integration tests."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, time, timedelta
from html import escape
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.free_library_events.api import BranchFeed, LibraryClient
from custom_components.free_library_events.const import (
    CONF_BIRTH_DATE,
    CONF_BRANCHES,
    CONF_CALENDAR_DURATION,
    CONF_CHILD_NAME,
    CONF_FILTER_MODE,
    CONF_SCAN_INTERVAL,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
)
from custom_components.free_library_events.coordinator import LibraryDataCoordinator
from custom_components.free_library_events.email_memory import EmailMemory
from custom_components.free_library_events.model import (
    BRANCHES,
    Branch,
    Description,
    Event,
    parse_description,
)

PROFILE_INPUT = {
    CONF_CHILD_NAME: "Avery",
    CONF_BIRTH_DATE: "2025-01-15",
}
BEHAVIOR_INPUT = {
    CONF_BRANCHES: ["SWK", "IND", "CEN", "PCI"],
    CONF_FILTER_MODE: "Recommended",
    CONF_CALENDAR_DURATION: 60,
    CONF_SCAN_INTERVAL: 21600,
}
USER_INPUT = PROFILE_INPUT | BEHAVIOR_INPUT

_EVENT = Event(
    title="Community Program",
    event_date=date(2026, 9, 17),
    start_time=time(10),
    body=Description(),
    link="https://example.test/community-program",
    image_url="",
    branch=BRANCHES["CEN"],
    age_categories=("School Age",),
)


def make_event(
    event: Event = _EVENT,
    *,
    description: str | None = None,
    raw_html: str | None = None,
    **overrides: Any,
) -> Event:
    if raw_html is None and description is not None:
        raw_html = escape(description)
    if raw_html is not None:
        branch = overrides.get("branch", event.branch)
        link = overrides.get("link", event.link)
        overrides["body"] = parse_description(
            raw_html, base_url=link or branch.calendar_url
        )
    return replace(event, **overrides)


def make_config_entry(
    *,
    data: dict[str, Any] = PROFILE_INPUT,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Free Library Events",
        unique_id=DOMAIN,
        data=data,
        options={CONF_BRANCHES: BEHAVIOR_INPUT[CONF_BRANCHES], **(options or {})},
        version=1,
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
    )


def make_coordinator(
    hass: HomeAssistant,
    entry: ConfigEntry,
    client: LibraryClient,
    *,
    branches: Sequence[Branch] = (BRANCHES["SWK"],),
    birth_date: date = date(2025, 1, 15),
) -> LibraryDataCoordinator:
    return LibraryDataCoordinator(
        hass,
        entry,
        client,
        branches,
        birth_date,
        timedelta(hours=6),
        EmailMemory(hass),
    )


def parsed_feed(*events: Event) -> BranchFeed:
    """Return a complete, date-ordered synthetic publisher response."""

    return BranchFeed(
        events=events,
        source_count=len(events),
        parsed_count=len(events),
        last_event_date=events[-1].event_date if events else None,
        ordered=True,
    )
