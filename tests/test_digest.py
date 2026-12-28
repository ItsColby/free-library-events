from __future__ import annotations

import unittest
import urllib.parse
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time
from itertools import permutations
from typing import Any

from custom_components.free_library_events import (
    calendar_data,
    digest,
    event_links,
    model,
    webcal,
)
from custom_components.free_library_events.const import (
    CONF_AGE_LEEWAY,
    CONF_BIRTH_DATE,
    CONF_CALENDAR_DURATION,
    CONF_FILTER_MODE,
)
from tests.support import make_event


def naive_datetime(*parts: int) -> datetime:
    """Build the timezone-free end time that feed parsing produces."""

    return datetime(*parts)  # noqa: DTZ001


def rss(items: list[dict[str, str]]) -> str:
    rows = [
        (
            "<item>"
            f"<title>{item['title']}</title>"
            f"<description><![CDATA[<p>{item['description']}</p> {item['date']}, {item['time']} - {item['branch']}]]></description>"
            f"<link>{item['link']}</link>"
            f"<guid>{item.get('guid', item['link'])}</guid>"
            f"<startdate>{item['date']}</startdate>"
            f"<starttime>{item['time']}</starttime>"
            f"<eventimage>{item.get('image_url', '')}</eventimage>"
            "</item>"
        )
        for item in items
    ]
    return "<?xml version='1.0'?><rss><channel>" + "".join(rows) + "</channel></rss>"


def build_digest(
    *,
    events: Sequence[model.Event],
    birth_date: date,
    reference_date: date,
    **options: Any,
) -> dict[str, Any]:
    week_start, week_end = model.digest_week_bounds(reference_date)
    selection = digest.select_digest_events(
        events,
        birth_date=birth_date,
        filter_mode="Recommended",
        leeway_months=0,
        week_start=week_start,
        week_end=week_end,
    )
    options.setdefault("source_counts", {})
    return digest.build_digest(
        settings=digest.EmailSettings(
            child_name="Avery",
            birth_date=birth_date,
            filter_mode="Recommended",
            leeway_months=0,
            duration_minutes=60,
            longest_walk=30,
        ),
        facts=digest.EmailFacts(),
        events=events,
        selection=selection,
        reference_date=reference_date,
        **options,
    )


