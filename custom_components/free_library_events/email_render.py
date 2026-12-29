"""Draw the weekly email for a phone, from facts already decided elsewhere.

Estimate row sizes before sending so photos leave room for the text beside them.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby
from math import ceil, sqrt

from .letter_widths import line_count, text_width

NBSP = "\N{NO-BREAK SPACE}"
_INK = "#2b2440"
_SOFT = "#544e66"
_LINK = "#1f4fa8"
_FAVORITE = "#b0215f"
_OFF = "#1b6b3a"
_PROBLEM = "#b00d28"
_STATUS = "#c8102e"
_LATER = "#fff6dc"
_TABLE = 'role="presentation" border="0" cellpadding="0" cellspacing="0"'
_WEEKDAY_COLORS = (
    "#ffe5ea",
    "#e4f0ff",
    "#e7f6e4",
    "#f1e8fd",
    "#fdeed2",
    "#e0f4f4",
    "#fff1d6",
)
# A Pixel 6a is 412 px wide. Gmail keeps 24 px on each side and a card 12.
_CARD_WIDTH = 340
_GAP = 12
_WIDE_PHOTO = 1.9
_HEART = "\N{GROWING HEART}"


# The usual shape of the library's photos, for one that was never measured.
DEFAULT_PHOTO_RATIO = 1.3


@dataclass(frozen=True, slots=True)
class EmailPhoto:
    """An image source and its width divided by its height."""

    src: str
    ratio: float


@dataclass(frozen=True, slots=True)
class EmailEvent:
    """One event as the email states it."""

    day: date
    title: str
    icon: str
    time: str
    place: str
    details_url: str
    map_url: str = ""
    walk: bool = False
    minutes: int | None = None
    ages: str = ""
    through: str = ""
    text: tuple[str, ...] = ()
    cut: bool = False
    same_as: str = ""
    status: str = ""
    closed: bool = False
    favorite: bool = False
    near: bool = False
    calendar_url: str = ""
    next_date: str = ""
    photo: EmailPhoto | None = None

    @property
    def canceled(self) -> bool:
        return self.closed and self.status != "Full"


@dataclass(frozen=True, slots=True)
class ComingEvent:
    """One row of Next week or Later."""

    day: date
    title: str
    icon: str
    when: str
    place: str
    details_url: str
    favorite: bool = False
    near: bool = False


@dataclass(frozen=True, slots=True)
class DayHeading:
    """What the day itself adds: a day-off tag and its weather."""

    off: str = ""
    weather: str = ""


@dataclass(frozen=True, slots=True)
class WeeklyEmail:
    """Everything one email says."""

    name: str
    week_start: date
    week_end: date
    events: tuple[EmailEvent, ...]
    days: dict[date, DayHeading]
    days_off: tuple[str, ...] = ()
    calendar_failed: bool = False
    listings_failed: bool = False
    next_weekend: str = ""
    next_week: tuple[ComingEvent, ...] = ()
    next_week_off: tuple[tuple[date, str, tuple[ComingEvent, ...]], ...] = ()
    next_week_regulars: int = 0
    later: tuple[ComingEvent, ...] = ()
    credit_routes: bool = False
    preheader: str = ""

    @property
    def title(self) -> str:
        return f"{self.name}’s Library Dates"

    @property
    def count(self) -> int:
        return sum(not event.canceled for event in self.events)


def short_date(day: date) -> str:
    return f"{day:%b} {day.day}"


def date_range(start: date, end: date) -> str:
    last = str(end.day) if start.month == end.month else short_date(end)
    return f"{short_date(start)} - {last}"


def count_events(count: int) -> str:
    return f"{count or 'no'} event{'' if count == 1 else 's'}"


def subject(email: WeeklyEmail) -> str:
    span = date_range(email.week_start, email.week_end)
    favorite = _favorite(email)
    if favorite is None:
        return f"📚 {email.title}: {count_events(email.count)}, {span}"
    start = favorite.time.split(" - ")[0]
    if not start.endswith("M"):
        start = favorite.time
    others = f" + {email.count - 1} more" if email.count > 1 else ""
    return f"{_HEART} {favorite.title} {favorite.day:%a} {start}{others}, {span}"


def _favorite(email: WeeklyEmail) -> EmailEvent | None:
    return next((e for e in email.events if e.favorite and not e.closed), None)


def _esc(value: str) -> str:
    return html.escape(value, quote=True).replace(NBSP, "&nbsp;")


def _keep_last_word(text: str) -> str:
    """Leave no short word alone on a last line."""

    return _esc(re.sub(r" (\S{1,14})$", NBSP + r"\1", text))


def _row(text: str, size: int, line: int, color: str, *, bold: bool = False) -> str:
    weight = "font-weight:bold;" if bold else ""
    return (
        f'<div style="font-size:{size}px;line-height:{line}px;{weight}color:{color}">'
        f"{text}</div>"
    )


def _chip(text: str, color: str) -> str:
    return (
        f'<span style="background:{color};color:#ffffff;font-size:12px;'
        "line-height:18px;font-weight:bold;border-radius:9px;padding:2px 8px;"
        f'white-space:nowrap">{_esc(text)}</span>'
    )


def _tag(event: EmailEvent) -> tuple[str, str] | None:
    if event.status:
        return event.status, _STATUS
    if not event.favorite:
        return None
    return f"{_HEART} Favorite", _FAVORITE


def _tag_width(event: EmailEvent) -> float:
    tag = _tag(event)
    return text_width(tag[0], 12, bold=True) + 24 if tag else 0


def _title_html(event: EmailEvent) -> tuple[str, str]:
    """Return the title row and any tag that belongs on the row below it."""

    size = 16
    width = text_width(f"{event.icon} {event.title}", size, bold=True) + 4
    tag = _tag(event)
    words = _keep_last_word(event.title)
    words = re.sub(
        r"\d{4}-\d{4}", r'<span style="white-space:nowrap">\g<0></span>', words
    )
    if event.canceled:
        words = f"<s>{words}</s>"
    link = (
        f'<a href="{_esc(event.details_url)}" style="display:block;font-size:{size}px;'
        f"line-height:{size + 5}px;font-weight:bold;"
        f'color:{_SOFT if event.canceled else _LINK};text-decoration:none">'
        f"{event.icon} {words}</a>"
    )
    if tag is None:
        return link, ""
    chip = _chip(*tag)
    if _CARD_WIDTH - _tag_width(event) < width <= _CARD_WIDTH:
        return link, chip
    return (
        (
            f'<table {_TABLE} width="100%"><tr><td valign="top">{link}</td>'
            '<td valign="top" align="right" style="padding-left:8px;white-space:nowrap;'
            f'line-height:{size + 5}px">{chip}</td></tr></table>'
        ),
        "",
    )


def _pill(event: EmailEvent) -> tuple[str, float]:
    """Return the calendar button, with the width it takes."""

    if event.closed or not event.calendar_url:
        return "", 0
    text = "+ Calendar"
    return (
        (
            f'<a href="{_esc(event.calendar_url)}" style="display:inline-block;'
            "background:#ffffff;border:1px solid #b9c8e6;border-radius:16px;"
            "padding:6px 11px;font-size:13px;line-height:18px;font-weight:bold;"
            f'color:{_LINK};text-decoration:none;white-space:nowrap">{text}</a>'
        ),
        text_width(text, 13, bold=True) + 25,
    )


def _when(event: EmailEvent, room: float) -> tuple[str, float, int]:
    """Return the time and its calendar button, with their width and height.

    The button moves under the time where the two don't fit the room.
    """

    pill, pill_width = _pill(event)
    time = f'<b style="color:{_INK};white-space:nowrap">{_esc(event.time)}</b>'
    width = text_width(event.time, 14, bold=True)
    if not pill:
        return _row(time, 14, 24, _INK), width, 24
    if width + 9 + pill_width > room:
        return (
            f"{_row(time, 14, 22, _INK)}{_row(pill, 14, 36, _INK)}",
            max(width, pill_width),
            58,
        )
    # An ordinary space, so a phone with larger text still wraps the button.
    return _row(f"{time}&nbsp; {pill}", 14, 34, _INK), width + 9 + pill_width, 34


def _travel_and_age(event: EmailEvent, room: float) -> tuple[str, float, int]:
    """Return travel, ages and an exhibit's last day, with their width and height."""

    parts = []
    if event.minutes is not None:
        label = f"{'🚶' if event.walk else '🚗'} {event.minutes} min"
        style = f"color:{_OFF};font-weight:bold;" if event.walk else ""
        parts.append((style, label))
    parts += [("", value) for value in (event.ages, event.through) if value]
    if not parts:
        return "", 0, 0
    pieces = [
        f'<span style="{style}white-space:nowrap">{_esc(label)}</span>'
        for style, label in parts
    ]
    labels = [label for _, label in parts]
    whole = text_width(f"{NBSP}· ".join(labels), 13, bold=event.walk) + 2
    if whole <= room:
        return _row("&nbsp;· ".join(pieces), 13, 18, _SOFT), whole, 18
    rows, widths = pieces, labels
    if len(parts) == 3:
        tail = f"{NBSP}· ".join(labels[1:])
        if text_width(tail, 13) + 2 <= room:
            rows = [pieces[0], "&nbsp;· ".join(pieces[1:])]
            widths = [labels[0], tail]
    return (
        "".join(_row(row, 13, 18, _SOFT) for row in rows),
        max(text_width(text, 13, bold=event.walk) for text in widths) + 2,
        18 * len(rows),
    )


