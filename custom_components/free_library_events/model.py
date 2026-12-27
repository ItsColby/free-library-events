"""Free Library event model, feed parsing, and event normalization."""

from __future__ import annotations

import calendar
import re
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from html.parser import HTMLParser
from typing import Literal
from zoneinfo import ZoneInfo

TIMEZONE = "America/New_York"
LIBRARY_TIME_ZONE = ZoneInfo(TIMEZONE)
FILTER_MODE_FITS: dict[str, frozenset[str]] = {
    "Strict": frozenset({"best"}),
    "Recommended": frozenset({"best", "good", "possible"}),
    "Broad": frozenset({"best", "good", "possible", "broad"}),
}
EN_DASH = "\N{EN DASH}"
MAX_CHILD_NAME_LENGTH = 80
MAX_DESCRIPTION_LINKS = 50
MAX_EVENT_DESCRIPTION_LENGTH = 50_000
MAX_EVENT_TITLE_LENGTH = 500
MAX_PARSED_RSS_ITEMS = 100
MAX_URL_LENGTH = 2_048
PUBLISHER_ORIGIN = "https://libwww.freelibrary.org"
TRUSTED_PUBLISHER_HOSTS = frozenset({"libwww.freelibrary.org", "www.freelibrary.org"})

# The library publishes the category names. The overlapping age windows are local.
AGE_CATEGORY_WINDOWS: tuple[tuple[str, float, float], ...] = (
    ("Baby", 0, 36),
    ("Toddler", 9, 48),
    ("Preschool", 30, 72),
    ("School Age", 60, 156),
    ("Young Adult", 144, 228),
    ("Adult", 216, float("inf")),
    ("Senior", 720, float("inf")),
)
AGE_CATEGORY_ORDER = {
    category: index
    for index, (category, _minimum, _maximum) in enumerate(AGE_CATEGORY_WINDOWS)
}
ADULT_START_MONTHS = 18 * 12
MINOR_SOURCE_CATEGORIES = tuple(
    category
    for category, minimum, _maximum in AGE_CATEGORY_WINDOWS
    if minimum < ADULT_START_MONTHS
)


@dataclass(frozen=True, slots=True)
class Branch:
    """A supported Free Library branch."""

    code: str
    name: str
    address: str
    latitude: float
    longitude: float
    short_name: str = ""

    @property
    def rss_url(self) -> str:
        return f"{PUBLISHER_ORIGIN}/rss/eventsrss.cfm?location={self.code}"

    def rss_url_for_age(self, age_category: str, event_type: str | None = None) -> str:
        """Return the official custom feed for this branch and age category.

        An event type narrows the feed to one publisher event type.
        """

        if age_category not in AGE_CATEGORY_ORDER:
            raise ValueError(f"Unsupported official age category: {age_category}")
        query = {"age": age_category}
        if event_type:
            query["type"] = event_type
        return f"{self.rss_url}&{urllib.parse.urlencode(query)}"

    @property
    def calendar_url(self) -> str:
        return f"{PUBLISHER_ORIGIN}/calendar/?location_code={self.code}"


