"""Decide what the weekly email says from the listings and the household's facts."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import NamedTuple

from .email_render import (
    ComingEvent,
    DayHeading,
    EmailEvent,
    EmailPhoto,
    WeeklyEmail,
    fits_heading,
    render_html,
    render_plain_text,
    short_date,
    subject,
)
from .event_links import (
    bounded_text,
    directions_url,
    event_age_categories,
    event_details_url,
    event_directions_url,
    event_location_note,
    google_calendar_url,
)
from .household import (
    CalendarEntry,
    Household,
    assumed_end,
    clash,
    join_days_off,
    on_calendar,
    past_visits,
    week_days_off,
)
from .matching import matching_fit, stated_ages
from .model import (
    MINOR_SOURCE_CATEGORIES,
    Event,
    age_categories_for_window,
    digest_week_bounds,
    event_identity,
    event_is_active,
    event_merge_priority,
    format_event_time,
    format_time,
    split_inactive_title,
    stated_availability,
)
from .programs import (
    ProgramCard,
    ProgramKey,
    held_monthly_or_less,
    is_exhibit,
    program_dates,
    program_key,
    title_key,
)

MAX_DIGEST_HTML_BYTES = 80_000
_MAIN_POINTS_CHARS = 350
_FAVORITE_VISITS = 2
_CLASH_CHARS = 24
_KINDS = (
    ("🎵", r"music|concert"),
    ("📖", r"story ?times?|story ?hour"),
    ("🧸", r"play(?:time|group)"),
    ("🎨", r"\barts?\b|craft"),
    ("🎲", r"\bgames?\b"),
)
# Sentences that repeat the row's own facts, or matter only on the event page.
_REPEATS = re.compile(
    r"\d{3}-\d{3}-\d{4}|supported in part|photo credit|groups can call"
    r"|^(?:this program(?: series)?|[\w ]+ studio) "
    r"(?:takes place|will take place|meets|is (?:intended )?for)"
    r"|^intended for|^we will be meeting|^happening in"
    r"|^(?:mon|tues|wednes|thurs|fri|satur|sun)days at|^from \d+:\d+"
    r"|^in the [\w ]*(?:auditorium|room)\b|^public exhibit|^siblings are"
    r"|(?:cooler|warmer) weather|^we['’]ll (?:have storytime in|be in)",
    re.IGNORECASE,
)
# Stands in for the space after an abbreviation while sentences are split.
_HELD = "\x00"
_ABBREVIATION = re.compile(r"\b(a\.m|p\.m|Ms|Mr|Mrs|Dr|St)\. ")
_STATUS_IN_TITLE = re.compile(
    r"^(?:sold out|full|wait[\s-]*list(?:ed)?)\s*[:\u2013\u2014-]+\s*"
    r"|[\s\u2013\u2014:-]*[(\[*]*\b(?:sold out|full|wait[\s-]*list(?:ed)?)[)\]*]*$",
    re.IGNORECASE,
)
_THROUGH = re.compile(
    r"\bthrough\s+(January|February|March|April|May|June|July|August|September"
    r"|October|November|December)\s+(\d{1,2})\b",
    re.IGNORECASE,
)


class Selection(NamedTuple):
    weekly: list[Event]
    included: list[Event]


@dataclass(frozen=True, slots=True)
class EmailSettings:
    """The options that shape the email."""

    child_name: str
    birth_date: date
    filter_mode: str
    leeway_months: int
    duration_minutes: int
    longest_walk: int
    extra_favorites: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EmailFacts:
    """What one render knows besides the listings."""

    household: Household = field(default_factory=Household)
    cards: tuple[ProgramCard, ...] = ()
    photos: Mapping[str, EmailPhoto] = field(default_factory=dict)
    # Minutes on foot and by car for each branch code.
    travel: Mapping[str, tuple[int | None, int | None]] = field(default_factory=dict)


def select_digest_events(
    events: Sequence[Event],
    *,
    birth_date: date,
    filter_mode: str,
    leeway_months: int,
    week_start: date,
    week_end: date,
) -> Selection:
    """Return the week's events and the ones whose ages fit, canceled ones included."""

    weekly = [event for event in events if week_start <= event.event_date <= week_end]
    included = [
        event
        for event in weekly
        if matching_fit(event, birth_date, filter_mode, leeway_months) is not None
    ]
    included.sort(
        key=lambda event: (
            event.starts_at,
            event.branch.name,
            event.title,
            event_merge_priority(event),
        )
    )
    return Selection(weekly, included)