def _place(event: EmailEvent, room: float) -> tuple[str, float, int]:
    """Return where to go, with its width and height."""

    heart = f"{NBSP}{_HEART}" if event.near and not event.favorite else ""
    whole = text_width(event.place + heart, 13)
    text = event.place if whole <= room else event.place.replace(" · ", "\n")
    lines = line_count(text + heart, room, 13)
    label = _esc(text).replace("\n", "<br>")
    if event.map_url:
        label = (
            f'<a href="{_esc(event.map_url)}" style="color:{_SOFT};'
            f'text-decoration:underline;display:inline-block;padding:2px 0">{label}</a>'
        )
    return (
        _row(f"{label}{_esc(heart)}", 13, 18, _SOFT),
        min(whole, room),
        18 * lines + 4,
    )


def _notes(event: EmailEvent) -> list[tuple[str, str]]:
    notes = []
    if event.next_date:
        notes.append((f"↪ Next one: {event.next_date}", _SOFT))
    return notes


def _body(event: EmailEvent) -> tuple[str, str]:
    """Return the description as markup and as the text its lines are counted from."""

    if event.same_as:
        text = f"Same event as {event.same_as}’s"
        return _row(text, 13, 18, _SOFT), text
    if not event.text:
        return "", ""
    # Three or more sentences read better one to a line.
    lines = (
        [f"•{NBSP}{sentence}" for sentence in event.text]
        if len(event.text) > 2
        else [" ".join(event.text)]
    )
    lines = [re.sub(r" (\S{1,14})$", NBSP + r"\1", line) for line in lines]
    plain, markup = "\n".join(lines), "<br>".join(_esc(line) for line in lines)
    if event.cut:
        plain += f" More{NBSP}›"
        markup += (
            f' <a href="{_esc(event.details_url)}" style="color:{_LINK};'
            'font-weight:bold;text-decoration:none;white-space:nowrap">'
            "More&nbsp;›</a>"
        )
    return (
        (
            f'<div style="font-size:14px;line-height:19px;color:{_INK};'
            f'padding:3px 0 2px">{markup}</div>'
        ),
        plain,
    )