BRANCHES = {
    branch.code: branch
    for branch in (
        Branch(
            "AND",
            "Andorra Library",
            "705 East Cathedral Road, Philadelphia, PA 19128-2106",
            40.064376,
            -75.238454,
        ),
        Branch(
            "COB",
            "Blanche A. Nixon/Cobbs Creek Library",
            "5800 Cobbs Creek Parkway, Philadelphia, PA 19143-3036",
            39.945718,
            -75.241585,
        ),
        Branch(
            "BHR",
            "Bushrod Library",
            "6304 Castor Avenue, Philadelphia, PA 19149-2731",
            40.038654,
            -75.078606,
        ),
        Branch(
            "BUS",
            "Bustleton Library",
            "10199 Bustleton Avenue, Philadelphia, PA 19116-3718",
            40.107771,
            -75.026194,
        ),
        Branch(
            "CBM",
            "Cecil B. Moore Library",
            "2320 Cecil B. Moore Avenue, Philadelphia, PA 19121-2927",
            39.980508,
            -75.173545,
        ),
        Branch(
            "DUR",
            "Charles L. Durham Library",
            "3320 Haverford Avenue, Philadelphia, PA 19104-2021",
            39.963873,
            -75.19116,
        ),
        Branch(
            "SWK",
            "Charles Santore Library",
            "932 South 7th Street, Philadelphia, PA 19147-2932",
            39.937044,
            -75.155274,
        ),
        Branch(
            "CHH",
            "Chestnut Hill Library",
            "8711 Germantown Avenue, Philadelphia, PA 19118-2716",
            40.077826,
            -75.209323,
        ),
        Branch(
            "OGN",
            "David Cohen Ogontz Library",
            "6017 Ogontz Avenue, Philadelphia, PA 19141-1311",
            40.047114,
            -75.150741,
        ),
        Branch(
            "WOL",
            "Dwight Evans Library of West Oak Lane",
            "2000 East Washington Lane, Philadelphia, PA 19138-1344",
            40.067167,
            -75.157694,
            short_name="West Oak Lane",
        ),
        Branch(
            "ESW",
            "Eastwick Library",
            "2851 Island Avenue, Philadelphia, PA 19153-2314",
            39.905959,
            -75.240347,
        ),
        Branch(
            "FAL",
            "Falls of Schuylkill Library",
            "3501 Midvale Avenue, Philadelphia, PA 19129-1633",
            40.01432,
            -75.19236,
        ),
        Branch(
            "FSH",
            "Fishtown Community Library",
            "1217 East Montgomery Avenue, Philadelphia, PA 19125-3445",
            39.971922,
            -75.127201,
        ),
        Branch(
            "FOX",
            "Fox Chase Library",
            "501 Rhawn Street, Philadelphia, PA 19111-2504",
            40.076739,
            -75.08193,
        ),
        Branch(
            "FRK",
            "Frankford Library",
            "4634 Frankford Avenue, Philadelphia, PA 19124-5804",
            40.015751,
            -75.085086,
        ),
        Branch(
            "FFB",
            "Fumo Family Library",
            "2437 South Broad Street, Philadelphia, PA 19148-3508",
            39.920143,
            -75.170282,
        ),
        Branch(
            "GRO",
            "Greater Olney Library",
            "5501 North 5th Street, Philadelphia, PA 19120-2805",
            40.034839,
            -75.130606,
        ),
        Branch(
            "HAD",
            "Haddington Library",
            "446 North 65th Street, Philadelphia, PA 19151-4003",
            39.970627,
            -75.249613,
        ),
        Branch(
            "HAV",
            "Haverford Library",
            "5543 Haverford Avenue, Philadelphia, PA 19139-1432",
            39.967687,
            -75.231634,
        ),
        Branch(
            "HOL",
            "Holmesburg Library",
            "7810 Frankford Avenue, Philadelphia, PA 19136-3013",
            40.040422,
            -75.031767,
        ),
        Branch(
            "IND",
            "Independence Library",
            "18 South 7th Street, Philadelphia, PA 19106-2314",
            39.9504517,
            -75.1524099,
        ),
        Branch(
            "NWR",
            "Joseph E. Coleman Northwest Regional Library",
            "68 West Chelten Avenue, Philadelphia, PA 19144-2795",
            40.034068,
            -75.17603,
            short_name="Northwest Regional",
        ),
        Branch(
            "KDR",
            "Katharine Drexel Library",
            "11099 Knights Road, Philadelphia, PA 19154-3516",
            40.083952,
            -74.973351,
        ),
        Branch(
            "KEN",
            "Kensington Library",
            "104 West Dauphin Street, Philadelphia, PA 19133-3701",
            39.984649,
            -75.132668,
        ),
        Branch(
            "KNG",
            "Kingsessing Library",
            "1201 South 51st Street, Philadelphia, PA 19143-4353",
            39.942022,
            -75.218217,
        ),
        Branch(
            "LWN",
            "Lawncrest Library",
            "6098 Rising Sun Avenue, Philadelphia, PA 19111-6009",
            40.046128,
            -75.100141,
        ),
        Branch(
            "LBH",
            "Library of Accessible Media for Pennsylvanians (LAMP)",
            "1500 Spring Garden Street, Suite 230, Philadelphia, PA 19130-4067",
            39.96234,
            -75.16398,
            short_name="LAMP",
        ),
        Branch(
            "LEH",
            "Lillian Marrero Library",
            "601 West Lehigh Avenue, Philadelphia, PA 19133-2228",
            39.992777,
            -75.142489,
        ),
        Branch(
            "LOG",
            "Logan Library",
            "1333 Wagner Avenue, Philadelphia, PA 19141-2916",
            40.031771,
            -75.145317,
        ),
        Branch(
            "LOV",
            "Lovett Memorial Library",
            "6945 Germantown Avenue, Philadelphia, PA 19119-2189",
            40.056795,
            -75.187708,
        ),
        Branch(
            "WPR",
            "Lucien E. Blackwell West Philadelphia Regional Library",
            "125 South 52nd Street, Philadelphia, PA 19139-3408",
            39.95747,
            -75.225064,
            short_name="West Philadelphia",
        ),
        Branch(
            "MPS",
            "McPherson Square Library",
            "601 East Indiana Avenue, Philadelphia, PA 19134-3042",
            39.994807,
            -75.118866,
        ),
        Branch(
            "NIC",
            "Nicetown-Tioga Library",
            "3720 North Broad Street, Philadelphia, PA 19140-3608",
            40.009997,
            -75.151435,
        ),
        Branch(
            "NER",
            "Northeast Regional Library",
            "2228 Cottman Avenue, Philadelphia, PA 19149-1297",
            40.048129,
            -75.061497,
        ),
        Branch(
            "OAK",
            "Oak Lane Library",
            "6614 North 12th Street, Philadelphia, PA 19126-3299",
            40.054588,
            -75.13783,
        ),
        Branch(
            "OVP",
            "Overbrook Park Library",
            "7422 Haverford Avenue, Philadelphia, PA 19151-2995",
            39.976015,
            -75.264032,
        ),
        Branch(
            "CEN",
            "Parkway Central Library",
            "1901 Vine Street, Philadelphia, PA 19103-1189",
            39.959302,
            -75.171102,
        ),
        Branch(
            "PAC",
            "Paschalville Library",
            "6942 Woodland Avenue, Philadelphia, PA 19142-1823",
            39.920461,
            -75.240919,
        ),
        Branch(
            "PCI",
            "Philadelphia City Institute",
            "1905 Locust Street, Philadelphia, PA 19103-5730",
            39.949453,
            -75.173354,
        ),
        Branch(
            "QMB",
            "Queen Memorial Library",
            "1201 South 23rd Street, Philadelphia, PA 19146-4316",
            39.937753,
            -75.181205,
        ),
        Branch(
            "RGR",
            "Ramonita G. de Rodriguez Library",
            "600 West Girard Avenue, Philadelphia, PA 19123-1311",
            39.970119,
            -75.146879,
        ),
        Branch(
            "RIC",
            "Richmond Library",
            "2987 Almond Street, Philadelphia, PA 19134-4955",
            39.982814,
            -75.108367,
        ),
        Branch(
            "ROX",
            "Roxborough Library",
            "6245 Ridge Avenue, Philadelphia, PA 19128-2630",
            40.036728,
            -75.218216,
        ),
        Branch(
            "SPB",
            "South Philadelphia Library",
            "1700 South Broad Street, Philadelphia, PA 19145-2392",
            39.929173,
            -75.169286,
        ),
        Branch(
            "TAC",
            "Tacony Library",
            "6742 Torresdale Avenue, Philadelphia, PA 19135-2416",
            40.025352,
            -75.045235,
        ),
        Branch(
            "PAS",
            "Thomas F. Donatucci, Sr. Library",
            "1935 West Shunk Street, Philadelphia, PA 19145-4234",
            39.91959,
            -75.180118,
        ),
        Branch(
            "TOR",
            "Torresdale Library",
            "3079 Holme Avenue, Philadelphia, PA 19136-1101",
            40.056902,
            -75.015838,
        ),
        Branch(
            "WAD",
            "Wadsworth Library",
            "1500 Wadsworth Avenue, Philadelphia, PA 19150-1699",
            40.078962,
            -75.173719,
        ),
        Branch(
            "WAL",
            "Walnut Street West Library",
            "201 South 40th Street, Philadelphia, PA 19104-3542",
            39.953818,
            -75.202468,
        ),
        Branch(
            "WEL",
            "Welsh Road Library",
            "9233 Roosevelt Boulevard, Philadelphia, PA 19114-2205",
            40.074105,
            -75.032096,
        ),
        Branch(
            "WHT",
            "Whitman Library",
            "200 Snyder Avenue, Philadelphia, PA 19148-2620",
            39.921607,
            -75.150325,
        ),
        Branch(
            "WID",
            "Widener Library",
            "2808 West Lehigh Avenue, Philadelphia, PA 19132-3296",
            39.996718,
            -75.177622,
        ),
        Branch(
            "WYN",
            "Wynnefield Library",
            "5325 Overbrook Avenue, Philadelphia, PA 19131-1498",
            39.995122,
            -75.23357,
        ),
        Branch(
            "WYO",
            "Wyoming Library",
            "231 East Wyoming Avenue, Philadelphia, PA 19120-4439",
            40.021367,
            -75.120697,
        ),
    )
}


