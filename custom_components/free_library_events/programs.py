"""Recurring programs: their hand-made cards, dates, and which start or stop."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher
from itertools import pairwise
from statistics import median

from .model import Event, event_is_active

type ProgramKey = tuple[str, str]

_MONTHLY_GAP_DAYS = 28
_STOPPED_AFTER = timedelta(weeks=4)
_REGULAR_DATES = 3
_FILLER = frozenset(
    {"the", "a", "for", "of", "with", "and", "at", "in", "to", "all", "ages"}
)
_STATUS_WORDS = re.compile(
    r"\b(?:cancell?ed|postponed|rescheduled|wait[\s-]*list(?:ed)?|sold[\s-]*out|full)\b"
)


@dataclass(frozen=True, slots=True)
class ProgramCard:
    """What a person wrote for one program.

    It applies only while the listing still says every phrase in ``needs`` and shows
    the photo in ``photo``, so a changed program falls back to the library's words.
    """

    title: str
    text: str = ""
    needs: tuple[str, ...] = ()
    photo: str = ""
    ends: time | None = None
    park: str = ""
    park_from: float | None = None
    visits: tuple[date, ...] = ()

    def names(self, title: str) -> bool:
        return title_key(self.title) == title_key(title)

    def fits(self, event: Event) -> bool:
        """Return whether the listing is still the one the card was written for."""

        said = " ".join(event.description.split()).casefold()
        return self.names(event.title) and (
            self.photo in event.image_url
            and all(phrase.casefold() in said for phrase in self.needs)
        )

    def end_at(self, event: Event) -> datetime | None:
        """Return the usual end, unless this date starts too late for it."""

        if self.ends is None:
            return None
        end = datetime.combine(event.event_date, self.ends)
        return end if end > event.starts_at else None


def title_key(title: str) -> str:
    """Reduce a title to the words that name the program, in order."""

    text = re.sub(r"\bw/?(?=\s)", "with", title.lower())
    text = _STATUS_WORDS.sub(" ", re.sub(r"[’']", "", text))
    text = re.sub(r"\([a-z]{3}\)", "", text)
    text = re.sub(r"story\s+(time|hour)", r"story\1", text)
    return " ".join(
        word for word in re.findall(r"[a-z0-9]+", text) if word not in _FILLER
    )


def title_similarity(first: str, second: str) -> float:
    """Compare two titles whatever their word order; nothing is like an empty one."""

    left, right = (" ".join(sorted(title_key(t).split())) for t in (first, second))
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def program_key(event: Event) -> ProgramKey:
    return title_key(event.title), event.branch.code


def is_exhibit(event: Event) -> bool:
    """Tell a display from a program, since its listed time is not a start."""

    return bool(
        re.search(r"\bexhibit(?:ion|s)?\b", event.title, re.IGNORECASE)
        or re.search(
            r"^public exhibit\b", event.description, re.IGNORECASE | re.MULTILINE
        )
    )


def program_dates(events: Iterable[Event]) -> dict[ProgramKey, tuple[date, ...]]:
    """Return every listed date of each program that is still on."""

    dates: dict[ProgramKey, set[date]] = defaultdict(set)
    for event in events:
        if event_is_active(event):
            dates[program_key(event)].add(event.event_date)
    return {key: tuple(sorted(days)) for key, days in dates.items()}


def held_monthly_or_less(dates: Sequence[date]) -> bool:
    """Tell an occasional program from a regular one by its usual gap."""

    gaps = [(b - a).days for a, b in pairwise(dates)]
    return not gaps or median(gaps) >= _MONTHLY_GAP_DAYS


@dataclass(frozen=True, slots=True)
class ProgramNotices:
    """Programs that ended or began, for a person to review."""

    stopped: tuple[str, ...] = ()
    new: tuple[str, ...] = ()


def review_programs(
    events: Sequence[Event],
    cards: Sequence[ProgramCard],
    last_listed: Mapping[str, date],
    today: date,
    relevant: Callable[[Event], bool],
) -> tuple[ProgramNotices, dict[str, date]]:
    """Compare the whole listing with the cards, and carry when each was last listed.

    A program first seen missing counts from today, so nothing stops on day one.
    """

    active = {title_key(event.title) for event in events if event_is_active(event)}
    listed = {
        card.title: today
        if title_key(card.title) in active
        else last_listed.get(card.title, today)
        for card in cards
    }
    stopped = tuple(
        title for title, last in listed.items() if last <= today - _STOPPED_AFTER
    )
    known = {title_key(card.title) for card in cards}
    regular: dict[ProgramKey, set[date]] = defaultdict(set)
    names: dict[ProgramKey, str] = {}
    for event in events:
        key = program_key(event)
        if key[0] in known or not event_is_active(event) or not relevant(event):
            continue
        regular[key].add(event.event_date)
        names[key] = f"{event.title} at {event.branch.name}"
    new = tuple(
        sorted(
            names[key] for key, days in regular.items() if len(days) >= _REGULAR_DATES
        )
    )
    return ProgramNotices(stopped, new), listed
