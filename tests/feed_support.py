"""Synthetic publisher responses shared by the Home Assistant tests."""

from __future__ import annotations

from custom_components.free_library_events.api import BranchFeed


def empty_feed() -> BranchFeed:
    """Return a complete empty publisher response."""

    return BranchFeed(
        events=(),
        source_count=0,
        parsed_count=0,
        last_event_date=None,
        ordered=True,
    )