@dataclass(frozen=True, slots=True)
class DescriptionLink:
    """A safe link explicitly embedded in official RSS description HTML."""

    label: str
    url: str


@dataclass(frozen=True, slots=True)
class DescriptionNode:
    """One node in preorder, with an exclusive subtree end for containers."""

    tag: str
    value: str = ""
    end: int = 0
    link_label: str = ""

    @property
    def source_text(self) -> str:
        return self.value if self.tag in {"text", "boundary", "br"} else ""


@dataclass(frozen=True, slots=True)
class Description:
    """A frozen tree stored in preorder so deeply nested markup stays safe.

    Boundary nodes retain source breaks even when recovery changes the containers.
    """

    nodes: tuple[DescriptionNode, ...] = ()
    text: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "text", _description_text(self.source_text))

    @property
    def source_text(self) -> str:
        return "".join(node.source_text for node in self.nodes)

    @property
    def links(self) -> tuple[DescriptionLink, ...]:
        return tuple(
            DescriptionLink(node.link_label, node.value)
            for node in self.nodes
            if node.link_label
        )

    @property
    def node_count(self) -> int:
        return sum(node.tag != "boundary" for node in self.nodes)

    def prefix(self, length: int, suffix: str) -> Description:
        """Keep a prefix measured in whitespace-collapsed characters."""

        if not length:
            return (
                Description(
                    (DescriptionNode("p", end=2), DescriptionNode("text", suffix))
                )
                if suffix
                else Description()
            )
        end = 0
        for word in re.finditer(r"\S+", self.source_text):
            if length <= len(word[0]):
                end = word.start() + length
                break
            length -= len(word[0]) + 1

        for index, node in enumerate(self.nodes):
            if node.source_text and end <= len(node.source_text):
                stop = index + 1
                prefix = [
                    replace(ancestor, end=stop) if ancestor.end > stop else ancestor
                    for ancestor in self.nodes[:index]
                ]
                prefix.append(replace(node, value=node.value[:end] + suffix))
                return Description(tuple(prefix))
            end -= len(node.source_text)
        raise ValueError("Description prefix exceeds source text")


@dataclass(frozen=True, slots=True)
class Event:
    """A normalized Free Library event."""

    title: str
    event_date: date
    start_time: time
    body: Description
    link: str
    image_url: str
    branch: Branch
    age_categories: tuple[str, ...] = ()
    end_at: datetime | None = None
    related_links: tuple[DescriptionLink, ...] | None = None
    venue: str = ""
    room: str = ""
    modality: Literal["in_person", "online", "hybrid"] = "in_person"

    @property
    def description(self) -> str:
        return self.body.text

    @property
    def links(self) -> tuple[DescriptionLink, ...]:
        return self.body.links if self.related_links is None else self.related_links

    @property
    def starts_at(self) -> datetime:
        return datetime.combine(self.event_date, self.start_time)


type FitRank = Literal["best", "good", "possible", "broad", "exclude"]


def _library_time_to_utc(wall_time: datetime) -> datetime:
    """Use the first occurrence of a repeated source time and roll gaps forward."""
    return wall_time.replace(tzinfo=LIBRARY_TIME_ZONE).astimezone(UTC)


def event_calendar_span(
    event: Event, duration_minutes: int
) -> tuple[datetime, datetime]:
    """Resolve an occurrence to the same instants for all calendar exports."""
    wall_start = event.starts_at
    start = _library_time_to_utc(wall_start)
    if event.end_at is None:
        return start, start + timedelta(minutes=duration_minutes)

    end = _library_time_to_utc(event.end_at)
    if end <= start:
        # A skipped start hour can map past the stated end. Keep the stated span.
        end = start + (event.end_at - wall_start)
    return start, end


def format_calendar_timestamp(value: datetime) -> str:
    """Format an instant as a compact UTC timestamp for calendar exports."""

    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _safe_http_url(value: str, base_url: str = "") -> str:
    try:
        value = value.strip()
        if not value or value[0] in "#?" or len(value) > MAX_URL_LENGTH:
            # A fragment-only or query-only href resolves to the base page.
            return ""
        url = urllib.parse.urljoin(base_url, value)
        if len(url) > MAX_URL_LENGTH:
            return ""
        parsed = urllib.parse.urlparse(url)
        hostname = parsed.hostname
    except ValueError:
        return ""
    return (
        url
        if parsed.scheme in {"http", "https"}
        and parsed.netloc
        and hostname
        and parsed.username is None
        and parsed.password is None
        else ""
    )