def image_candidates(
    selection: Selection, distance_by_branch_code: Mapping[str, float]
) -> list[Event]:
    """Use the same nearest-first order before and during digest rendering."""

    return sorted(
        selection.included,
        key=lambda event: _nearness(event, distance_by_branch_code),
    )


def at_library(event: Event) -> bool:
    """Return whether travel to the listing library says how far the event is."""

    return event.modality != "online" and bool(
        not event.venue or event_location_note(event)
    )


def _nearness(event: Event, distances: Mapping[str, float]) -> tuple[object, ...]:
    distance = distances.get(event.branch.code, float("inf"))
    return distance, event.starts_at, event.branch.name, event.title


def _dated(day: date) -> str:
    """Name a date, with its weekday when it falls on a weekend."""

    return f"{day:%a}, {short_date(day)}" if day.weekday() >= 5 else short_date(day)


def _conflict_label(entry: CalendarEntry) -> str:
    """Name a calendar entry and its start, without the place it is at."""

    name = re.split(r"\s+(?:at|@)\s+", entry.summary)[0]
    return f"{bounded_text(name, _CLASH_CHARS)} at {format_time(entry.start.time())}"


def _icon(event: Event) -> str:
    if is_exhibit(event):
        return "🖼️"
    return next(
        (
            icon
            for icon, pattern in _KINDS
            if re.search(pattern, event.title, re.IGNORECASE)
        ),
        "🎉",
    )


def _library(event: Event) -> str:
    return event.branch.short_name or event.branch.name.removesuffix(" Library")


def _ages(event: Event) -> str:
    if stated := stated_ages(event):
        return stated
    categories = event_age_categories(event)
    if set(MINOR_SOURCE_CATEGORIES) <= set(categories):
        return "All ages"
    if len(categories) > 2:
        return f"{categories[0]} - {categories[-1]}"
    return ", ".join(categories)


def main_points(event: Event) -> tuple[tuple[str, ...], bool]:
    """Return the listing's own sentences worth reading, and whether some were cut."""

    sentences = []
    for paragraph in event.description.split("\n"):
        joined = _ABBREVIATION.sub(r"\1." + _HELD, paragraph.strip())
        sentences += [
            part.replace(_HELD, " ")
            for part in re.split(r"(?<=[.!?])\s+|(?<=[.!?][\"”])\s+", joined)
            if part
        ]
    title = event.title.casefold()
    kept: list[str] = []
    length = 0
    for sentence in sentences:
        if _REPEATS.search(sentence) or sentence.rstrip(".!?").casefold() in title:
            continue
        if kept and length + len(sentence) > _MAIN_POINTS_CHARS:
            return tuple(kept), True
        if len(sentence) > _MAIN_POINTS_CHARS:
            return (bounded_text(sentence, _MAIN_POINTS_CHARS),), True
        kept.append(sentence)
        length += len(sentence) + 1
    return tuple(kept), False