def _photo(event: EmailEvent, width: int) -> str:
    if event.photo is None:
        return ""
    return (
        f'<a href="{_esc(event.details_url)}"><img src="{_esc(event.photo.src)}" '
        f'width="{width}" alt="" style="display:block;width:{width}px;'
        'max-width:100%;height:auto;border:0;border-radius:12px"></a>'
    )


def _photo_sizes(event: EmailEvent, ratio: float) -> tuple[int, int]:
    """Return the narrowest and widest a photo may be and still read well."""

    if event.same_as:
        return 96, 150
    return min(150, round(sqrt(15_000 * ratio))), min(224, round(sqrt(33_000 * ratio)))


def _photo_width(
    event: EmailEvent, ratio: float, rows_above: int, need: float, body: str
) -> tuple[int, bool]:
    """Size the photo so it ends where a line of text ends.

    Returns the width and whether all the text fits beside it; otherwise the rest
    runs underneath at the card's full width.
    """

    small, large = _photo_sizes(event, ratio)
    top = max(1, int(min(large, _CARD_WIDTH - _GAP - need)))
    best = (float("inf"), top, True)
    for width in range(min(small, top), top + 1, 2):
        height = round(width / ratio)
        lines = line_count(body, _CARD_WIDTH - width - _GAP, 14) if body else 0
        beside = rows_above + lines * 19 + 5
        fits = beside <= height + 12
        if fits:
            cost = float(abs(height - beside))
        else:
            level = max(0, ceil((height + 3 - rows_above) / 19))
            cost = abs(rows_above + 3 + level * 19 - height)
            # One stray line under the photo reads as a mistake.
            cost += 12 if lines - level < 2 else 0
        cost -= (width - small) * 0.09
        if cost < best[0]:
            best = (cost, width, fits)
    return best[1], best[2]