class _DescriptionParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.nodes: list[DescriptionNode] = []
        self._stack: list[tuple[str, str, int]] = []
        self._suppressed_depth = 0
        self._link_start: int | None = None
        self._link_occurrences: set[tuple[DescriptionLink, int]] = set()

    def _record_link(self) -> None:
        # Publish a link only at a source end tag, even if markup recovery
        # already closed its rendered anchor.
        start = self._link_start
        self._link_start = None
        if start is None:
            return
        parts = (node.value for node in self.nodes[start + 1 :] if node.tag == "text")
        label = " ".join(" ".join(parts).split())
        if not label:
            return
        anchor = self.nodes[start]
        link = DescriptionLink(label, anchor.value)
        # Identical labels that span separate HTML text runs can still
        # represent the same occurrence in the normalized description.
        text = _description_text("".join(node.source_text for node in self.nodes))
        occurrence = (link, max(text.count(label) - 1, 0))
        if occurrence not in self._link_occurrences:
            self._link_occurrences.add(occurrence)
            self.nodes[start] = replace(anchor, link_label=label)

    def _close_from(self, index: int) -> None:
        for _source, _tag, start in self._stack[index:]:
            self.nodes[start] = replace(self.nodes[start], end=len(self.nodes))
        del self._stack[index:]

    def _last_stack_index(
        self, matches: Callable[[tuple[str, str, int]], bool], *, after: int = -1
    ) -> int:
        """Return the innermost matching open element above ``after``, or -1."""
        return next(
            (
                index
                for index in range(len(self._stack) - 1, after, -1)
                if matches(self._stack[index])
            ),
            -1,
        )

    def _close_open_paragraph(self) -> None:
        matching_index = self._last_stack_index(lambda entry: entry[1] == "p")
        if matching_index >= 0:
            self._close_from(matching_index)

    def _open(self, source_tag: str, tag: str, value: str = "") -> None:
        self._stack.append((source_tag, tag, len(self.nodes)))
        self.nodes.append(DescriptionNode(tag, value))

    def _ensure_text_container(self) -> None:
        if any(
            output_tag in {"p", "li"} for _source, output_tag, _index in self._stack
        ):
            return
        if any(
            output_tag in {"ul", "ol"} for _source, output_tag, _index in self._stack
        ):
            self._open("__implicit_list_item__", "li")
            return
        self._open("__implicit_paragraph__", "p")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: C901
        if self._suppressed_depth:
            self._suppressed_depth += 1
            return
        if tag in {"script", "style"}:
            self._suppressed_depth = 1
            return
        if tag in {"p", "li", "div"}:
            self.nodes.append(DescriptionNode("boundary", "\n\n"))
        if tag == "br":
            self._ensure_text_container()
            self.nodes.append(DescriptionNode("br", "\n"))
            return

        output_tag = ""
        href = ""
        if tag in {"p", "div"}:
            self._close_open_paragraph()
            output_tag = "p"
        elif tag in {"strong", "b"}:
            self._ensure_text_container()
            output_tag = "strong"
        elif tag in {"em", "i"}:
            self._ensure_text_container()
            output_tag = "em"
        elif tag in {"ul", "ol"}:
            self._close_open_paragraph()
            output_tag = tag
        elif tag == "li":
            self._close_open_paragraph()
            list_index = self._last_stack_index(lambda entry: entry[1] in {"ul", "ol"})
            open_item_index = self._last_stack_index(
                lambda entry: entry[1] == "li", after=list_index
            )
            if open_item_index >= 0:
                self._close_from(open_item_index)
            if list_index < 0:
                self._open("__implicit_list__", "ul")
            output_tag = "li"
        elif tag == "a":
            href = _safe_http_url(dict(attrs).get("href") or "", self.base_url)
            self._link_start = None
            if href:
                self._ensure_text_container()
                self._link_start = len(self.nodes)
                output_tag = "a"
        if output_tag:
            self._open(tag, output_tag, href)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag != "br":
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._suppressed_depth:
            self._suppressed_depth -= 1
            return
        if tag == "a":
            self._record_link()
        if tag in {"p", "li", "div"}:
            self.nodes.append(DescriptionNode("boundary", "\n\n"))
        if tag in {"p", "div"}:
            self._close_open_paragraph()
            return
        matching_index = self._last_stack_index(lambda entry: entry[0] == tag)
        if matching_index < 0:
            return
        self._close_from(matching_index)

    def handle_data(self, data: str) -> None:
        if self._suppressed_depth:
            return
        if not data.strip() and not self._stack:
            self.nodes.append(DescriptionNode("boundary", data))
            return
        self._ensure_text_container()
        self.nodes.append(DescriptionNode("text", data))

    def description(self) -> Description:
        self._close_from(0)
        return Description(tuple(self.nodes))


def current_week_start(reference_date: date) -> date:
    """Return the Monday that starts the reference date's Monday-Sunday week."""

    return reference_date - timedelta(days=reference_date.weekday())


def digest_week_bounds(reference_date: date) -> tuple[date, date]:
    """Return the inclusive digest week starting on or after the reference date."""

    monday = reference_date + timedelta(days=(7 - reference_date.weekday()) % 7)
    return monday, monday + timedelta(days=6)


def normalize_display_name(value: str, maximum: int) -> str | None:
    """Collapse whitespace and reject oversized names or remaining control characters."""

    name = " ".join(value.split())
    if len(name) > maximum or any(
        ord(character) < 32 or ord(character) == 127 for character in name
    ):
        return None
    return name


def normalize_child_name(value: object) -> str:
    """Return a bounded single-line display name safe for email subjects."""

    if not isinstance(value, str):
        raise TypeError("invalid_child_name")
    child_name = normalize_display_name(value, MAX_CHILD_NAME_LENGTH)
    if child_name is None:
        raise ValueError("invalid_child_name")
    if not child_name:
        raise ValueError("child_name_required")
    return child_name