class _Composer:
    """Answer what the email says about each event of one render."""

    def __init__(
        self,
        settings: EmailSettings,
        facts: EmailFacts,
        events: Sequence[Event],
        today: date,
    ) -> None:
        self.settings = settings
        self.facts = facts
        self.today = today
        self.dates = program_dates(events)
        self._favorite_keys = {title_key(name) for name in settings.extra_favorites}
        self._favorite_places = {
            name.casefold().removesuffix(" library")
            for name in settings.extra_favorites
        }
        self._visits: dict[str, int] = {}

    def card(self, event: Event) -> ProgramCard | None:
        return next((card for card in self.facts.cards if card.fits(event)), None)

    def visits(self, event: Event) -> int:
        key = title_key(event.title)
        if key not in self._visits:
            known = [
                day
                for card in self.facts.cards
                if card.names(event.title)
                for day in card.visits
            ]
            self._visits[key] = past_visits(
                event.title, self.facts.household.entries, known, self.today
            )
        return self._visits[key]

    def favorite(self, event: Event) -> bool:
        return (
            title_key(event.title) in self._favorite_keys
            or self.visits(event) >= _FAVORITE_VISITS
        )

    def near(self, event: Event) -> bool:
        name = event.branch.name.casefold().removesuffix(" library")
        return not event.venue and name in self._favorite_places

    def dates_after(self, event: Event, day: date) -> list[date]:
        return [
            other for other in self.dates.get(program_key(event), ()) if other > day
        ]

    def next_date(self, event: Event) -> str:
        """Name the next date of a program that does not simply come back weekly."""

        later = self.dates_after(event, event.event_date)
        if is_exhibit(event) or not later:
            return ""
        return _dated(later[0]) if (later[0] - event.event_date).days > 7 else ""

    def place(self, event: Event, card: ProgramCard | None) -> tuple[str, str]:
        """Return where to go and its map link."""

        if event.modality == "online":
            return "Online", ""
        if event_location_note(event):
            forecast = self.facts.household.forecast.get(event.event_date)
            url = directions_url(event.branch)
            if card and card.park and card.park_from is not None and forecast:
                if forecast[1] < card.park_from:
                    return _library(event), url
                query = {"api": "1", "query": f"{card.park}, Philadelphia, PA"}
                return card.park, (
                    f"https://www.google.com/maps/search/?{urllib.parse.urlencode(query)}"
                )
            return f"{_library(event)} · moves with weather", url
        return event.venue or _library(event), event_directions_url(event)

    def travel(self, event: Event) -> tuple[bool, int | None]:
        """Return whether to walk, and the minutes, for an event at its library."""

        if not at_library(event):
            return False, None
        walk, drive = self.facts.travel.get(event.branch.code, (None, None))
        if walk is not None and (walk <= self.settings.longest_walk or drive is None):
            return True, walk
        return False, drive

    def event(
        self, event: Event, seen: dict[tuple[str, str], date], *, compact: bool
    ) -> EmailEvent:
        title, inactive = split_inactive_title(event.title)
        status = inactive or stated_availability(event) or ""
        if status and not inactive:
            title = _STATUS_IN_TITLE.sub("", title) or title
        card = self.card(event)
        if card and event.end_at is None and (end := card.end_at(event)):
            event = replace(event, end_at=end)
        exhibit = is_exhibit(event)
        entries = self.facts.household.entries
        end = assumed_end(event, self.settings.duration_minutes)
        entry = None if exhibit else on_calendar(event, end, entries)
        conflict = (
            clash(event, end, (e for e in self.facts.household.busy if e != entry))
            if not (exhibit or inactive)
            else None
        )
        through = _THROUGH.search(event.description) if exhibit else None
        first = seen.setdefault((title, event.description), event.event_date)
        text: tuple[str, ...] = (card.text,) if card and card.text else ()
        cut, same_as = False, ""
        if not text:
            if first != event.event_date:
                same_as = f"{first:%A}"
            else:
                text, cut = main_points(event)
        place, map_url = self.place(event, card)
        walk, minutes = self.travel(event)
        closed = bool(inactive) or status == "Full"
        return EmailEvent(
            day=event.event_date,
            title=title,
            icon=_icon(event),
            time="Exhibit" if exhibit else format_event_time(event),
            place=place,
            details_url=event_details_url(event),
            map_url=map_url,
            walk=walk,
            minutes=minutes,
            ages=_ages(event),
            through=f"Through {through[1][:3].title()} {through[2]}" if through else "",
            text=text,
            cut=cut,
            same_as=same_as,
            status=status,
            closed=closed,
            favorite=self.favorite(event),
            visits=self.visits(event),
            near=self.near(event),
            calendar_url=google_calendar_url(
                event, self.settings.duration_minutes, compact=compact
            ),
            on_calendar=entry is not None,
            next_date=self.next_date(event),
            clash=_conflict_label(conflict) if conflict else "",
            photo=self.facts.photos.get(event.image_url),
        )

    def coming(self, event: Event, *, dated: bool = True) -> ComingEvent:
        favorite = self.favorite(event)
        when = "" if is_exhibit(event) else format_time(event.start_time)
        if dated:
            day = event.event_date
            named = f"{day:%a}, {short_date(day)}"
            if favorite:
                more = self.dates_after(event, day)[:2]
                named = ", ".join([named, *(short_date(other) for other in more)])
            when = f"{named} · {when}" if when else named
        return ComingEvent(
            day=event.event_date,
            title=event.title,
            icon=_icon(event),
            when=when or "Exhibit",
            place="Online"
            if event.modality == "online"
            else event.venue or _library(event),
            details_url=event_details_url(event),
            favorite=favorite,
            near=self.near(event),
        )

    def worth_planning(self, event: Event) -> bool:
        """Tell the dates to plan ahead for from the weekday regulars."""

        return (
            self.favorite(event)
            or event.event_date.weekday() >= 5
            or held_monthly_or_less(self.dates.get(program_key(event), ()))
        )