class DigestTests(unittest.TestCase):
    def test_calendar_and_digest_use_the_same_snapshot_occurrences(self) -> None:
        sunday = date(2026, 7, 26)
        monday = date(2026, 7, 27)
        event = make_event(
            title="Family Night",
            event_date=sunday,
            start_time=time(23),
            description="All ages. Runs from 11 p.m. to 12:30 a.m.",
            link="https://example.org/events/family-night",
            age_categories=("Baby",),
            end_at=model.explicit_end_at(
                sunday, time(23), "Runs from 11 p.m. to 12:30 a.m."
            ),
        )
        duplicate = replace(event, age_categories=("Toddler",))
        moved = replace(event, start_time=time(22), end_at=None)
        next_week = replace(event, event_date=monday, end_at=None)
        config = {
            CONF_BIRTH_DATE: "2025-01-15",
            CONF_FILTER_MODE: "Recommended",
            CONF_CALENDAR_DURATION: 60,
            CONF_AGE_LEEWAY: 0,
        }
        snapshot = model.merge_events([event, duplicate, moved, next_week])
        items = calendar_data.build_calendar_items(snapshot, config)
        included = digest.select_digest_events(
            snapshot,
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            leeway_months=0,
            week_start=date(2026, 7, 20),
            week_end=sunday,
        ).included
        self.assertEqual(
            [item.uid for item in items],
            [model.event_identity(row) for row in (moved, event, next_week)],
        )
        self.assertEqual(
            [model.event_identity(row) for row in included],
            [item.uid for item in items[:2]],
        )
        self.assertEqual(
            items[1].end.astimezone(UTC), datetime(2026, 7, 27, 4, 30, tzinfo=UTC)
        )
        link = urllib.parse.urlparse(event_links.google_calendar_url(event, 60))
        self.assertEqual(
            urllib.parse.parse_qs(link.query)["dates"],
            ["20260727T030000Z/20260727T043000Z"],
        )

    def test_calendar_and_email_label_only_events_stated_to_be_full(self) -> None:
        for title, description, label in (
            (
                "Computer Skills",
                "Training. This session is full. Call us.",
                "🚫 Full | ",
            ),
            (
                "Genealogy Club",
                "Note: registration is FULL. To join the WAITLIST, fill out this form.",
                "⏳ Waitlist | ",
            ),
            ("Quilting", "Practice sewing. SOLD OUT! Email us.", "🚫 Full | "),
            ("*SOLD OUT* Quilting", "Email us.", "🚫 Full | "),
            ("Quilting - Full", "Practice sewing.", "🚫 Full | "),
            ("Quilting (Waitlist)", "Practice sewing.", "⏳ Waitlist | "),
            ("An Event Full of Fun", "Songs.", ""),
            ("Full-Day Camp", "Songs.", ""),
            ("Concert", "This program is full of music and fun.", ""),
            ("Storytime", "If registration is full, join the waitlist.", ""),
            ("Storytime", "Join our waitlist for future classes.", ""),
            ("Storytime", "This session is full?", ""),
            (
                "Storytime",
                "This session is full. The waitlist is closed.",
                "🚫 Full | ",
            ),
            (
                "Storytime",
                "This session is full. Join our waitlist for future classes.",
                "🚫 Full | ",
            ),
            ("Storytime", "The class is not full. Drop in.", ""),
            ("Storytime", "The 10 a.m. session is full. Come at 11.", ""),
        ):
            with self.subTest(title=title, description=description):
                event = make_event(
                    title=title,
                    event_date=date(2026, 7, 26),
                    start_time=time(10),
                    description=description,
                    link="",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                )
                item = calendar_data.build_calendar_items(
                    [event],
                    {
                        CONF_BIRTH_DATE: "2025-01-15",
                        CONF_FILTER_MODE: "Recommended",
                        CONF_CALENDAR_DURATION: 60,
                        CONF_AGE_LEEWAY: 0,
                    },
                )[0]
                self.assertEqual(item.summary, label + title)

    def test_calendar_and_digest_link_keep_elapsed_duration_at_dst(self) -> None:
        config = {
            CONF_BIRTH_DATE: "2025-01-15",
            CONF_FILTER_MODE: "Recommended",
            CONF_CALENDAR_DURATION: 60,
            CONF_AGE_LEEWAY: 0,
        }
        for day, hour, utc_start, utc_end in (
            (date(2026, 3, 8), 1, "20260308T063000Z", "20260308T073000Z"),
            (date(2026, 3, 8), 2, "20260308T073000Z", "20260308T083000Z"),
            (date(2026, 11, 1), 1, "20261101T053000Z", "20261101T063000Z"),
        ):
            with self.subTest(day=day, hour=hour):
                event = make_event(
                    title="Family Night",
                    event_date=day,
                    start_time=time(hour, 30),
                    description="All ages.",
                    link="",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                )
                explicit = model.explicit_end_at(
                    day, event.start_time, "A 60-minute program."
                )
                self.assertIsNotNone(explicit)
                for row in (event, replace(event, end_at=explicit)):
                    item = calendar_data.build_calendar_items([row], config)[0]
                    url = urllib.parse.urlparse(
                        event_links.google_calendar_url(row, 60)
                    )
                    self.assertEqual(
                        tuple(
                            model.format_calendar_timestamp(
                                value.astimezone(model.LIBRARY_TIME_ZONE)
                            )
                            for value in (item.start, item.end)
                        ),
                        (utc_start, utc_end),
                    )
                    self.assertEqual(
                        urllib.parse.parse_qs(url.query)["dates"],
                        [f"{utc_start}/{utc_end}"],
                    )
                    feed = webcal.render_icalendar(
                        [item], fetched_at=item.start, refresh_seconds=3600
                    )
                    self.assertIn(f"DTSTART:{utc_start}\r\n", feed)
                    self.assertIn(f"DTEND:{utc_end}\r\n", feed)

    def test_custom_feed_combines_branch_with_singular_age_parameter(self) -> None:
        url = model.BRANCHES["CEN"].rss_url_for_age("Baby")

        self.assertIn("location=CEN", url)
        self.assertIn("age=Baby", url)
        self.assertNotIn("ages=", url)

        expanded_url = model.BRANCHES["CEN"].rss_url_for_age(
            "Young Adult", "Family Programs"
        )
        self.assertIn("location=CEN", expanded_url)
        self.assertIn("age=Young+Adult", expanded_url)
        self.assertIn("type=Family+Programs", expanded_url)
        self.assertNotIn("types=", expanded_url)

    def test_age_source_plan_advances_across_the_full_life_cycle(self) -> None:
        cases = (
            (date(2026, 7, 18), ("Baby",)),
            (date(2022, 7, 18), ("Preschool",)),
            (date(2016, 7, 18), ("School Age",)),
            (date(2011, 7, 18), ("Young Adult",)),
            (date(1996, 7, 18), ("Adult",)),
            (date(1956, 7, 18), ("Adult", "Senior")),
        )

        for birth_date, expected in cases:
            with self.subTest(birth_date=birth_date):
                self.assertEqual(
                    model.age_categories_for_window(
                        birth_date,
                        date(2026, 7, 18),
                        date(2026, 7, 18),
                    ),
                    expected,
                )

    def test_source_plan_uses_complete_life_stage_provenance(self) -> None:
        minors = ("Baby", "Toddler", "Preschool", "School Age", "Young Adult")
        birth_date = date(2026, 10, 23)
        cases = (
            (birth_date, date(2026, 10, 19), date(2026, 10, 22), ()),
            (birth_date, date(2026, 10, 19), birth_date, minors),
            (date(2025, 11, 7), date(2026, 7, 18), date(2026, 10, 16), minors),
            (date(1996, 7, 18), date(2026, 7, 18), date(2026, 10, 16), ("Adult",)),
            (
                date(2008, 8, 15),
                date(2026, 6, 1),
                date(2026, 9, 1),
                (*minors, "Adult"),
            ),
        )
        for birth, start, end, expected in cases:
            with self.subTest(birth=birth, start=start, end=end):
                self.assertEqual(
                    model.source_age_categories_for_window(birth, start, end), expected
                )

    def test_age_windows_intersect_the_persons_lifetime(self) -> None:
        birth_date = date(2026, 10, 23)
        cases = (
            (date(2026, 10, 19), date(2026, 10, 22), ()),
            (date(2026, 10, 19), birth_date, ("Baby",)),
            (date(2026, 10, 19), date(2026, 10, 25), ("Baby",)),
            (birth_date, birth_date, ("Baby",)),
            (date(2026, 10, 24), date(2026, 10, 25), ("Baby",)),
            (date(2026, 10, 19), date(2027, 7, 22), ("Baby",)),
            (date(2026, 10, 19), date(2027, 7, 23), ("Baby", "Toddler")),
        )
        for start_date, end_date, expected in cases:
            with self.subTest(start_date=start_date, end_date=end_date):
                self.assertEqual(
                    model.age_categories_for_window(birth_date, start_date, end_date),
                    expected,
                )

    def test_age_windows_reject_reversed_dates_even_before_birth(self) -> None:
        for helper in (
            model.age_categories_for_window,
            model.source_age_categories_for_window,
        ):
            for end_date in (date(2026, 10, 22), date(2026, 10, 25)):
                with (
                    self.subTest(helper=helper.__name__, end_date=end_date),
                    self.assertRaisesRegex(ValueError, "end cannot precede"),
                ):
                    helper(date(2026, 10, 23), date(2026, 10, 26), end_date)

    def test_merge_events_retains_richer_safe_source_fields(self) -> None:
        base = make_event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            raw_html='<p>Stories for babies. <a href="/handout">Handout</a></p>',
            link="https://example.test/events/shared",
            age_categories=("Baby",),
        )
        richer = make_event(
            base,
            raw_html=(
                "<p><strong>Stories</strong>, songs, rhymes, and movement for babies. "
                '<a href="/resource">Resource</a></p>'
            ),
            image_url="https://libwww.freelibrary.org/assets/images/event.jpg",
            age_categories=("Toddler",),
            end_at=naive_datetime(2026, 7, 20, 11, 30),
            venue="Sister Cities Park",
            room="Storyhour Room",
        )

        (merged,) = model.merge_events((base, richer))

        self.assertEqual(merged.description, richer.description)
        self.assertEqual(merged.image_url, richer.image_url)
        self.assertEqual(merged.end_at, richer.end_at)
        self.assertEqual(merged.links, (*richer.links, *base.links))
        self.assertEqual(merged.body, richer.body)
        self.assertEqual(merged.venue, richer.venue)
        self.assertEqual(merged.room, richer.room)

    def test_merge_prefers_richer_tree_when_text_lengths_tie(self) -> None:
        plain = make_event(description="Stories for babies.")
        nested = make_event(
            plain, raw_html="<p><em><strong>Stories</strong></em> for babies.</p>"
        )

        for first, second in ((plain, nested), (nested, plain)):
            (merged,) = model.merge_events((first, second))
            self.assertEqual(merged.body, nested.body)

    def test_merge_events_is_stable_for_reordered_duplicate_sources(self) -> None:
        base = make_event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="A detailed published description for this event.",
            link="https://example.test/events/42",
            age_categories=("Baby",),
        )
        cancelled = make_event(
            base,
            title="Baby Storytime - Cancelled",
            description="Cancelled.",
            age_categories=("Toddler",),
        )
        illustrated = make_event(
            base,
            description="Flyer available.",
            image_url="https://libwww.freelibrary.org/images/storytime.png",
            age_categories=("Preschool",),
        )

        merged_results = {
            tuple(model.merge_events(order))
            for order in permutations((base, cancelled, illustrated))
        }

        self.assertEqual(len(merged_results), 1)
        (merged,) = merged_results.pop()
        self.assertEqual(merged.title, cancelled.title)
        self.assertFalse(model.event_is_active(merged))
        self.assertEqual(merged.description, base.description)
        self.assertEqual(merged.image_url, illustrated.image_url)
        self.assertEqual(
            merged.age_categories,
            ("Baby", "Toddler", "Preschool"),
        )
        selection = digest.select_digest_events(
            model.merge_events((base, cancelled, illustrated)),
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            leeway_months=0,
            week_start=date(2026, 7, 20),
            week_end=date(2026, 7, 26),
        )
        self.assertEqual(selection.included, [merged])

        other = replace(base, link="https://example.test/events/17")
        selected = digest.select_digest_events(
            model.merge_events((other, base, illustrated)),
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            leeway_months=0,
            week_start=date(2026, 7, 20),
            week_end=date(2026, 7, 26),
        ).included
        self.assertEqual([event.link for event in selected], [base.link, other.link])

    def test_current_week_start_returns_the_week_monday(self) -> None:
        for day in range(20, 27):
            self.assertEqual(
                model.current_week_start(date(2026, 7, day)), date(2026, 7, 20)
            )

    def test_feed_title_repairs_library_ampersand_loss(self) -> None:
        self.assertEqual(
            model.clean_title(
                "07/20/26: Baby  Toddler Storytime! - Parkway Central Library",
                model.BRANCHES["CEN"],
            ),
            "Baby & Toddler Storytime!",
        )

        self.assertEqual(
            model._repair_bare_numeric_entities("We#39;ll keep #0; literal."),
            "We'll keep #0; literal.",
        )

    def test_parser_rejects_xml_declarations_that_enable_external_entities(
        self,
    ) -> None:
        payload = (
            "<?xml version='1.0'?>"
            "<!DOCTYPE rss [<!ENTITY secret SYSTEM 'file:///private'>]>"
            "<rss><channel><item><title>&secret;</title></item></channel></rss>"
        )

        with self.assertRaisesRegex(ValueError, "forbidden XML declaration"):
            model.parse_feed(payload, model.BRANCHES["SWK"], "Baby")

    def test_parser_rejects_multibyte_xml_entity_declarations(self) -> None:
        encodings = (
            ("utf-16", "UTF-16"),
            ("utf-32", "UTF-32"),
            ("utf-16-le", "UTF-16LE"),
            ("utf-16-be", "UTF-16BE"),
        )
        for encoding, declaration in encodings:
            with self.subTest(encoding=encoding):
                payload = (
                    f"<?xml version='1.0' encoding='{declaration}'?>"
                    "<!DOCTYPE rss [<!ENTITY expanded 'EXPANDED'>]>"
                    "<rss><channel><item><title>&expanded;</title></item></channel></rss>"
                ).encode(encoding)

                with self.assertRaisesRegex(ValueError, "forbidden XML declaration"):
                    model.parse_feed(payload, model.BRANCHES["SWK"], "Baby")

    def test_parser_accepts_benign_utf16_feed(self) -> None:
        payload = rss(
            [
                {
                    "title": "07/22/26: Baby Music - Charles Santore Library",
                    "description": "A music program for babies and caregivers.",
                    "date": "07/22/26",
                    "time": "10:30 A.M.",
                    "branch": "Charles Santore Library",
                    "link": "https://example.test/utf16",
                }
            ]
        ).encode("utf-16")

        events, source_count = model.parse_feed(payload, model.BRANCHES["SWK"], "Baby")

        self.assertEqual(source_count, 1)
        self.assertEqual(
            [event.link for event in events], ["https://example.test/utf16"]
        )

    def test_parser_bounds_remote_item_fields_and_item_count(self) -> None:
        valid = {
            "title": "07/22/26: Baby Music - Charles Santore Library",
            "description": "A music program for babies and caregivers.",
            "date": "07/22/26",
            "time": "10:30 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://example.test/good",
        }
        oversized = valid | {
            "title": "X" * (model.MAX_EVENT_TITLE_LENGTH + 1),
            "link": "https://example.test/oversized",
        }
        malformed = valid | {"date": "not-a-date", "link": "https://example.test/bad"}
        rows = [malformed, valid, oversized]

        events, source_count = model.parse_feed(
            rss(rows), model.BRANCHES["SWK"], "Baby"
        )

        self.assertEqual(source_count, len(rows))
        self.assertEqual(
            [event.link for event in events], ["https://example.test/good"]
        )
        self.assertEqual(events[0].age_categories, ("Baby",))

        for count in (100, 101):
            with self.subTest(item_count=count):
                rows = [
                    valid | {"link": f"https://example.test/item-{index}"}
                    for index in range(count)
                ]
                events, source_count = model.parse_feed(
                    rss(rows), model.BRANCHES["SWK"], "Baby"
                )
                self.assertEqual(count, source_count)
                self.assertEqual(
                    [row["link"] for row in rows[:100]],
                    [event.link for event in events],
                )

    def test_parser_rejects_invalid_urls_without_losing_item(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": (
                'Read the <a href="https://user:pass@example.test/guide">guide</a>.'
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
        }
        fallback = "https://example.test/fallback-event"
        script = "javascript:alert(1)"
        data_image = "data:image/svg+xml,unsafe"
        malformed = "http://[::1"
        oversized = "https://example.test/" + ("x" * model.MAX_URL_LENGTH)
        for link, guid, image_url, expected_link in (
            (script, script, data_image, ""),
            (script, fallback, data_image, fallback),
            (malformed, malformed, malformed, ""),
            (oversized, oversized, malformed, ""),
        ):
            with self.subTest(link=link[:40], guid=guid[:40]):
                events, source_count = model.parse_feed(
                    rss([item | {"link": link, "guid": guid, "image_url": image_url}]),
                    model.BRANCHES["SWK"],
                    "Toddler",
                )
                self.assertEqual(source_count, 1)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0].link, expected_link)
                self.assertEqual(events[0].image_url, "")
                self.assertEqual(events[0].links, ())

    def test_parser_does_not_auto_load_images_from_untrusted_hosts(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": "An inclusive storytime for children and caregivers.",
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://libwww.freelibrary.org/calendar/event/171403",
        }
        path = "/assets/images/calendar/events/171403.jpg"
        host = "libwww.freelibrary.org"
        unsafe_ports = ("8443", "invalid", "65536")
        default_port_url = f"https://{host}:443{path}"
        events_dir = f"https://{host}/assets/images/calendar/events/"
        for image_url, expected in (
            ("https://tracking.example.test/open.gif", ""),
            (f"http://{host}{path}", ""),
            *((f"https://{host}:{port}{path}", "") for port in unsafe_ports),
            (default_port_url, default_port_url),
            (events_dir + "2026\\11\\.jpg", events_dir + "2026/11/.jpg"),
        ):
            with self.subTest(image_url=image_url):
                events, _source_count = model.parse_feed(
                    rss([item | {"image_url": image_url}]),
                    model.BRANCHES["SWK"],
                    "Toddler",
                )
                self.assertEqual(events[0].image_url, expected)

    def test_parser_resolves_relative_urls_and_ignores_empty_anchors(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": (
                'Read the <a href="/programs/literacy">literacy guide</a>. '
                '<a>Register</a> <a href="">Empty</a> <a href="#">Top</a> '
                '<a href="#x">Anchor</a> <a href="?">Query</a>'
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "",
            "image_url": "/assets/images/event.jpg",
        }

        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        self.assertEqual(
            events[0].image_url,
            "https://libwww.freelibrary.org/assets/images/event.jpg",
        )
        self.assertEqual(len(events[0].links), 1)
        self.assertEqual(
            events[0].links[0].url,
            "https://libwww.freelibrary.org/programs/literacy",
        )

    def test_parser_preserves_safe_description_links_and_explicit_room(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime with AAC - Charles Santore Library",
            "description": (
                "<strong>Learn about</strong> "
                '<a href="https://www.asha.org/public/speech/disorders/aac/">'
                "Augmentative and Alternative Communication (AAC)</a>. "
                'Ignore <a href="javascript:alert(1)">this unsafe link</a>. '
                "We will be meeting in the Storyhour Room."
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://libwww.freelibrary.org/calendar/event/171403",
        }

        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )
        event = events[0]

        self.assertEqual(event.room, "Storyhour Room")
        self.assertEqual(
            event.links,
            (
                model.DescriptionLink(
                    "Augmentative and Alternative Communication (AAC)",
                    "https://www.asha.org/public/speech/disorders/aac/",
                ),
            ),
        )
        self.assertEqual(
            model.explicit_room("The Storyhour Room is on the first floor."),
            "Storyhour Room",
        )
        self.assertEqual(
            model.explicit_room("Meet on the ground floor in Room 22."),
            "Room 22",
        )
        for text, expected in (
            ("Meet in the Art Department.", "Art Department"),
            ("Presented by staff of the Clay Studio.", ""),
            ("Sponsored by the Philadelphia Department of Public Health.", ""),
            ("Register in the Children's Department.", ""),
            ("Sign up at the Children's Department.", ""),
            ("Drop in on the first floor between 10 and noon.", "first floor"),
        ):
            with self.subTest(text=text):
                self.assertEqual(model.explicit_room(text), expected)
        self.assertEqual(model.explicit_room("Meet in the meeting room."), "")
        self.assertEqual(
            model.explicit_room("8/3: Meeting Room\n8/10: Family craft night"),
            "",
        )

    def test_explicit_offsite_venue_replaces_branch_map_destination(self) -> None:
        cases = (
            (
                "Storytime at Sister Cities Park!",
                "This outdoor storytime will take place at Sister Cities Park.",
                "Sister Cities Park",
            ),
            (
                "Read, Baby, Read Storytime",
                "Join us in Rittenhouse Square by the Goat Statue for this program!",
                "Rittenhouse Square",
            ),
            (
                "Storytime in Birch Grove Park",
                "Outdoor stories and songs.",
                "Birch Grove Park",
            ),
            (
                "Storytime in Spanish at Birch Grove Park",
                "Outdoor stories and songs.",
                "Birch Grove Park",
            ),
            (
                "Outdoor Storytime",
                "Let's meet at Hawthorn Square for stories and songs.",
                "Hawthorn Square",
            ),
            (
                "Outdoor Storytime",
                "Let\u2019s meet at Meadow Garden for stories and songs.",
                "Meadow Garden",
            ),
            (
                "Outdoor Storytime",
                "Let's meet at the park. Let's meet at Hawthorn Square this week.",
                "Hawthorn Square",
            ),
        )
        for title, description, expected in cases:
            with self.subTest(title=title, description=description):
                self.assertEqual(model.explicit_venue(title, description), expected)
        for title, description in (
            ("Storytime in the park", "Join us in the park for stories."),
            ("Storytime at The Park", "Join us in The Park."),
            ("Storytime in The Park", "Let's meet at the park."),
            ("Storytime in Our Garden", "Let\u2019s meet at our garden."),
            ("Storytime in Spanish at The Park", "Stories and songs."),
            ("Storytime in English in the park", "Stories and songs."),
            ("Storytime in a playground", "Let's meet at A Playground."),
            ("Storytime in the library", "Stories in the Children's Room."),
        ):
            with self.subTest(title=title, description=description):
                self.assertEqual(model.explicit_venue(title, description), "")

        title, description, expected = cases[0]
        event = make_event(
            title=title,
            event_date=date(2026, 7, 22),
            start_time=time(10, 30),
            description=description,
            link="https://example.test/event",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
            venue=expected,
        )
        self.assertEqual(
            event_links.event_calendar_location(event),
            f"{expected}, Philadelphia, PA",
        )
        calendar_query = urllib.parse.parse_qs(
            urllib.parse.urlsplit(event_links.google_calendar_url(event, 60)).query
        )
        self.assertEqual(calendar_query["location"], [f"{expected}, Philadelphia, PA"])
        directions = event_links.event_directions_url(event)
        self.assertIn(urllib.parse.quote_plus(expected), directions)
        self.assertNotIn(urllib.parse.quote_plus(event.branch.name), directions)

    def test_conditional_weather_location_suppresses_a_fixed_destination(self) -> None:
        description = (
            "Cooler weather? We'll have storytime in the auditorium on the ground "
            "floor! Warmer weather? We'll be in Bluebird Park across the street."
        )
        event = make_event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description=description,
            link="https://example.test/conditional-location",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
            room=model.explicit_room(description),
        )
        location = "Location depends on weather; check the official listing"
        note = f"{location} before traveling."
        self.assertEqual(event_links.event_location_note(event), note)
        self.assertEqual(event_links.event_calendar_location(event), location)
        self.assertEqual(event_links.event_directions_url(event), "")
        for compact in (False, True):
            with self.subTest(compact=compact):
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        event_links.google_calendar_url(event, 60, compact=compact)
                    ).query
                )
                self.assertEqual(query["location"], [location])
                self.assertIn(note, query["details"][0])
                self.assertIn("Hosted by Parkway Central Library", query["details"][0])

        explicit_park = replace(event, venue="Bluebird Park")
        self.assertEqual(event_links.event_calendar_location(explicit_park), location)
        self.assertEqual(
            model.event_identity(explicit_park), model.event_identity(event)
        )
        hybrid = replace(explicit_park, modality="hybrid")
        self.assertEqual(
            event_links.event_calendar_location(hybrid), f"{location} (hybrid)"
        )
        self.assertEqual(event_links.event_directions_url(hybrid), "")
        online = replace(explicit_park, modality="online")
        self.assertEqual(event_links.event_location_note(online), "")
        self.assertEqual(event_links.event_calendar_location(online), "Online")

    def test_weather_location_note_distinguishes_moves_from_cancellation(self) -> None:
        base = make_event(
            age_categories=(),
            title="Community Program",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="",
            link="https://example.test/weather-location",
            image_url="",
            branch=model.BRANCHES["CEN"],
            venue="Bluebird Park",
        )
        for description in (
            "In inclement weather, the program will move indoors.",
            "In bad weather, our storytime will be held in the auditorium.",
            "If it rains, the event will move indoors.",
            "In case of rain, we will meet in the auditorium.",
            "The event may move indoors because of the weather.",
            "The event could move indoors because of the weather.",
            "We meet regardless of weather, but in bad weather we'll move indoors.",
            "We meet regardless of weather; however, in bad weather we'll move indoors.",
            (
                "The event will not be canceled for weather. "
                "In inclement weather, we will move indoors."
            ),
        ):
            with self.subTest(description=description):
                event = make_event(base, description=description)
                self.assertTrue(event_links.event_location_note(event))
                self.assertEqual(event_links.event_directions_url(event), "")
                self.assertEqual(
                    event_links.event_calendar_location(event),
                    "Location depends on weather; check the official listing",
                )

        for description in (
            "Join us in Bluebird Park, weather permitting.",
            "In unfavorable weather, the program will be canceled.",
            "The event will not be canceled because of the weather.",
            "We will not move indoors because of the weather.",
            "In inclement weather, the program will not be held indoors.",
            "We will meet indoors regardless of the weather.",
            "Rain or shine, we will meet in Bluebird Park.",
            "If it rains, the event will be canceled.",
            "In case of rain, the event will be canceled.",
            "If it rains, the event will not move indoors.",
            "In case of rain, we will not meet in the auditorium.",
            "If it rains, frogs will move indoors.",
            "The event moved to Bluebird Park because of the weather.",
            "The event will move to Bluebird Park because of the weather.",
            "Learn how frogs move indoors during cooler weather.",
            "Learn about cooler weather and warmer weather.",
            "Storytime takes place in the auditorium.",
        ):
            with self.subTest(description=description):
                event = make_event(base, description=description)
                self.assertEqual(event_links.event_location_note(event), "")
                self.assertEqual(
                    event_links.event_calendar_location(event),
                    "Bluebird Park, Philadelphia, PA",
                )
                self.assertTrue(event_links.event_directions_url(event))

    def test_age_on_event_date(self) -> None:
        self.assertEqual(model.age_on(date(2025, 1, 15), date(2026, 7, 24)), (1, 6, 9))

    def test_child_name_is_single_line_and_bounded_for_email_headers(self) -> None:
        self.assertEqual(
            model.normalize_child_name("  Avery\r\n Quinn  "), "Avery Quinn"
        )
        with self.assertRaisesRegex(TypeError, "invalid_child_name"):
            model.normalize_child_name(None)
        with self.assertRaisesRegex(ValueError, "invalid_child_name"):
            model.normalize_child_name("A" * (model.MAX_CHILD_NAME_LENGTH + 1))

    def test_explicit_end_evidence_must_be_confident(self) -> None:
        for start, description, expected in (
            (
                time(10, 30),
                "Storytime runs from 10:30 a.m. to 11:30 a.m.",
                naive_datetime(2026, 7, 20, 11, 30),
            ),
            (time(10, 30), "Playtime runs from 12:00 p.m. to 1:00 p.m.", None),
            (
                time(11, 30),
                "The program runs from 11:30 to 1:00 p.m.",
                naive_datetime(2026, 7, 20, 13, 0),
            ),
            (
                time(10, 30),
                "Each 90-minute class is free.",
                naive_datetime(2026, 7, 20, 12, 0),
            ),
            (
                time(10, 30),
                "The event includes a 10-minute welcome and open-ended playtime.",
                None,
            ),
        ):
            with self.subTest(description=description):
                self.assertEqual(
                    model.explicit_end_at(date(2026, 7, 20), start, description),
                    expected,
                )

    def test_source_coverage_and_errors_are_disclosed_in_both_bodies(self) -> None:
        payload = build_digest(
            birth_date=date(2025, 1, 15),
            reference_date=date(2026, 7, 17),
            events=[],
            source_errors=["Parkway Central Library"],
            source_warnings=[
                "Philadelphia City Institute — Toddler reached its 10-item limit"
            ],
            supplemental_age_failures=[
                "Parkway Central Library — Young Adult could not be loaded"
            ],
            supplemental_age_limitations=[
                "Charles Santore Library — School Age reached its 10-item limit"
            ],
        )

        for body in (payload["message"], payload["html"]):
            self.assertIn("couldn’t be read", body)
            self.assertNotIn("10-item limit", body)
            self.assertNotIn("Young Adult", body)
        self.assertEqual(
            payload["metadata"]["source_errors"], ["Parkway Central Library"]
        )
        self.assertEqual(
            payload["metadata"]["source_warnings"],
            ["Philadelphia City Institute — Toddler reached its 10-item limit"],
        )
        self.assertEqual(
            payload["metadata"]["supplemental_age_failures"],
            ["Parkway Central Library — Young Adult could not be loaded"],
        )
        self.assertEqual(
            payload["metadata"]["supplemental_age_limitations"],
            ["Charles Santore Library — School Age reached its 10-item limit"],
        )

    def test_occurrence_identity_keeps_repeated_series_dates_distinct(self) -> None:
        first = make_event(
            title="Recurring storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="Stories for babies.",
            link="https://libwww.freelibrary.org/calendar/event/series",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )
        second = replace(first, event_date=date(2026, 7, 22))

        payload = build_digest(
            birth_date=date(2025, 10, 7),
            reference_date=date(2026, 7, 19),
            events=[first, second],
        )
        self.assertEqual(
            payload["metadata"]["included_event_ids"], ["series", "series"]
        )
        self.assertEqual(
            payload["metadata"]["included_occurrence_ids"],
            [model.event_identity(first), model.event_identity(second)],
        )

    def test_blank_title_restores_the_generic_fallback(self) -> None:
        payload = rss(
            [
                {
                    "title": "   ",
                    "description": "Stories for babies.",
                    "date": "07/20/26",
                    "time": "10:00 A.M.",
                    "branch": "Parkway Central Library",
                    "link": "https://libwww.freelibrary.org/calendar/event/blank",
                }
            ]
        )

        events, _count = model.parse_feed(payload, model.BRANCHES["CEN"], "Baby")

        self.assertEqual(events[0].title, "Library event")

    def test_online_and_hybrid_events_do_not_get_misleading_map_links(self) -> None:
        online = make_event(
            title="Virtual family workshop",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="Join us online via Zoom for this virtual program.",
            link="https://libwww.freelibrary.org/calendar/event/online",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
            modality="online",
        )
        hybrid = make_event(
            online,
            description="Attend in person or online via Zoom.",
            modality="hybrid",
            room="Storyhour Room",
        )

        self.assertEqual(event_links.event_directions_url(online), "")
        self.assertEqual(event_links.event_calendar_location(online), "Online")
        self.assertTrue(event_links.event_directions_url(hybrid))

    def test_negated_modality_does_not_replace_the_physical_location(self) -> None:
        location_cases = (
            (
                "This is not a virtual program. Meet in the Storyhour Room.",
                "in_person",
            ),
            ("This is not an online program. Meet at the library.", "in_person"),
            ("Not a hybrid event. Join us online via Zoom.", "online"),
            ("This is a hybrid event.", "hybrid"),
        )
        cases = (
            *location_cases,
            ("An online program is not available. Meet at the library.", "in_person"),
            ("This event is no longer on Zoom. Meet at the library.", "in_person"),
            (
                "The online program is no longer available. Meet in the Storyhour Room.",
                "in_person",
            ),
            (
                "An online program is no longer offered. Meet at the library.",
                "in_person",
            ),
            ("Not in person: join us online via Zoom.", "online"),
            ("Learn about safe online play in an in-library game.", "in_person"),
            (
                "No virtual program is offered. Attend an online workshop via Zoom.",
                "online",
            ),
            (
                "No registration is required. Attend in person or join us online.",
                "hybrid",
            ),
            (
                "Registration is no longer required. Attend in person or join us online.",
                "hybrid",
            ),
        )
        events, _count = model.parse_feed(
            rss(
                [
                    {
                        "title": "Baby Storytime",
                        "description": description,
                        "date": "07/20/26",
                        "time": "10:00 A.M.",
                        "branch": "Parkway Central Library",
                        "link": "https://example.test/modality",
                    }
                    for description, _expected in cases
                ]
            ),
            model.BRANCHES["CEN"],
            "Baby",
        )
        for (description, expected), event in zip(cases, events, strict=True):
            with self.subTest(description=description):
                self.assertEqual(event.modality, expected)
                self.assertEqual(
                    bool(event_links.event_directions_url(event)), expected != "online"
                )
                if "Storyhour Room" in description:
                    self.assertEqual(event.room, "Storyhour Room")
                if (description, expected) not in location_cases:
                    continue
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        event_links.google_calendar_url(event, 60)
                    ).query
                )
                self.assertEqual(
                    query["location"], [event_links.event_calendar_location(event)]
                )

    def test_calendar_url_keeps_required_context_when_optional_details_are_long(
        self,
    ) -> None:
        base = make_event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="Stories and songs for babies.",
            link="https://libwww.freelibrary.org/calendar/event/123456",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )
        cases = (
            make_event(
                base,
                description=base.description
                + " Multilingual storytime: 欢迎参加故事时间。" * 70,
            ),
            replace(
                base,
                related_links=tuple(
                    model.DescriptionLink(
                        f"Resource {index}",
                        f"https://example.test/resource/{index}?" + "x" * 250,
                    )
                    for index in range(15)
                ),
            ),
        )
        for event in cases:
            for explicit_end in (None, naive_datetime(2026, 7, 20, 11, 30)):
                for compact in (False, True):
                    with self.subTest(
                        links=bool(event.links),
                        end=explicit_end,
                        compact=compact,
                    ):
                        shown = make_event(
                            event,
                            end_at=explicit_end,
                            description=event.description
                            + " In inclement weather, we will move indoors.",
                        )
                        url = event_links.google_calendar_url(
                            shown, 60, compact=compact
                        )
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                        details = query["details"][0]
                        self.assertLessEqual(
                            len(url), event_links.MAX_CALENDAR_URL_LENGTH
                        )
                        self.assertIn(f"Official event details: {event.link}", details)
                        self.assertIn(event_links.event_location_note(shown), details)
                        self.assertIn("Hosted by Parkway Central Library", details)
                        self.assertEqual(
                            "60 minutes as a fallback" in details, explicit_end is None
                        )
                        self.assertEqual(
                            query["dates"],
                            [
                                "20260720T140000Z/"
                                + (
                                    "20260720T153000Z"
                                    if explicit_end
                                    else "20260720T150000Z"
                                )
                            ],
                        )
                        for line in details.splitlines():
                            if line.startswith("Related:"):
                                self.assertIn(
                                    line, event_links.related_link_lines(event)
                                )

    def test_unrepresentable_calendar_link_is_omitted_with_official_access_preserved(
        self,
    ) -> None:
        for suffix in ("欢" * 500, "%E6%AC%A2" * 210):
            with self.subTest(encoded=suffix.startswith("%")):
                link = "https://libwww.freelibrary.org/calendar/event/" + suffix
                events, _count = model.parse_feed(
                    rss(
                        [
                            {
                                "title": "Baby " + "欢" * 175,
                                "description": "Join us online via Zoom. Stories for babies.",
                                "date": "07/20/26",
                                "time": "10:00 A.M.",
                                "branch": "Parkway Central Library",
                                "link": link,
                            }
                        ]
                    ),
                    model.BRANCHES["CEN"],
                    "Baby",
                )
                event = events[0]
                self.assertEqual(event.link, link)
                for compact in (False, True):
                    self.assertEqual(
                        event_links.google_calendar_url(event, 60, compact=compact), ""
                    )
                payload = build_digest(
                    birth_date=date(2025, 11, 1),
                    reference_date=date(2026, 7, 19),
                    events=(event,),
                )
                self.assertEqual(
                    payload["metadata"]["included_occurrence_ids"],
                    [model.event_identity(event)],
                )
                for body in (payload["html"], payload["message"]):
                    self.assertIn(link, body)
                    self.assertNotIn("+ Calendar", body)
                    self.assertNotIn("calendar.google.com", body)
                self.assertNotIn('href=""', payload["html"])

    def test_description_keeps_paragraphs_and_only_safe_links(
        self,
    ) -> None:
        raw_description = (
            '<p onclick="alert(1)">First <strong>important</strong> paragraph.</p>'
            "<p>Second <em>gentle</em> paragraph with "
            '<a href="https://example.test/guide" style="position:fixed">'
            "a guide</a>.</p>"
            "<ul><li>One useful detail</li><li>Another detail</li></ul>"
            '<script>alert("unsafe")</script>'
            '<a href="javascript:alert(1)">unsafe link</a>'
        )
        event = make_event(
            title="Family Storytime with AAC",
            event_date=date(2026, 7, 25),
            start_time=time(11),
            raw_html=raw_description,
            link="https://libwww.freelibrary.org/calendar/event/171403",
            image_url=(
                "https://libwww.freelibrary.org/assets/images/calendar/"
                "events/2026/11/.jpg"
            ),
            branch=model.BRANCHES["SWK"],
            age_categories=("Baby", "Toddler", "Preschool"),
        )
        self.assertEqual(
            event.description,
            (
                "First important paragraph.\n\n"
                "Second gentle paragraph with a guide.\n\n"
                "One useful detail\n\nAnother detail\n\nunsafe link"
            ),
        )
        self.assertEqual(
            event.links,
            (model.DescriptionLink("a guide", "https://example.test/guide"),),
        )