def add_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def age_on(birth_date: date, event_date: date) -> tuple[int, int, int]:
    """Return complete years, months, and days on an event date."""

    if event_date < birth_date:
        raise ValueError("Event date cannot precede birth date")
    months = (
        (event_date.year - birth_date.year) * 12 + event_date.month - birth_date.month
    )
    anchor = add_months(birth_date, months)
    if anchor > event_date:
        months -= 1
        anchor = add_months(birth_date, months)
    return months // 12, months % 12, (event_date - anchor).days


def age_in_months(birth_date: date, event_date: date) -> float:
    years, months, days = age_on(birth_date, event_date)
    return years * 12 + months + days / 30.4375


def age_categories_for_window(
    birth_date: date,
    start_date: date,
    end_date: date,
) -> tuple[str, ...]:
    """Return age filters for the part of a range on or after birth."""

    if end_date < start_date:
        raise ValueError("Age-category window end cannot precede its start")
    if end_date < birth_date:
        return ()
    start_months = age_in_months(birth_date, max(start_date, birth_date))
    end_months = age_in_months(birth_date, end_date)
    return tuple(
        category
        for category, minimum, maximum in AGE_CATEGORY_WINDOWS
        if end_months >= minimum and start_months < maximum
    )


def source_age_categories_for_window(
    birth_date: date,
    start_date: date,
    end_date: date,
) -> tuple[str, ...]:
    """Return official age feeds that preserve useful publisher provenance.

    A minor's source plan includes every official child/teen category so an
    inclusive event remains discoverable even when the publisher assigned it a
    narrower category. At adulthood the plan follows only official categories
    whose local semantic windows overlap the person's age. A window crossing
    adulthood retains both sides automatically, so the plan advances without
    household-specific literals.
    """

    categories = set(age_categories_for_window(birth_date, start_date, end_date))
    if not categories:
        return ()
    if age_in_months(birth_date, max(start_date, birth_date)) < ADULT_START_MONTHS:
        categories.update(MINOR_SOURCE_CATEGORIES)
    return tuple(category for category in AGE_CATEGORY_ORDER if category in categories)


def format_age(birth_date: date, event_date: date) -> str:
    """Return a conversational age without day-level precision."""

    years, months, _ = age_on(birth_date, event_date)
    completed_months = years * 12 + months
    if completed_months < 2:
        completed_weeks = (event_date - birth_date).days // 7
        if completed_weeks == 0:
            return "under 1 week"
        return f"{completed_weeks} week" + ("s" if completed_weeks != 1 else "")
    if completed_months < 24:
        return f"{completed_months} months"
    if years < 5 and 5 <= months <= 7:
        return f"{years}½ years"
    return f"{years} years"


def format_time(value: time) -> str:
    return value.strftime("%I:%M %p").lstrip("0")


def format_event_time(event: Event) -> str:
    """Return a start time and any confident official end time."""

    start, end = event_calendar_span(event, duration_minutes=0)
    local_start = start.astimezone(LIBRARY_TIME_ZONE)
    start_label = format_time(local_start.time())
    if event.end_at is None:
        return start_label
    local_end = end.astimezone(LIBRARY_TIME_ZONE)
    end_label = format_time(local_end.time())
    if local_start.utcoffset() != local_end.utcoffset():
        start_label += f" {local_start:%Z}"
        end_label += f" {local_end:%Z}"
    return f"{start_label} {EN_DASH} {end_label}"


TIME_RANGE_RE = re.compile(
    r"\b(?P<start_hour>\d{1,2})(?::(?P<start_minute>\d{2}))?\s*"
    r"(?P<start_meridiem>a\.?m\.?|p\.?m\.?)?\s*"
    r"(?:-|\u2013|\u2014|to)\s*"
    r"(?P<end_hour>\d{1,2})(?::(?P<end_minute>\d{2}))?\s*"
    r"(?P<end_meridiem>a\.?m\.?|p\.?m\.?)\b",
    re.IGNORECASE,
)
DURATION_RES = (
    re.compile(
        r"\b(?:this|the)\s+"
        r"(?:event|program|class|session|storytime|workshop)\s+"
        r"(?:lasts?|runs?)\s+(?:for\s+)?(?P<minutes>\d{1,3})\s+minutes?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?P<minutes>\d{1,3})[- ]minute\s+"
        r"(?:event|program|class|session|storytime|workshop)\b",
        re.IGNORECASE,
    ),
)


def _clock_time(hour: str, minute: str | None, meridiem: str) -> time | None:
    value = int(hour)
    if not 1 <= value <= 12:
        return None
    minute_value = int(minute or 0)
    if not 0 <= minute_value <= 59:
        return None
    normalized_meridiem = meridiem.lower().replace(".", "")
    return time(value % 12 + (12 if normalized_meridiem == "pm" else 0), minute_value)


def explicit_end_at(
    event_date: date,
    start_time: time,
    description: str,
) -> datetime | None:
    """Return an end time only for an explicit range matching the event start."""

    for match in TIME_RANGE_RE.finditer(description):
        end_meridiem = match.group("end_meridiem")
        if start_meridiem := match.group("start_meridiem"):
            source_start = _clock_time(
                match.group("start_hour"),
                match.group("start_minute"),
                start_meridiem,
            )
        else:
            source_hour = int(match.group("start_hour"))
            source_minute = int(match.group("start_minute") or 0)
            published_hour = start_time.hour % 12 or 12
            source_start = (
                start_time
                if (source_hour, source_minute) == (published_hour, start_time.minute)
                else None
            )
        source_end = _clock_time(
            match.group("end_hour"),
            match.group("end_minute"),
            end_meridiem,
        )
        if source_start != start_time or source_end is None:
            continue
        start_at = datetime.combine(event_date, start_time)
        end_at = datetime.combine(event_date, source_end)
        if source_end < start_time:
            end_at += timedelta(days=1)
        if timedelta(minutes=15) <= end_at - start_at <= timedelta(hours=8):
            return end_at
    start_at = datetime.combine(event_date, start_time)
    for pattern in DURATION_RES:
        if duration_match := pattern.search(description):
            duration = timedelta(minutes=int(duration_match.group("minutes")))
            if timedelta(minutes=15) <= duration <= timedelta(hours=8):
                end_at = _library_time_to_utc(start_at) + duration
                return end_at.astimezone(LIBRARY_TIME_ZONE).replace(tzinfo=None)
    return None