@dataclass(frozen=True, slots=True)
class _Ahead:
    """What follows this week, one row for each program."""

    next_week: tuple[ComingEvent, ...] = ()
    next_week_off: tuple[tuple[date, str, tuple[ComingEvent, ...]], ...] = ()
    regulars: int = 0
    later: tuple[ComingEvent, ...] = ()


def _look_ahead(
    composer: _Composer,
    upcoming: Iterable[Event],
    week: Sequence[Event],
    week_end: date,
) -> _Ahead:
    days_off = composer.facts.household.days_off
    # An exhibit already on a card is the same visit all along.
    seen: set[ProgramKey] = {program_key(event) for event in week if is_exhibit(event)}
    next_week, later, regulars = [], [], 0
    off: dict[date, list[ComingEvent]] = {}
    for event in upcoming:
        key, day = program_key(event), event.event_date
        if day > week_end + timedelta(days=7):
            if key not in seen and composer.worth_planning(event):
                later.append(composer.coming(event))
                seen.add(key)
            continue
        if is_exhibit(event) and key in seen:
            continue
        if day in days_off:
            off.setdefault(day, []).append(composer.coming(event, dated=False))
        elif composer.worth_planning(event):
            next_week.append(composer.coming(event))
        else:
            regulars += 1
            continue
        seen.add(key)
    return _Ahead(
        tuple(next_week),
        tuple((day, days_off[day].tag, tuple(rows)) for day, rows in off.items()),
        regulars,
        tuple(later),
    )


def _packed(phrases: Sequence[str]) -> tuple[str, ...]:
    """Put the days off on as few heading lines as fit without wrapping."""

    lines: list[list[str]] = []
    for phrase in phrases:
        if lines and fits_heading(join_days_off([*lines[-1], phrase])):
            lines[-1].append(phrase)
        else:
            lines.append([phrase])
    return tuple(join_days_off(line) for line in lines)


def _preheader(
    email: WeeklyEmail,
    week: Sequence[tuple[Event, EmailEvent]],
    dates: Mapping[ProgramKey, Sequence[date]],
    has_card: Callable[[Event], bool],
) -> str:
    """Say what is special this week in the inbox's second line."""

    active = [(event, shown) for event, shown in week if not shown.closed]
    if any(shown.favorite for _, shown in active):
        return f"📚 {email.title}"
    for event, shown in active:
        once = len(dates.get(program_key(event), ())) == 1
        if once and not is_exhibit(event) and not has_card(event):
            return f"🎉 Special this week: {shown.title}, {shown.day:%a} {shown.time}"
    if email.days_off:
        return f"🏡 {email.days_off[0]}"
    if email.next_weekend:
        return f"🎈 Next weekend event: {email.next_weekend}"
    if active:
        shown = active[0][1]
        return f"{shown.icon} First up: {shown.title}, {shown.day:%a} {shown.time}"
    return ""