def _event_html(event: EmailEvent, *, first: bool) -> str:
    title, stray = _title_html(event)
    photo_beside = event.photo and event.photo.ratio < _WIDE_PHOTO
    room = float(_CARD_WIDTH)
    if event.photo and photo_beside:
        room -= _GAP + _photo_sizes(event, event.photo.ratio)[0]
    rows = [part(event, room) for part in (_when, _travel_and_age, _place)]
    notes = _notes(event)
    body, body_text = _body(event)
    head = f'{title}<div style="line-height:22px">{stray}</div>' if stray else title
    beside = "".join(markup for markup, _, _ in rows) + "".join(
        _row(_esc(text), 13, 18, color, bold=True) for text, color in notes
    )
    inner = head + beside + body
    if event.photo and photo_beside:
        need = 3 + max(
            *(width for _, width, _ in rows),
            *(text_width(text, 13, bold=True) for text, _ in notes),
            *(text_width(word, 14) for word in re.split(r"[ \n]", body_text)),
        )
        rows_above = sum(height for *_, height in rows) + 18 * len(notes) + 2
        width, fits = _photo_width(
            event, event.photo.ratio, rows_above, need, body_text
        )
        photo = _photo(event, width)
        if fits:
            inner = (
                f'{head}<table {_TABLE} width="100%"><tr><td valign="middle" '
                f'style="padding-right:{_GAP}px">{beside}{body}</td>'
                f'<td width="{width}" valign="middle" style="width:{width}px;'
                f'padding-top:3px">{photo}</td></tr></table>'
            )
        else:
            inner = (
                f'{head}<table {_TABLE} align="right" width="{width}" '
                f'style="width:{width}px;float:right;margin:4px 0 0 {_GAP}px">'
                f"<tr><td>{photo}</td></tr></table>{beside}{body}"
            )
    elif event.photo:
        photo = _photo(event, _CARD_WIDTH)
        inner = f'{head}<div style="padding:4px 0 3px">{photo}</div>{beside}{body}'
    rule = "" if first else "border-top:2px dotted #a396bd"
    return (
        f'<table {_TABLE} width="100%" style="{rule}"><tr><td valign="top" '
        f'style="padding:7px 0 8px">{inner}</td></tr></table>'
    )


def _day_html(
    day: date, events: Sequence[EmailEvent], heading: DayHeading | None
) -> str:
    heading = heading or DayHeading()
    color = _WEEKDAY_COLORS[day.weekday()]
    weekend = " 🎈" if day.weekday() >= 5 else ""
    off = f" &nbsp;{_chip(f'🏡 {heading.off}', _OFF)}" if heading.off else ""
    cards = "".join(
        _event_html(event, first=index == 0) for index, event in enumerate(events)
    )
    return (
        f'<table {_TABLE} width="100%" bgcolor="{color}" style="background:{color};'
        'border-radius:16px;margin-top:8px"><tr><td style="padding:7px 12px 5px">'
        f'<table {_TABLE} width="100%"><tr><td style="font-size:17px;line-height:22px;'
        f'font-weight:bold;color:{_INK}">{day:%A} {day.day}{weekend}{off}</td>'
        '<td align="right" style="font-size:14px;line-height:22px;white-space:nowrap;'
        f'color:{_SOFT}">{_esc(heading.weather)}</td></tr></table>'
        f"{cards}</td></tr></table>"
    )