def _repair_bare_numeric_entities(value: str) -> str:
    def replace(match: re.Match[str]) -> str:
        codepoint = int(match.group(1))
        is_valid_html_character = (
            codepoint in {9, 10, 13}
            or 32 <= codepoint <= 0xD7FF
            or 0xE000 <= codepoint <= 0xFFFD
            or 0x10000 <= codepoint <= 0x10FFFF
        )
        return chr(codepoint) if is_valid_html_character else match.group(0)

    return re.sub(r"(?<!&)#(\d{2,6});", replace, value)


def _description_text(source_text: str) -> str:
    normalized: list[str] = []
    pending_paragraph = False
    for raw_line in source_text.splitlines():
        line = " ".join(raw_line.split())
        if line:
            if pending_paragraph and normalized:
                normalized.append("")
            normalized.append(line)
            pending_paragraph = False
        elif normalized:
            pending_paragraph = True
    return "\n".join(normalized)


def parse_description(
    raw_html: str, trailer: str = "", base_url: str = ""
) -> Description:
    """Build the safe description tree and remove the publisher's date trailer."""

    parser = _DescriptionParser(base_url)
    parser.feed(_repair_bare_numeric_entities(raw_html))
    parser.close()
    body = parser.description()
    if not trailer or not body.text.endswith(trailer):
        return body

    suffix = r"\s+".join(re.escape(word) for word in trailer.split())
    match = re.search(suffix + r"(?=\s*\Z)", body.source_text)
    assert match is not None
    offset = 0
    nodes = []
    for node in body.nodes:
        start = offset
        offset += len(node.source_text)
        if node.tag == "text" and start < match.end() and offset > match.start():
            nodes.append(
                replace(
                    node,
                    value=node.value[: max(0, match.start() - start)]
                    + node.value[match.end() - start :],
                )
            )
        else:
            nodes.append(node)
    return Description(tuple(nodes))


_VENUE_SUFFIX = (
    r"Park|Square|Playground|Garden|Museum|Community Center|Recreation Center|"
    r"Rec Center|School|Theater|Theatre|Studio|Gallery|Plaza|Courtyard|Field|"
    r"Pool|Market|Pavilion|Campus|Center"
)
_VENUE_NAME = rf"[A-Z][A-Za-z0-9&' .-]{{1,70}}?(?:{_VENUE_SUFFIX})"
_TITLE_VENUE_RE = re.compile(
    # Use the last location lead-in, not language text such as "in Spanish at".
    rf".*\b(?:at|in)\s+(?P<venue>{_VENUE_NAME})\s*[!?.]*$",
    re.IGNORECASE,
)
_DESCRIPTION_VENUE_RES = (
    re.compile(
        rf"\b(?:will take|takes) place at\s+(?P<venue>{_VENUE_NAME})\b",
        re.IGNORECASE,
    ),
    re.compile(rf"\bjoin us in\s+(?P<venue>{_VENUE_NAME})\b", re.IGNORECASE),
    re.compile(
        rf"\b(?:meet us|let['\u2019]s meet) at\s+(?P<venue>{_VENUE_NAME})\b",
        re.IGNORECASE,
    ),
    re.compile(rf"\blocated at\s+(?P<venue>{_VENUE_NAME})\b", re.IGNORECASE),
)
_ROOM_RES = (
    re.compile(
        r"\b(?:[Tt]he|[Oo]ur)[ \t]+"
        r"(?P<room>[A-Z][A-Za-z0-9&' -]{1,60}?[ \t]+"
        r"(?:Room|Auditorium|Courtyard|Pavilion))\b"
    ),
    # These words also name organizations, so the text must place the event there.
    re.compile(
        r"(?<!egister )(?<!egistration )(?<!ign up )\b(?:[Ii]n|[Aa]t|[Ii]nside|(?:[Ss]top|[Dd]rop)[ \t]+by)"
        r"[ \t]+(?:the|our)[ \t]+"
        r"(?P<room>[A-Z][A-Za-z0-9&' -]{1,60}?[ \t]+"
        r"(?:Department|Center|Studio|Gallery))\b"
    ),
    re.compile(r"\b(?P<room>Room[ \t]+(?:[A-Z]|\d{1,4}[A-Za-z]?))\b"),
    re.compile(
        r"\b(?P<room>(?:first|second|third|fourth|fifth|lower|ground)[ -]floor)\b",
        re.IGNORECASE,
    ),
)


def explicit_venue(title: str, description: str) -> str:
    """Return a confidently named off-site venue from published event text."""

    if (match := _TITLE_VENUE_RE.search(title)) and (
        venue := _named_venue(match.group("venue"))
    ):
        return venue
    for pattern in _DESCRIPTION_VENUE_RES:
        for match in pattern.finditer(description):
            if venue := _named_venue(match.group("venue")):
                return venue
    return ""


def _named_venue(value: str) -> str:
    """Reject generic location phrases matched by case-insensitive lead-in text."""

    venue = value.strip()
    if not venue:
        return ""
    first_word = venue.split(maxsplit=1)[0]
    if not venue[0].isupper() or first_word.lower() in {"a", "an", "our", "the"}:
        return ""
    return venue


def explicit_room(description: str) -> str:
    """Return a specifically named room, excluding generic room references."""

    for pattern in _ROOM_RES:
        if match := pattern.search(description):
            return match.group("room").strip()
    return ""


