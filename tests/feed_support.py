"""Synthetic publisher responses shared by the Home Assistant tests."""

from __future__ import annotations

from custom_components.free_library_events.api import BranchFeed
from custom_components.free_library_events.model import Event


def parsed_feed(*events: Event) -> BranchFeed:
    """Return a complete, date-ordered synthetic publisher response."""

    return BranchFeed(
        events=events,
        source_count=len(events),
        parsed_count=len(events),
        last_event_date=events[-1].event_date if events else None,
        ordered=True,
    )