def _favorite_html(event: EmailEvent) -> str:
    photo = (
        '<td width="112" align="right" valign="middle" style="width:112px;'
        f'padding:7px 8px">{_photo(event, 104)}</td>'
        if event.photo
        else ""
    )
    return (
        f'<table {_TABLE} width="100%" bgcolor="#ffffff" style="background:#ffffff;'
        f'border:2px solid {_FAVORITE};border-radius:12px;margin:7px 0 5px"><tr>'
        '<td valign="middle" style="padding:7px 0 7px 10px">'
        f"{_row(f'{_HEART} Your favorite is this week', 13, 18, _FAVORITE, bold=True)}"
        f'<a href="{_esc(event.details_url)}" style="display:block;'
        f'text-decoration:none">{_row(_esc(event.title), 18, 24, _LINK, bold=True)}'
        f"{_row(f'{event.day:%A} {_esc(event.time)}', 14, 20, _INK, bold=True)}</a>"
        f"</td>{photo}</tr></table>"
    )


def _heading_html(email: WeeklyEmail) -> str:
    icons = " ".join(dict.fromkeys(event.icon for event in email.events))
    span = date_range(email.week_start, email.week_end)
    summary = (
        f"{span} · {count_events(email.count)} &nbsp;{icons}" if email.events else span
    )
    parts = [
        _row(f"📚 {_esc(email.title)}", 22, 27, _INK, bold=True),
        _row(summary, 14, 20, _INK),
    ]
    if favorite := _favorite(email):
        parts.append(_favorite_html(favorite))
    problems = [
        text
        for failed, text in (
            (email.calendar_failed, "Calendar unavailable, days off not shown"),
            (email.listings_failed, "Some library listings couldn’t be read"),
        )
        if failed
    ]
    parts += [_row(f"⚠️ {text}", 14, 21, _PROBLEM, bold=True) for text in problems]
    parts += [
        _row(f"🏡 {_esc(text)}", 14, 21, _OFF, bold=True) for text in email.days_off
    ]
    if email.next_weekend:
        text = f"🎈 Next weekend event: {email.next_weekend}"
        parts.append(_row(text, 14, 21, _SOFT, bold=True))
    return (
        f'<table {_TABLE} width="100%" bgcolor="#e4dbfa" style="background:#e4dbfa;'
        f'border-radius:16px"><tr><td style="padding:10px 12px">{"".join(parts)}'
        "</td></tr></table>"
    )


def _coming_html(event: ComingEvent) -> str:
    chip = f"&nbsp; {_chip(f'{_HEART} Favorite', _FAVORITE)}" if event.favorite else ""
    near = f"&nbsp;{_HEART}" if event.near and not event.favorite else ""
    return (
        '<tr><td width="27" valign="top" style="width:27px;font-size:15px;'
        f'line-height:19px;padding:4px 0">{event.icon}</td><td valign="top" '
        f'style="font-size:13px;line-height:18px;color:{_SOFT};padding:4px 0">'
        f'<a href="{_esc(event.details_url)}" style="display:block;color:{_SOFT};'
        f'text-decoration:none">{_row(_esc(event.title) + chip, 14, 19, _LINK, bold=True)}'
        f'<b style="color:{_INK}">{_esc(event.when)}</b> · '
        f'<span style="display:inline-block">{_esc(event.place)}{near}</span>'
        "</a></td></tr>"
    )


def _section_html(title: str, inner: str) -> str:
    return (
        f'<table {_TABLE} width="100%" bgcolor="{_LATER}" style="background:{_LATER};'
        'border-radius:16px;margin-top:8px"><tr><td style="padding:9px 12px 10px">'
        f'<div style="font-size:17px;line-height:22px;font-weight:bold;color:{_INK};'
        f'padding-bottom:3px">{title}</div>{inner}</td></tr></table>'
    )