def clean_title(raw_title: str, branch: Branch) -> str:
    value = re.sub(r"^\d{2}/\d{2}/\d{2}:\s*", "", raw_title.strip())
    suffix = f" - {branch.name}"
    value = value.removesuffix(suffix)
    value = re.sub(r"\bBaby\s{2,}Toddler\b", "Baby & Toddler", value)
    value = value.replace("Storytime  Playgroup", "Storytime & Playgroup").strip()
    return value or "Library event"


_ONLINE_EVENT_PATTERN = (
    r"\b(?:virtual|online)\s+(?:event|program|class|session|workshop|storytime)\b|"
    r"\b(?:via|on)\s+Zoom\b|\bjoin us online\b"
)
_IN_PERSON_EVENT_PATTERN = r"\bin[ -]person\b|\b(?:at|inside)\s+the\s+library\b"


def event_modality(
    title: str, description: str
) -> Literal["in_person", "online", "hybrid"]:
    """Classify attendance as online or hybrid only with affirmative wording."""

    searchable = f"{title}\n{description}"
    online = has_positive_claim(_ONLINE_EVENT_PATTERN, searchable)
    if has_positive_claim(r"\bhybrid\b", searchable) or (
        online and has_positive_claim(_IN_PERSON_EVENT_PATTERN, searchable)
    ):
        return "hybrid"
    if online:
        return "online"
    return "in_person"


def clean_image_url(raw_url: str, base_url: str = "") -> str:
    """Return a publisher-hosted HTTPS image URL."""

    url = _safe_http_url(raw_url.replace("\\", "/"), base_url)
    return url if url and is_trusted_publisher_https_url(url) else ""


def is_trusted_publisher_https_url(url: str) -> bool:
    """Check the network boundary shared by RSS feeds and images."""

    try:
        parsed = urllib.parse.urlparse(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").casefold() in TRUSTED_PUBLISHER_HOSTS
        and parsed.username is None
        and parsed.password is None
        and port in (None, 443)
    )


def parse_feed(
    xml_content: bytes | str,
    branch: Branch,
    age_category: str,
) -> tuple[list[Event], int]:
    """Parse one official branch RSS feed."""

    items = _safe_feed_items(xml_content)
    events: list[Event] = []
    for item in items[:MAX_PARSED_RSS_ITEMS]:
        start_date_text = item.findtext("startdate", default="").strip()
        start_time_text = item.findtext("starttime", default="").strip()
        if not start_date_text or not start_time_text:
            continue
        try:
            event_date = date.strptime(start_date_text, "%m/%d/%y")
            normalized_time = start_time_text.replace(".", "").strip()
            start_time = time.strptime(normalized_time, "%I:%M %p")
        except ValueError:
            continue
        link = _safe_http_url(item.findtext("link", default="")) or _safe_http_url(
            item.findtext("guid", default="")
        )
        trailer = f"{start_date_text}, {start_time_text} - {branch.name}"
        body = parse_description(
            item.findtext("description", default=""),
            trailer,
            link or branch.calendar_url,
        )
        description = body.text
        title = clean_title(item.findtext("title", default=""), branch)
        if (
            len(title) > MAX_EVENT_TITLE_LENGTH
            or len(description) > MAX_EVENT_DESCRIPTION_LENGTH
            or len(body.links) > MAX_DESCRIPTION_LINKS
        ):
            continue
        events.append(
            Event(
                title=title,
                event_date=event_date,
                start_time=start_time,
                body=body,
                link=link,
                image_url=clean_image_url(
                    item.findtext("eventimage", default=""), branch.rss_url
                ),
                branch=branch,
                age_categories=(age_category,),
                end_at=explicit_end_at(event_date, start_time, description),
                venue=explicit_venue(title, description),
                room=explicit_room(description),
                modality=event_modality(title, description),
            )
        )
    return events, len(items)


def _safe_feed_items(xml_content: bytes | str) -> list[ET.Element]:
    """Read the items from one RSS channel after screening XML declarations."""

    security_scan_text = _xml_security_scan_text(xml_content)
    if any(marker in security_scan_text for marker in ("<!doctype", "<!entity")):
        raise ValueError("RSS payload contains a forbidden XML declaration")
    # Parse the original content to preserve ElementTree's encoding detection.
    root = ET.fromstring(xml_content)  # noqa: S314
    channels = root.findall("channel")
    if root.tag != "rss" or len(channels) != 1:
        raise ValueError("RSS payload does not contain one feed channel")
    return channels[0].findall("item")


