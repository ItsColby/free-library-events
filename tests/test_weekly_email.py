"""What the weekly email says about synthetic weeks, households, and programs."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from custom_components.free_library_events import digest, email_render
from custom_components.free_library_events.household import (
    CalendarEntry,
    DayOffRule,
    Household,
    find_days_off,
    parse_entries,
    parse_forecast,
)
from custom_components.free_library_events.letter_widths import text_width
from custom_components.free_library_events.model import BRANCHES, Event
from custom_components.free_library_events.programs import (
    ProgramCard,
    review_programs,
)
from tests.support import make_event

_SUNDAY = date(2027, 1, 3)
_MONDAY = date(2027, 1, 4)
_SATURDAY = date(2027, 1, 9)
_SETTINGS = digest.EmailSettings(
    child_name="Avery",
    birth_date=date(2025, 12, 1),
    filter_mode="Recommended",
    leeway_months=6,
    duration_minutes=60,
    longest_walk=30,
)
_STORYTIME = make_event(
    title="Baby Storytime",
    event_date=_MONDAY,
    start_time=time(10, 30),
    description="Stories and songs for babies.",
    link="https://example.test/storytime",
    branch=BRANCHES["SWK"],
    age_categories=("Baby",),
)
_MUSIC = replace(
    _STORYTIME,
    title="Music with Sam",
    event_date=_SATURDAY,
    start_time=time(11),
    link="https://example.test/music",
)


def _render(
    events: Sequence[Event],
    *,
    favorites: tuple[str, ...] = (),
    **facts: Any,
) -> dict[str, Any]:
    settings = replace(_SETTINGS, extra_favorites=favorites)
    selection = digest.select_digest_events(
        events,
        birth_date=settings.birth_date,
        filter_mode=settings.filter_mode,
        leeway_months=settings.leeway_months,
        week_start=_MONDAY,
        week_end=_MONDAY + timedelta(days=6),
    )
    return digest.build_digest(
        settings=settings,
        facts=digest.EmailFacts(**facts),
        events=events,
        selection=selection,
        reference_date=_SUNDAY,
        source_counts={},
    )


def _entry(summary: str, day: date, start: int, end: int) -> CalendarEntry:
    midnight = datetime.combine(day, time())
    return CalendarEntry(
        summary, midnight + timedelta(hours=start), midnight + timedelta(hours=end)
    )


def test_a_favorite_leads_the_subject_and_an_ordinary_week_names_the_child() -> None:
    events = (_STORYTIME, _MUSIC)

    assert (
        _render(events)["subject"] == "📚 Avery’s Library Dates: 2 events, Jan 4 - 10"
    )
    favorite = _render(events, favorites=("music with sam",))
    assert favorite["subject"] == "💗 Music with Sam Sat 11 AM + 1 more, Jan 4 - 10"
    assert "💗" in favorite["html"]


def test_canceled_and_full_events_stay_listed_without_a_calendar_button() -> None:
    payload = _render(
        (
            replace(_STORYTIME, title="CANCELLED: Baby Storytime"),
            replace(_MUSIC, title="Music with Sam (Full)"),
        )
    )

    assert "1 event" in payload["subject"]
    assert "Canceled" in payload["html"] and "Full" in payload["html"]
    assert "CANCELLED" not in payload["html"]
    assert "calendar.google.com" not in payload["html"]


def test_an_empty_week_says_so() -> None:
    payload = _render(())

    assert "No library events match Avery this week" in payload["html"]
    assert payload["metadata"]["included_count"] == 0


def test_a_listing_cannot_put_markup_in_the_email() -> None:
    payload = _render(
        (
            replace(
                make_event(_STORYTIME, description="<b>Songs</b> & <i>stories</i>."),
                title='<img src="x"> & "Friends"',
            ),
        ),
        favorites=('<img src="x"> & "Friends"',),
    )

    assert "<img" not in payload["html"]
    assert "<b>Songs" not in payload["html"]
    assert "&lt;img" in payload["html"]


@pytest.mark.parametrize(
    ("travel", "expected"),
    [((12, 4), "12 min"), ((45, 9), "9 min"), ((45, None), "45 min")],
)
def test_travel_shows_the_walk_only_up_to_the_longest_one(
    travel: tuple[int, int | None], expected: str
) -> None:
    html = _render((_STORYTIME,), travel={"SWK": travel})["html"]

    assert expected in html
    assert ("🚗" in html) is (expected == "9 min")
    assert "openrouteservice" in html


def test_travel_is_left_out_for_an_event_held_elsewhere() -> None:
    html = _render(
        (replace(_STORYTIME, venue="Sister Cities Park"),), travel={"SWK": (12, 4)}
    )["html"]

    assert "12 min" not in html
    assert "openrouteservice" not in html


def test_the_household_calendar_gives_only_labeled_days_off() -> None:
    rules = (DayOffRule("closed", "No daycare"),)
    entries = (
        CalendarEntry(
            "Daycare closed",
            datetime(2027, 1, 8),  # noqa: DTZ001
            datetime(2027, 1, 12),  # noqa: DTZ001
        ),
        _entry("Daycare closed", _MONDAY, 8, 41),
        _entry("Dentist", _MONDAY, 11, 12),
        _entry("Music with Sam", _SATURDAY, 11, 12),
    )
    days_off = find_days_off(entries, rules)
    off = ("No daycare",)
    assert days_off == dict.fromkeys(
        (_MONDAY, date(2027, 1, 5), date(2027, 1, 8), date(2027, 1, 11)), off
    )

    html = _render(
        (_STORYTIME, _MUSIC),
        household=Household(days_off=days_off, forecast={_MONDAY: ("🌧️", 41.6)}),
    )["html"]

    assert "🏡 No daycare Mon, Tue, Fri" in html
    assert "42°" in html
    assert "Dentist" not in html


@pytest.mark.parametrize("ends", [None, time(11, 30)])
def test_the_text_beside_a_photo_has_room_on_the_phone(ends: time | None) -> None:
    # As drawn by Gmail on the phone: 14 px bold, inside a card 364 px wide.
    assert text_width("11:30 AM", 14, bold=True) >= 65
    url = "https://libwww.freelibrary.org/a.jpg"
    event = replace(_STORYTIME, image_url=url)
    html = _render(
        (event,),
        cards=(ProgramCard("Baby Storytime", ends=ends),),
        photos={url: email_render.EmailPhoto("cid:event-01.jpg", 1.0)},
    )["html"]

    photo = int(re.findall(r'<img [^>]*width="(\d+)"', html)[0])
    shown = "10:30 - 11:30 AM" if ends else "10:30 AM"
    beside = text_width(shown, 14, bold=True)
    if not ends:
        beside += text_width("+ Calendar", 13, bold=True) + 34
    assert 120 <= photo <= 340 - 12 - beside
    # The button starts its own line only when the time leaves it no room.
    assert (f"{shown}</b></div>" in html) is bool(ends)


def test_an_exhibit_keeps_its_photo_beside_long_ages_and_an_end_date() -> None:
    url = "https://libwww.freelibrary.org/a.jpg"
    event = make_event(
        _STORYTIME,
        title="Exhibit",
        description="Through January 31.",
        age_categories=("Toddler", "Preschool", "School Age"),
        image_url=url,
    )
    html = _render(
        (event,),
        travel={"SWK": (45, 9)},
        photos={url: email_render.EmailPhoto("cid:event-01.jpg", 1.5)},
    )["html"]
    assert "Through Jan 31" in html and "Toddler - School Age" in html
    assert int(re.findall(r'<img [^>]*width="(\d+)"', html)[0]) >= 150


def test_an_unreadable_calendar_is_disclosed() -> None:
    payload = _render((_STORYTIME,), household=Household(calendar_failed=True))

    for body in (payload["html"], payload["message"]):
        assert "Calendar unavailable, days off not shown" in body
    assert payload["metadata"]["calendar_available"] is False


def test_a_program_card_yields_when_its_listing_changes() -> None:
    card = ProgramCard("Baby Storytime", text="Bounces with Kim.", needs=("songs",))
    changed = make_event(_STORYTIME, description="Now a puppet show for babies.")

    html = _render((_STORYTIME,), cards=(card,))["html"]
    assert "Bounces with&nbsp;Kim." in html and "Stories and songs" not in html
    html = _render((changed,), cards=(card,))["html"]
    assert "Bounces" not in html and "puppet" in html


def test_program_notices_name_what_stopped_and_what_became_regular() -> None:
    cards = (ProgramCard("Music with Sam"), ProgramCard("Puppet Hour"))
    events = tuple(
        replace(_STORYTIME, event_date=_MONDAY + timedelta(weeks=week))
        for week in range(3)
    )

    notices, seen = review_programs(events, cards, {}, _MONDAY, lambda _: True)
    assert notices.stopped == ()
    assert notices.new == ("Baby Storytime at Charles Santore Library",)

    later = _MONDAY + timedelta(weeks=4)
    listed = (replace(_MUSIC, event_date=later),)
    notices, _seen = review_programs(listed, cards, seen, later, lambda _: True)
    assert notices.stopped == ("Puppet Hour",)
    assert notices.new == ()

    # A far-off date that is withdrawn doesn't put off the notice.
    _notices, seen = review_programs(listed, cards, {}, _MONDAY, lambda _: True)
    notices, _seen = review_programs((), cards, seen, later, lambda _: True)
    assert notices.stopped == ("Music with Sam", "Puppet Hour")
    notices, _seen = review_programs(events, cards, {}, _MONDAY, lambda _: False)
    assert notices.new == ()


def test_later_weeks_list_plans_and_count_the_weekday_regulars() -> None:
    regular = tuple(
        replace(_STORYTIME, event_date=_MONDAY + timedelta(weeks=week))
        for week in range(6)
    )
    outing = replace(_MUSIC, event_date=date(2027, 1, 16))
    html = _render((*regular, outing))["html"]

    assert "Next weekend event: Sat, Jan 16" in html
    assert "1 weekday regular, in next Sunday’s email" in html
    assert "Music with Sam" in html
    assert "Next weekend event" not in _render((_MUSIC, outing))["html"]


def test_an_oversized_week_still_lists_every_event() -> None:
    events = tuple(
        replace(
            _STORYTIME,
            title=f"Baby Storytime {index}",
            link=f"https://example.test/{index}/",
            start_time=time(9, index % 60),
            event_date=_MONDAY + timedelta(days=index % 5),
        )
        for index in range(120)
    )
    payload = _render(events)

    assert payload["metadata"]["html_bytes"] > digest.MAX_DIGEST_HTML_BYTES
    for body in (payload["html"], payload["message"]):
        assert all(event.link in body for event in events)


def test_a_card_end_is_ignored_once_the_program_starts_after_it() -> None:
    card = ProgramCard("Baby Storytime", ends=time(11, 30))

    ends = card.end_at(replace(_STORYTIME, start_time=time(10, 30)))
    assert ends is not None and ends.time() == time(11, 30)
    assert card.end_at(replace(_STORYTIME, start_time=time(12, 0))) is None


def test_photos_come_only_from_the_supplied_sources() -> None:
    url = "https://libwww.freelibrary.org/a.jpg"
    event = replace(_STORYTIME, image_url=url)

    assert "<img" not in _render((event,))["html"]
    html = _render(
        (event,), photos={url: email_render.EmailPhoto("cid:event-01.jpg", 0.7)}
    )["html"]
    assert 'src="cid:event-01.jpg"' in html
    assert url not in html


def test_calendar_and_forecast_responses_become_library_wall_time() -> None:
    timed, whole = parse_entries(
        [
            {
                "start": "2027-01-05T15:00:00+00:00",
                "end": "2027-01-05T16:00:00+00:00",
                "summary": "Dentist",
            },
            {"start": "2027-01-04", "end": "2027-01-06", "summary": "Robin PTO"},
        ]
    )
    assert timed.start.isoformat() == "2027-01-05T10:00:00"
    assert whole.end.isoformat() == "2027-01-06T00:00:00"

    forecast = parse_forecast(
        [
            {
                "datetime": "2027-01-05T06:00:00-05:00",
                "is_daytime": True,
                "condition": "snowy",
                "temperature": 30,
            },
            {
                "datetime": "2027-01-05T18:00:00-05:00",
                "is_daytime": False,
                "condition": "sunny",
                "temperature": 20,
            },
            {"datetime": "2027-01-06T06:00:00-05:00", "temperature": None},
        ]
    )
    assert forecast == {date(2027, 1, 5): ("🌨️", 30.0)}