def build_digest(
    *,
    settings: EmailSettings,
    facts: EmailFacts,
    events: Sequence[Event],
    selection: Selection,
    reference_date: date,
    source_counts: Mapping[str, int],
    source_errors: Sequence[str] = (),
    source_warnings: Sequence[str] = (),
    supplemental_age_failures: Sequence[str] = (),
    supplemental_age_limitations: Sequence[str] = (),
) -> dict[str, object]:
    """Build the complete JSON-serializable email response."""

    week_start, week_end = digest_week_bounds(reference_date)
    household = facts.household
    composer = _Composer(settings, facts, events, reference_date)
    upcoming = sorted(
        (
            event
            for event in events
            if event.event_date > week_end
            and event_is_active(event)
            and matching_fit(
                event,
                settings.birth_date,
                settings.filter_mode,
                settings.leeway_months,
            )
            is not None
        ),
        key=lambda event: (event.starts_at, event.branch.name, event.title),
    )
    included = selection.included
    weekend = any(
        event.event_date.weekday() >= 5 and event_is_active(event) for event in included
    )
    outing = next(
        (
            event
            for event in upcoming
            if event.event_date.weekday() >= 5 and not is_exhibit(event)
        ),
        None,
    )
    ahead = _look_ahead(composer, upcoming, included, week_end)
    phrases = week_days_off(household.days_off, week_start)
    days_off_lines = _packed(phrases)
    week_days = {event.event_date for event in included}

    def compose(*, compact: bool) -> tuple[WeeklyEmail, str]:
        seen: dict[tuple[str, str], date] = {}
        shown = [composer.event(event, seen, compact=compact) for event in included]
        email = WeeklyEmail(
            name=settings.child_name,
            week_start=week_start,
            week_end=week_end,
            events=tuple(shown),
            days={
                day: DayHeading(
                    household.days_off[day].tag if day in household.days_off else "",
                    f"{forecast[0]} {forecast[1]:.0f}°".strip()
                    if (forecast := household.forecast.get(day))
                    else "",
                )
                for day in week_days
            },
            days_off=days_off_lines,
            calendar_failed=household.calendar_failed,
            listings_failed=bool(source_errors or source_warnings),
            next_weekend=_dated(outing.event_date) if outing and not weekend else "",
            next_week=ahead.next_week,
            next_week_off=ahead.next_week_off,
            next_week_regulars=ahead.regulars,
            later=ahead.later,
            credit_routes=any(event.minutes is not None for event in shown),
        )
        pairs = list(zip(included, shown, strict=True))
        email = replace(
            email,
            preheader=_preheader(
                email,
                pairs,
                composer.dates,
                lambda event: any(card.names(event.title) for card in facts.cards),
            ),
        )
        return email, render_html(email)

    def size(markup: str) -> int:
        return len(markup.encode("utf-8"))

    # Gmail clips a longer email behind a link. Shorter calendar links are the only cut:
    # every matching event stays listed.
    email, markup = compose(compact=False)
    if size(markup) > MAX_DIGEST_HTML_BYTES:
        email, markup = compose(compact=True)
    return {
        "subject": subject(email),
        "message": render_plain_text(email),
        "html": markup,
        "metadata": {
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "filter_mode": settings.filter_mode,
            "scanned_count": len(selection.weekly),
            "included_count": len(included),
            "omitted_count": len(selection.weekly) - len(included),
            "included_event_ids": [
                event.link.rsplit("/", 1)[-1] if event.link else event_identity(event)
                for event in included
            ],
            "included_occurrence_ids": [event_identity(event) for event in included],
            "html_bytes": size(markup),
            "calendar_available": not household.calendar_failed,
            "source_counts": dict(source_counts),
            "source_errors": list(source_errors),
            "source_warnings": list(source_warnings),
            "supplemental_age_failures": list(supplemental_age_failures),
            "supplemental_age_limitations": list(supplemental_age_limitations),
        },
    }


def suits_child(event: Event, settings: EmailSettings, today: date) -> bool:
    """Tell whether a program is meant for this child's age, whatever limit it states.

    Classes for older children and adults would otherwise be a standing notice.
    """

    return matching_fit(
        event, settings.birth_date, settings.filter_mode, settings.leeway_months
    ) is not None or not set(event.age_categories).isdisjoint(
        age_categories_for_window(settings.birth_date, today, today)
    )