def _xml_security_scan_text(xml_content: bytes | str) -> str:
    """Return an encoding-normalized view for declaration screening."""

    if isinstance(xml_content, str):
        return xml_content.casefold()

    prefix = xml_content[:4]
    if prefix in {b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00"}:
        encoding = "utf-32"
    elif prefix == b"\x00\x00\x00<":
        encoding = "utf-32-be"
    elif prefix == b"<\x00\x00\x00":
        encoding = "utf-32-le"
    elif prefix[:2] in {b"\xfe\xff", b"\xff\xfe"}:
        encoding = "utf-16"
    elif prefix.startswith(b"\x00<\x00"):
        encoding = "utf-16-be"
    elif prefix.startswith(b"<\x00"):
        encoding = "utf-16-le"
    else:
        # ASCII-compatible encodings preserve the declaration tokens byte-for-byte.
        encoding = "latin-1"

    try:
        return xml_content.decode(encoding).casefold()
    except UnicodeDecodeError:
        raise ValueError("RSS payload encoding is invalid") from None


def merge_events(events: Sequence[Event]) -> list[Event]:
    """Deduplicate events with one order-independent effective-row rule."""

    merged: dict[str, Event] = {}
    for event in sorted(events, key=event_merge_priority):
        key = event_identity(event)
        if existing := merged.get(key):
            age_categories = tuple(
                sorted(
                    {*existing.age_categories, *event.age_categories},
                    key=lambda category: (
                        AGE_CATEGORY_ORDER.get(category, 999),
                        category.casefold(),
                        category,
                    ),
                )
            )
            links = tuple(dict.fromkeys((*existing.links, *event.links)))
            body = max(
                (existing.body, event.body),
                key=lambda candidate: (len(candidate.text), candidate.node_count),
            )
            merged[key] = replace(
                existing,
                body=body,
                image_url=existing.image_url or event.image_url,
                age_categories=age_categories,
                end_at=existing.end_at or event.end_at,
                # None keeps the canonical form when the body already holds every link.
                related_links=None if links == body.links else links,
                venue=existing.venue or event.venue,
                room=existing.room or event.room,
            )
        else:
            merged[key] = event
    return list(merged.values())


def event_merge_priority(event: Event) -> tuple[bool, int, int, int, int, str]:
    """Return deterministic source precedence for one duplicate occurrence.

    An inactive publisher title wins so a cancellation cannot be hidden by an
    older overlapping feed. Otherwise prefer the row with richer safe source
    content, then use every normalized field as a stable total-order tiebreaker.
    """

    stable_fields = repr(
        replace(event, age_categories=tuple(sorted(event.age_categories)))
    )
    return (
        event_is_active(event),
        -len(event.description),
        -event.body.node_count,
        -int(bool(event.image_url)),
        -int(event.end_at is not None),
        stable_fields,
    )


def event_identity(event: Event) -> str:
    """Return a stable occurrence identity, including for recurring series URLs."""

    source = event.link or event.title
    return (
        f"{source}:{event.branch.code}:{event.event_date.isoformat()}:"
        f"{event.start_time.isoformat()}"
    )


INACTIVE_TITLE_RE = re.compile(
    r"\b(?:cancelled|canceled|postponed|rescheduled)\b",
    re.IGNORECASE,
)


def event_is_active(event: Event) -> bool:
    """Return whether an event title still presents an actionable occurrence."""

    return INACTIVE_TITLE_RE.search(event.title) is None


_AVAILABILITY_SUBJECT = r"(?:session|class|event|program|workshop|registration)"
_FULL_TITLE_RE = re.compile(
    rf"\bsold[\s-]*out\b|\b{_AVAILABILITY_SUBJECT}\s+(?:is\s+)?full"
    r"(?=\s*(?:$|[:;,.!*)\]])|\s+[-\u2013\u2014]\s)"
    r"|[*(\[]\s*full\s*[*)\]]|^full(?:\s*:|\s+[-\u2013\u2014]\s)"
    r"|(?::|\s[-\u2013\u2014])\s*full$",
    re.IGNORECASE,
)
# "Full of music" and "full for March" say nothing about this occurrence.
_FULL_TEXT_RE = re.compile(
    r"(?:^|[.!?\n])\s*(?:\*+\s*)?(?:"
    # Allow a lead-in such as "Please note:", but not a condition.
    r"(?:(?!\b(?:if|when|once|until|unless|after|before|whether|in\s+case)\b)[^.!?\n])*?"
    rf"\b(?:(?:this|the|our)\s+{_AVAILABILITY_SUBJECT}|registration)\s+(?:is|has)\s+"
    r"(?:(?:now|currently|already)\s+)?(?:full|sold[\s-]*out|at\s+capacity)"
    r"|sold[\s-]*out)\**[ \t]*(?=[.!;:\n]|$|but\b|[-\u2013\u2014]\s)",
    re.IGNORECASE,
)
_WAITLIST_INVITATION_RE = re.compile(
    r"[.!;:\s]+(?:if you would like to |to )?join (?:the |our )?wait[ -]?list"
    r"(?=[.!,:;\s]*$|[.!,:;]|\s+(?:please|by|here|at|using|via)\b)",
    re.IGNORECASE,
)
_WAITLIST_PATTERN = r"\bwait[\s-]*list(?:ed)?\b"


def stated_availability(event: Event) -> str | None:
    """Return "Waitlist" or "Full" when the title or description plainly says so."""

    match = _FULL_TEXT_RE.search(event.description)
    if re.search(_WAITLIST_PATTERN, event.title, re.IGNORECASE) or (
        match and _WAITLIST_INVITATION_RE.match(event.description, match.end())
    ):
        return "Waitlist"
    return "Full" if match or _FULL_TITLE_RE.search(event.title) else None


_NEGATED_CLAIM_PREFIX = (
    r"\b(?:no(?:\s+longer)?|not|without|never|cannot|"
    r"(?:isn|aren|wasn|weren|won|can)['\u2019]t)"
)
_NEGATED_CLAIM_END_RE = re.compile(
    r"^\s*(?:"
    r"(?:not|no\s+longer|(?:is|are|was|were)\s+(?:not|no\s+longer)|"
    r"(?:isn|aren|wasn|weren)['\u2019]t|"
    r"(?:will (?:not|no\s+longer)|won['\u2019]t|cannot|can['\u2019]t)\s+be|"
    r"(?:has|have)\s+not\s+been|(?:hasn|haven)['\u2019]t\s+been)\s+"
    r"(?:available|provided|required|offered|welcome|included|planned)|"
    r"(?:(?:is|are|was|were|will be|has been|have been)\s+)?unavailable)\b",
    re.IGNORECASE,
)


def has_positive_claim(pattern: str, text: str) -> bool:
    """Match a published highlight unless its own phrase is explicitly negated."""

    for match in re.finditer(pattern, text, re.IGNORECASE):
        before = text[max(0, match.start() - 60) : match.start()]
        after = text[match.end() : match.end() + 60]
        if (
            re.search(
                rf"{_NEGATED_CLAIM_PREFIX}\s+"
                r"(?:(?:an?|any|be|being|have|having|for|offer(?:ing)?|"
                r"provid(?:e|ing))\s+){0,3}$",
                before,
                re.IGNORECASE,
            )
            or re.search(
                rf"{_NEGATED_CLAIM_PREFIX}\b[^.;!?\n]{{0,45}}"
                r"\b(?:or|nor)\s+(?:an?\s+)?$",
                before,
                re.IGNORECASE,
            )
            or _NEGATED_CLAIM_END_RE.match(after)
        ):
            continue
        return True
    return False