def _next_week_html(email: WeeklyEmail) -> str:
    rows = [(event.day, 1, _coming_html(event)) for event in email.next_week]
    for day, off, events in email.next_week_off:
        heading = (
            '<tr><td colspan="2" style="font-size:14px;line-height:22px;'
            f'font-weight:bold;color:{_INK};padding:5px 0 1px">{day:%A}, '
            f"{short_date(day)} &nbsp;{_chip(f'🏡 {off}', _OFF)}</td></tr>"
        )
        rows.append((day, 0, heading + "".join(_coming_html(e) for e in events)))
    listed = "".join(markup for _, _, markup in sorted(rows, key=lambda row: row[:2]))
    inner = f'<table {_TABLE} width="100%">{listed}</table>' if listed else ""
    if count := email.next_week_regulars:
        text = f"{count} weekday regular{'' if count == 1 else 's'}, in next Sunday’s email"
        inner += (
            f'<div style="font-size:13px;line-height:20px;color:{_SOFT};'
            f'padding-top:3px">{"Plus " if listed else ""}{text}</div>'
        )
    if not inner:
        return ""
    start = email.week_end + timedelta(days=1)
    span = date_range(start, start + timedelta(days=6))
    return _section_html(
        f'Next week <span style="font-size:14px;font-weight:normal;color:{_SOFT}">'
        f"{span}</span>",
        inner,
    )


def render_html(email: WeeklyEmail) -> str:
    days = "".join(
        _day_html(day, tuple(events), email.days.get(day))
        for day, events in groupby(email.events, key=lambda event: event.day)
    )
    if not days:
        days = (
            '<div style="padding:18px 12px 6px;font-size:16px;line-height:23px;'
            f'text-align:center;color:{_INK}"><div style="font-size:44px;'
            f'line-height:52px">🧸💤</div>No library events match {_esc(email.name)} '
            "this week.</div>"
        )
    later = "".join(_coming_html(event) for event in email.later)
    later = (
        _section_html("Later", f'<table {_TABLE} width="100%">{later}</table>')
        if later
        else ""
    )
    links = (
        ("https://openrouteservice.org/", "openrouteservice.org"),
        ("https://heigit.org/", "HeiGIT"),
        ("https://www.openstreetmap.org/copyright", "OpenStreetMap"),
    )
    service, maker, map_data = (
        f'<a href="{url}" style="color:{_SOFT}">{label}</a>' for url, label in links
    )
    credit = f"© {service} by {maker} · © {map_data}" if email.credit_routes else ""
    # The filler keeps the first card's words out of the inbox line.
    preheader = (
        '<div style="display:none;max-height:0;overflow:hidden">'
        f"{_esc(email.preheader)}{'&#847;&zwnj;&nbsp;' * 60}</div>"
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light only">'
        '<meta name="supported-color-schemes" content="light">'
        f"<title>{_esc(email.title)}</title></head>"
        '<body style="margin:0;padding:0;background:#ffffff;'
        f'font-family:Roboto,Arial,sans-serif;color:{_INK}">{preheader}'
        f'<table {_TABLE} width="100%" bgcolor="#ffffff"><tr><td align="center">'
        f'<table {_TABLE} width="100%" style="max-width:600px;text-align:left"><tr>'
        f'<td style="padding:8px 0 0">{_heading_html(email)}{days}'
        f"{_next_week_html(email)}{later}"
        '<div style="padding:12px 2px 20px;font-size:12px;line-height:18px;'
        f'color:{_SOFT}">{credit}</div></td></tr></table></td></tr></table>'
        "</body></html>"
    )


def render_plain_text(email: WeeklyEmail) -> str:
    """Give a client without HTML the same dates and links in short."""

    lines = [
        email.title,
        f"{date_range(email.week_start, email.week_end)}, {count_events(email.count)}",
    ]
    if email.listings_failed:
        lines.append("Some library listings couldn’t be read")
    if email.calendar_failed:
        lines.append("Calendar unavailable, days off not shown")
    lines += email.days_off
    for day, events in groupby(email.events, key=lambda event: event.day):
        lines += ["", f"{day:%A} {day.day}"]
        for event in events:
            facts = (event.status, event.time, event.title, event.place, event.ages)
            lines.append(f"- {', '.join(fact for fact in facts if fact)}")
            lines.append(f"  {event.details_url}")
    upcoming = [*email.next_week]
    for _day, _off, coming in email.next_week_off:
        upcoming += coming
    upcoming = sorted(upcoming, key=lambda event: event.day) + list(email.later)
    if upcoming:
        lines += ["", "Coming up"]
        lines += [
            f"- {short_date(e.day)}, {e.title}, {e.place}: {e.details_url}"
            for e in upcoming
        ]
    return "\n".join(lines)
