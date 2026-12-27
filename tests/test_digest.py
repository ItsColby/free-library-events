from __future__ import annotations

import unittest
import urllib.parse
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import permutations
from typing import Any
from unittest.mock import MagicMock, patch

from custom_components.free_library_events import (
    calendar_data,
    digest,
    email_render,
    model,
    webcal,
)
from custom_components.free_library_events.const import (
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
    filter_mode: str,
    **options: Any,
) -> dict[str, Any]:
    week_start, week_end = model.digest_week_bounds(reference_date)
    selection = digest.select_digest_events(
        events,
        birth_date=birth_date,
        filter_mode=filter_mode,
        week_start=week_start,
        week_end=week_end,
    )
    options.setdefault("source_counts", {})
    return digest.build_digest(
        selection=selection,
        birth_date=birth_date,
        reference_date=reference_date,
        filter_mode=filter_mode,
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
            CONF_FILTER_MODE: "Broad",
            CONF_CALENDAR_DURATION: 60,
        }
        snapshot = model.merge_events([event, duplicate, moved, next_week])
        items = calendar_data.build_calendar_items(snapshot, config)
        included = digest.select_digest_events(
            snapshot,
            birth_date=date(2025, 1, 15),
            filter_mode="Broad",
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
        link = urllib.parse.urlparse(email_render.google_calendar_url(event, 60))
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
                        CONF_FILTER_MODE: "Broad",
                        CONF_CALENDAR_DURATION: 60,
                    },
                )[0]
                self.assertEqual(item.summary, label + title)
                email_tags = [
                    text
                    for _kind, text in email_render.event_chip_specs(event)
                    if text in ("Full", "Waitlist")
                ]
                self.assertEqual(email_tags, [label.split()[1]] if label else [])

    def test_calendar_and_digest_link_keep_elapsed_duration_at_dst(self) -> None:
        config = {
            CONF_BIRTH_DATE: "2025-01-15",
            CONF_FILTER_MODE: "Broad",
            CONF_CALENDAR_DURATION: 60,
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
                        email_render.google_calendar_url(row, 60)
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

    def test_digest_labels_clock_changes_in_published_ranges(self) -> None:
        for day, start, description, label in (
            (
                date(2026, 3, 8),
                time(1, 45),
                "From 1:45 a.m. to 3:15 a.m.",
                "1:45 AM EST \N{EN DASH} 3:15 AM EDT",
            ),
            (
                date(2026, 11, 1),
                time(1, 45),
                "From 1:45 a.m. to 2:15 a.m.",
                "1:45 AM EDT \N{EN DASH} 2:15 AM EST",
            ),
            (
                date(2026, 11, 1),
                time(1, 45),
                "A 30-minute program.",
                "1:45 AM EDT \N{EN DASH} 1:15 AM EST",
            ),
        ):
            with self.subTest(day=day, description=description):
                event = make_event(
                    title="Family Night",
                    event_date=day,
                    start_time=start,
                    description=description,
                    link="",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                    end_at=model.explicit_end_at(day, start, description),
                )
                payload = build_digest(
                    child_name="Avery",
                    birth_date=date(2025, 1, 15),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(event.branch,),
                    reference_date=day - timedelta(days=6),
                    events=(event,),
                )
                self.assertIn(label, str(payload["html"]))
                self.assertIn(label, str(payload["message"]))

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

        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=(merged,),
        )
        self.assertEqual(payload["metadata"]["scanned_count"], 1)
        self.assertIn("Storyhour Room", payload["html"])
        self.assertIn(richer.image_url, payload["html"])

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
            week_start=date(2026, 7, 20),
            week_end=date(2026, 7, 26),
        )
        self.assertEqual(selection.weekly, [])
        self.assertEqual(selection.included, [])

        other = replace(base, link="https://example.test/events/17")
        selected = digest.select_digest_events(
            model.merge_events((other, base, illustrated)),
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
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

    def test_description_preserves_paragraphs_safe_links_and_rich_formatting(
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
        card = email_render.render_event_card(
            digest._build_card(event), duration_minutes=60
        )

        self.assertEqual(card.count('class="event-description-paragraph"'), 3)
        self.assertIn("<strong>important</strong>", card)
        self.assertIn("<em>gentle</em>", card)
        self.assertIn("<ul", card)
        self.assertIn("<li", card)
        self.assertIn('href="https://example.test/guide"', card)
        self.assertNotIn("onclick", card)
        self.assertNotIn("position:fixed", card)
        self.assertNotIn("javascript:", card)
        self.assertNotIn("alert", card)
        self.assertIn(
            'alt="View official event details for Family Storytime with AAC"',
            card,
        )
        self.assertIn("<strong>Library age listing:</strong>", card)
        self.assertNotIn("<strong>Ages:</strong>", card)
        self.assertLess(
            card.index('class="event-audience"'),
            card.index('class="event-description-paragraph"'),
        )
        self.assertIn('<span aria-hidden="true">', card)

    def test_event_chips_show_all_useful_source_backed_context(self) -> None:
        event = make_event(
            title="Inclusive outdoor program",
            event_date=date(2026, 7, 25),
            start_time=time(11),
            description=(
                "Join our AAC storytime and music program, then stay for playgroup "
                "and playtime. This outdoor program has a to-go craft while supplies "
                "last. Kids of all ages are welcome. "
                "Siblings are welcome. In unfavorable weather it will be cancelled. "
                "Registration is required. All participants receive AAC boards to "
                "take home."
            ),
            link="https://libwww.freelibrary.org/calendar/event/171403",
            image_url="",
            branch=model.BRANCHES["SWK"],
            age_categories=("Baby", "Toddler", "Preschool"),
        )

        card = email_render.render_event_card(
            digest._build_card(event), duration_minutes=60
        )

        self.assertIn('class="event-highlights"', card)
        self.assertIn(
            "<strong>Library age listing:</strong> Baby · Toddler · Preschool",
            card,
        )
        self.assertNotIn(">Toddler</span>", card)
        self.assertNotIn(">Preschool</span>", card)
        for label in (
            "Registration required",
            "Weather dependent",
            "Limited supplies",
            "Outdoors",
            "Take-home craft",
        ):
            self.assertIn(f">{label}</span>", card)
        chips = email_render.event_chip_specs(event)
        self.assertEqual(len(chips), email_render.MAX_EVENT_CHIPS)
        self.assertEqual(chips[0], ("action", "Registration required"))
        for label in ("Weather dependent", "Limited supplies"):
            self.assertIn(("action", label), chips)
        self.assertNotIn(">Crafts</span>", card)
        for generic_label in ("Family Programs", "Storytimes", "Children", "Family"):
            self.assertNotIn(f">{generic_label}</span>", card)
        self.assertLess(
            card.index(">Registration required</span>"),
            card.index("Join our AAC storytime"),
        )

        topic_card = email_render.render_event_card(
            digest._build_card(
                make_event(
                    event,
                    title="Inclusive program",
                    description="An AAC storytime with live music.",
                )
            ),
            duration_minutes=60,
        )
        for label in ("AAC", "Storytime", "Music"):
            self.assertIn(f">{label}</span>", topic_card)

        no_registration_event = make_event(
            event,
            description="This outdoor AAC program requires no registration.",
        )
        self.assertNotIn(
            "Registration required",
            email_render.render_event_card(
                digest._build_card(no_registration_event), duration_minutes=60
            ),
        )

        title_repeats = make_event(
            event,
            title="AAC Music Storytime, Playgroup, Playtime, and Crafternoon",
            description="Kids of all ages are welcome.",
        )
        repeated_labels = {
            label for _kind, label in email_render.event_chip_specs(title_repeats)
        }
        for redundant_label in (
            "AAC",
            "Music",
            "Storytime",
            "Playgroup",
            "Playtime",
            "Crafts",
        ):
            self.assertNotIn(redundant_label, repeated_labels)

        broad_published_audience = make_event(
            event,
            description="Toys for a range of ages.",
            age_categories=("Toddler", "Preschool", "School Age"),
        )
        self.assertNotIn(
            "Broad ages",
            {
                label
                for _kind, label in email_render.event_chip_specs(
                    broad_published_audience
                )
            },
        )
        narrow_published_audience = replace(
            broad_published_audience,
            age_categories=("Toddler",),
        )
        self.assertIn(
            "Broad ages",
            {
                label
                for _kind, label in email_render.event_chip_specs(
                    narrow_published_audience
                )
            },
        )

        incidental_music = make_event(
            event,
            title="Baby and Toddler Playtime",
            description="Play with toys while listening to music.",
        )
        self.assertNotIn(
            "Music",
            {label for _kind, label in email_render.event_chip_specs(incidental_music)},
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
        rendered = email_render.render_description(events[0].body)
        for label in ("Register", "Empty", "Top", "Anchor", "Query"):
            self.assertNotIn(f">{label}</a>", rendered)
        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["SWK"]],
            reference_date=date(2026, 7, 18),
            events=events,
        )
        self.assertIn(
            f"Event details: {model.BRANCHES['SWK'].calendar_url}",
            payload["message"],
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
        self.assertIn(
            "<strong>Learn about</strong>", email_render.render_description(event.body)
        )
        self.assertEqual(
            event.links,
            (
                model.DescriptionLink(
                    "Augmentative and Alternative Communication (AAC)",
                    "https://www.asha.org/public/speech/disorders/aac/",
                ),
            ),
        )
        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["SWK"]],
            reference_date=date(2026, 7, 18),
            events=events,
        )
        self.assertIn(
            'href="https://www.asha.org/public/speech/disorders/aac/"', payload["html"]
        )
        self.assertNotIn("javascript:", payload["html"])
        self.assertIn("Storyhour Room", payload["html"])
        self.assertIn(
            "Related: Augmentative and Alternative Communication (AAC): "
            "https://www.asha.org/public/speech/disorders/aac/",
            payload["message"],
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
            email_render.event_calendar_location(event),
            f"{expected}, Philadelphia, PA",
        )
        calendar_query = urllib.parse.parse_qs(
            urllib.parse.urlsplit(email_render.google_calendar_url(event, 60)).query
        )
        self.assertEqual(calendar_query["location"], [f"{expected}, Philadelphia, PA"])
        self.assertEqual(
            email_render.event_location_summary(event),
            f"{expected} {email_render.MIDDLE_DOT} Hosted by Parkway Central Library",
        )
        for compact in (False, True):
            with self.subTest(compact=compact):
                card = email_render.render_event_card(
                    digest._build_card(event), duration_minutes=60, compact=compact
                )
                self.assertIn(
                    '<span aria-hidden="true">&#128205;</span>&nbsp;'
                    '<a class="event-location-link"',
                    card,
                )
                self.assertIn(f">{expected}</a>", card)
                self.assertIn("Hosted by Parkway Central Library", card)
        directions = email_render.event_directions_url(event)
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
        self.assertEqual(email_render.event_location_note(event), note)
        self.assertEqual(email_render.event_calendar_location(event), location)
        self.assertEqual(email_render.event_directions_url(event), "")
        self.assertEqual(
            email_render.event_location_summary(event),
            f"Location depends on weather {email_render.MIDDLE_DOT} "
            "Hosted by Parkway Central Library",
        )
        location_html = email_render._event_location_html(event)
        self.assertNotIn("ground floor", location_html)
        self.assertNotIn("href=", location_html)
        self.assertIn("Location depends on weather", location_html)

        for compact in (False, True):
            with self.subTest(compact=compact):
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        email_render.google_calendar_url(event, 60, compact=compact)
                    ).query
                )
                self.assertEqual(query["location"], [location])
                self.assertIn(note, query["details"][0])
                self.assertIn("Hosted by Parkway Central Library", query["details"][0])

        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["CEN"],),
            reference_date=date(2026, 7, 19),
            events=[event],
        )
        self.assertIn("Location depends on weather", payload["html"])
        self.assertIn("Hosted by Parkway Central Library", payload["html"])
        self.assertIn("Location depends on weather", payload["message"])
        self.assertIn(description, payload["message"])
        self.assertNotIn("https://www.google.com/maps/search/", payload["html"])
        self.assertNotIn("https://www.google.com/maps/search/", payload["message"])

        explicit_park = replace(event, venue="Bluebird Park")
        self.assertEqual(email_render.event_calendar_location(explicit_park), location)
        self.assertNotIn(
            "Outdoors",
            {label for _kind, label in email_render.event_chip_specs(explicit_park)},
        )
        self.assertEqual(
            model.event_identity(explicit_park), model.event_identity(event)
        )
        hybrid = replace(explicit_park, modality="hybrid")
        self.assertEqual(
            email_render.event_calendar_location(hybrid), f"{location} (hybrid)"
        )
        self.assertIn("Online option", email_render.event_location_summary(hybrid))
        self.assertEqual(email_render.event_directions_url(hybrid), "")
        online = replace(explicit_park, modality="online")
        self.assertEqual(email_render.event_location_note(online), "")
        self.assertEqual(email_render.event_calendar_location(online), "Online")
        self.assertEqual(email_render.event_location_summary(online), "Online")

    def test_source_highlights_survive_email_description_excerpt(self) -> None:
        for tail, expected in (
            ("Advance registration is required.", "Registration required"),
            (
                "In inclement weather, the program will be cancelled.",
                "Weather dependent",
            ),
        ):
            with self.subTest(tail=tail):
                event = make_event(
                    title="Community gathering",
                    event_date=date(2026, 7, 20),
                    start_time=time(10),
                    description="Stories and songs. " * 200 + tail,
                    link="https://example.test/long-description",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                )
                displayed = digest._build_card(event)
                self.assertTrue(displayed.truncated)
                self.assertNotIn(tail, displayed.excerpt.text)
                self.assertEqual(
                    model.event_identity(displayed.event), model.event_identity(event)
                )
                for compact in (False, True):
                    card = email_render.render_event_card(
                        displayed, duration_minutes=60, compact=compact
                    )
                    self.assertIn(expected, card)
                response = build_digest(
                    child_name="Example",
                    birth_date=date(2025, 11, 15),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(event.branch,),
                    reference_date=date(2026, 7, 19),
                    events=(event,),
                )
                self.assertIn(expected, response["html"])
                self.assertIn(expected, response["message"])
                self.assertEqual(response["metadata"]["truncated_description_count"], 1)
                self.assertLessEqual(
                    response["metadata"]["html_bytes"], digest.MAX_DIGEST_HTML_BYTES
                )

    def test_excerpt_highlights_use_full_source_negation_and_qualifications(
        self,
    ) -> None:
        for beginning, ending in (
            (
                "Registration is required. Weather permitting. ",
                "Registration is not required. The event will not be cancelled for weather.",
            ),
            ("", "Registration is required for adults only."),
        ):
            with self.subTest(ending=ending):
                event = make_event(
                    age_categories=(),
                    title="Community gathering",
                    event_date=date(2026, 7, 20),
                    start_time=time(10),
                    description=beginning + "Stories and songs. " * 200 + ending,
                    link="https://example.test/qualified-description",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                )
                displayed = digest._build_card(event)
                self.assertTrue(displayed.truncated)
                self.assertNotIn(ending, displayed.excerpt.text)
                for compact in (False, True):
                    card = email_render.render_event_card(
                        displayed, duration_minutes=60, compact=compact
                    )
                    self.assertNotIn('class="event-highlights"', card)

    def test_weather_location_note_survives_email_description_excerpt(self) -> None:
        event = make_event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description=(
                "Songs and stories for babies. " * 200
                + "In inclement weather, the program will move indoors."
            ),
            link="https://example.test/long-conditional-location",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
            venue="Bluebird Park",
        )
        displayed = digest._build_card(event)
        self.assertTrue(displayed.truncated)
        self.assertNotIn("weather", displayed.excerpt.text)
        self.assertEqual(
            model.event_identity(displayed.event), model.event_identity(event)
        )
        self.assertEqual(email_render.event_directions_url(displayed.event), "")
        for compact in (False, True):
            with self.subTest(compact=compact):
                rendered = email_render.render_event_card(
                    displayed, duration_minutes=60, compact=compact
                )
                self.assertIn("Location depends on weather", rendered)
                self.assertNotIn("https://www.google.com/maps/search/", rendered)
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        email_render.google_calendar_url(
                            displayed.event, 60, compact=compact
                        )
                    ).query
                )
                self.assertEqual(
                    query["location"],
                    ["Location depends on weather; check the official listing"],
                )
                self.assertIn(
                    email_render.event_location_note(event), query["details"][0]
                )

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
                self.assertTrue(email_render.event_location_note(event))
                self.assertEqual(email_render.event_directions_url(event), "")
                self.assertEqual(
                    email_render.event_calendar_location(event),
                    "Location depends on weather; check the official listing",
                )
                labels = {
                    label for _kind, label in email_render.event_chip_specs(event)
                }
                self.assertNotIn("Weather dependent", labels)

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
                self.assertEqual(email_render.event_location_note(event), "")
                self.assertEqual(
                    email_render.event_calendar_location(event),
                    "Bluebird Park, Philadelphia, PA",
                )
                self.assertTrue(email_render.event_directions_url(event))

    def test_age_on_event_date(self) -> None:
        self.assertEqual(model.age_on(date(2025, 1, 15), date(2026, 7, 24)), (1, 6, 9))

    def test_age_display_uses_conversational_units(self) -> None:
        for birth_date, expected in (
            (date(2026, 7, 1), "2 weeks"),
            (date(2026, 5, 18), "2 months"),
            (date(2026, 1, 15), "6 months"),
            (date(2025, 1, 15), "18 months"),
            (date(2024, 1, 15), "2½ years"),
            (date(2023, 9, 15), "2 years"),
            (date(2021, 1, 15), "5 years"),
        ):
            with self.subTest(birth_date=birth_date):
                self.assertEqual(
                    model.format_age(birth_date, date(2026, 7, 18)), expected
                )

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

    def test_truncated_description_keeps_its_published_structure(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": (
                "<p>The literacy guide is <em>useful</em>.</p>"
                '<ul><li>Read the <a href="https://example.test/guide">'
                "<strong>literacy guide</strong></a>.</li>"
                f"<li>{'More useful information. ' * 100}</li></ul>"
                '<p><a href="https://example.test/details">More details</a></p>'
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://example.test/event",
        }
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        (event,) = events
        displayed = digest._build_card(event)
        expected, clipped = email_render.clip_text(
            event.description, digest.MAX_CARD_DESCRIPTION_CHARS
        )
        self.assertTrue(clipped)
        self.assertTrue(displayed.truncated)
        self.assertEqual(" ".join(displayed.excerpt.text.split()), expected)
        self.assertIs(displayed.event, event)

        rendered = email_render.render_event_card(displayed, duration_minutes=60)
        self.assertIn(">The literacy guide is <em>useful</em>.</p>", rendered)
        self.assertIn('class="event-description-list"', rendered)
        self.assertIn('>Read the <a href="https://example.test/guide"', rendered)
        self.assertIn("><strong>literacy guide</strong></a>.</li>", rendered)
        self.assertIn("…</li></ul>", rendered)
        self.assertNotIn('href="https://example.test/details"', rendered)
        message = email_render.render_plain_text(
            [displayed],
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            week_start=date(2026, 7, 20),
            week_end=date(2026, 7, 26),
            branches=(event.branch,),
            duration_minutes=60,
            show_source_note=False,
        )
        self.assertIn(expected, message.splitlines())
        self.assertIn("Related: More details: https://example.test/details", message)

    def test_inactive_events_are_not_returned(self) -> None:
        event = make_event(
            title="Art Workshop: POSTPONED to July 27",
            event_date=date(2026, 7, 20),
            start_time=time(10, 0),
            description="For babies and toddlers with caregivers.",
            link="https://example.test/postponed",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )

        self.assertFalse(model.event_is_active(event))

        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=[event],
        )
        self.assertEqual(payload["metadata"]["scanned_count"], 0)
        self.assertEqual(payload["metadata"]["omitted_count"], 0)
        self.assertNotIn(event.title, payload["message"])
        self.assertNotIn(event.title, payload["html"])

    def test_digest_output_contains_google_links_and_expected_ids(self) -> None:
        fixture_items = {
            "SWK": [
                {
                    "title": "07/22/26: Baby Music - Charles Santore Library",
                    "description": "A music program for babies and caregivers.",
                    "date": "07/22/26",
                    "time": "10:30 A.M.",
                    "branch": "Charles Santore Library",
                    "link": "https://example.test/events/1001",
                },
                {
                    "title": "07/20/26: Teen Games - Charles Santore Library",
                    "description": "Open to all individuals ages 12 to 18.",
                    "date": "07/20/26",
                    "time": "4:00 P.M.",
                    "branch": "Charles Santore Library",
                    "link": "https://example.test/events/1002",
                },
            ],
            "IND": [
                {
                    "title": "07/24/26: Baby Storytime  Playgroup - Independence Library",
                    "description": "Stories and songs for babies and toddlers with caregivers.",
                    "date": "07/24/26",
                    "time": "10:30 A.M.",
                    "branch": "Independence Library",
                    "link": "https://example.test/events/1003",
                }
            ],
            "CEN": [
                {
                    "title": "07/22/26: Family Storytime - Parkway Central Library",
                    "description": "Stories and songs for babies and caregivers.",
                    "date": "07/22/26",
                    "time": "11:00 A.M.",
                    "branch": "Parkway Central Library",
                    "link": "https://example.test/events/1004",
                }
            ],
            "PCI": [
                {
                    "title": "07/23/26: Toddler Art Studio - Philadelphia City Institute",
                    "description": "Process art for toddlers and caregivers.",
                    "date": "07/23/26",
                    "time": "11:15 A.M.",
                    "branch": "Philadelphia City Institute",
                    "link": "https://example.test/events/1005",
                }
            ],
        }
        events = []
        for code, items in fixture_items.items():
            parsed, _ = model.parse_feed(
                rss(items), model.BRANCHES[code], "Toddler" if code == "PCI" else "Baby"
            )
            events.extend(parsed)

        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=list(model.BRANCHES.values()),
            reference_date=date(2026, 7, 17),
            events=events,
        )

        self.assertEqual(
            payload["subject"],
            "4 library activities for Avery 📚 · Jul 20–26",  # noqa: RUF001
        )
        self.assertEqual(payload["metadata"]["included_count"], 4)
        self.assertEqual(payload["metadata"]["omitted_count"], 1)
        self.assertEqual(
            payload["metadata"]["included_event_ids"],
            ["1001", "1004", "1005", "1003"],
        )
        self.assertIn("calendar.google.com/calendar/render", payload["html"])
        self.assertIn('class="email-button"', payload["html"])
        self.assertNotRegex(
            payload["html"],
            r"line-height:\d+(?:\.\d+)?(?=[;\"'])",
        )
        self.assertIn("mso-hide:all", payload["html"])
        self.assertIn("opacity:0", payload["html"])
        self.assertIn('class="event-day-heading"', payload["html"])
        self.assertIn('class="event-day-spacer"', payload["html"])
        for body in (payload["html"], payload["message"]):
            self.assertIn(
                "No end time was found in the fetched data for these events. Their Google Calendar links use a 60-minute fallback duration; check the listing before saving.",
                body,
            )
        self.assertIn(
            "Wednesday–Friday from 4 libraries, with age notes, directions, and calendar links.",  # noqa: RUF001
            payload["html"],
        )
        self.assertIn(
            "4 activities selected for Avery across 4 libraries.",
            payload["html"],
        )
        self.assertNotIn("18 South 7th Street", payload["html"])
        self.assertIn(
            'href="https://example.test/events/1003"',
            payload["html"],
        )
        self.assertIn(
            "https://www.google.com/maps/search/?api=1&amp;query=Independence+Library",
            payload["html"],
        )
        self.assertNotIn("1905 Locust Street", payload["html"])
        self.assertEqual(payload["metadata"]["scanned_count"], 5)
        self.assertIn("<h2", payload["html"])
        self.assertIn("<h3", payload["html"])
        self.assertEqual(payload["html"].count("Wednesday, July 22"), 1)
        self.assertEqual(payload["message"].count("WEDNESDAY, JULY 22"), 1)
        self.assertIn("text-decoration:underline", payload["html"])
        self.assertIn("@media only screen and (max-width:620px)", payload["html"])
        self.assertIn("@media only screen and (max-width:390px)", payload["html"])
        self.assertIn(
            'class="event-location-link" href=',
            payload["html"],
        )
        self.assertNotRegex(
            payload["html"],
            r'class="event-location-link"[^>]*><span aria-hidden="true">',
        )
        self.assertIn('class="branch-calendar-table"', payload["html"])
        for branch in model.BRANCHES.values():
            self.assertIn(branch.calendar_url, payload["html"])
        self.assertEqual(
            payload["html"].count('class="branch-calendar-link"'), len(model.BRANCHES)
        )
        self.assertIn('class="email-button-cell"', payload["html"])
        self.assertIn('class="email-button-link"', payload["html"])
        self.assertIn(
            ".branch-calendar-cell {display:block!important;width:auto!important}",
            payload["html"],
        )
        self.assertIn("html,body {color-scheme:only light}", payload["html"])
        self.assertIn("Official branch calendars:", payload["html"])

    def test_branch_distance_prioritization_never_renders_distance_copy(self) -> None:
        branch_event = make_event(
            title="Baby Storytime",
            event_date=date(2026, 7, 22),
            start_time=time(10, 30),
            description="Stories for babies.",
            link="https://example.test/events/branch",
            image_url="",
            branch=model.BRANCHES["SWK"],
            age_categories=("Baby",),
        )
        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"],),
            reference_date=date(2026, 7, 19),
            events=[branch_event],
            distance_by_branch_code={"SWK": 1_609.344},
        )

        self.assertNotRegex(payload["html"], r"(?:~|&lt;)?\d+(?:\.\d+)?\s*mi\b")
        self.assertNotIn("distance", payload["html"].lower())
        self.assertNotRegex(payload["message"], r"(?:~|<)?\d+(?:\.\d+)?\s*mi\b")
        self.assertNotIn("distance", payload["message"].lower())
        self.assertEqual(payload["html"].count('class="branch-calendar-cell"'), 1)
        self.assertEqual(payload["html"].count('class="branch-calendar-empty"'), 1)

        offsite_card = email_render.render_event_card(
            digest._build_card(replace(branch_event, venue="Sister Cities Park")),
            duration_minutes=60,
        )
        self.assertNotRegex(offsite_card, r"(?:~|&lt;)?\d+(?:\.\d+)?\s*mi\b")

    def test_source_coverage_and_errors_are_disclosed_in_both_bodies(self) -> None:
        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=list(model.BRANCHES.values()),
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

        notice = "Some feed requests failed or have unresolved coverage limits."
        for body in (payload["message"], payload["html"]):
            self.assertIn(
                f"{notice} Use the official branch calendars to check for other events.",
                body,
            )
            self.assertNotIn(
                "Philadelphia City Institute — Toddler reached its 10-item limit",
                body,
            )
            self.assertNotIn("Charles Santore Library — School Age", body)
            self.assertLess(
                body.index(notice),
                body.index("Official branch calendars:"),
            )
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

    def test_digest_prioritizes_event_and_omits_unknown_facts(self) -> None:
        event = make_event(
            age_categories=(),
            title="Baby & Toddler Storytime!",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="Stories, songs, rhymes, and bounces for ages 2 and under.",
            link="https://libwww.freelibrary.org/calendar/event/166375",
            image_url="https://example.test/full-flyer.jpg",
            branch=model.BRANCHES["CEN"],
            end_at=naive_datetime(2026, 7, 20, 11, 30),
        )
        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=[event],
        )

        card = payload["html"]
        self.assertIn(
            "1 activity selected for Avery at 1 library.",
            card,
        )
        self.assertEqual(payload["metadata"]["scanned_count"], 1)
        self.assertIn(f"10:30{model.EN_DASH}11:30 AM", card)
        self.assertNotIn(model.BRANCHES["CEN"].address, card)
        self.assertIn(
            "https://www.google.com/maps/search/?api=1&amp;query=Parkway+Central+Library",
            card,
        )
        self.assertNotIn("No end time was found", card)

        message = payload["message"]
        self.assertIn(
            f"10:30{model.EN_DASH}11:30 AM | Baby & Toddler Storytime!",
            message,
        )
        self.assertNotIn(model.BRANCHES["CEN"].address, message)
        self.assertIn(
            f"Parkway Central Library: {email_render.directions_url(model.BRANCHES['CEN'])}",
            message,
        )

    def test_digest_can_replace_remote_images_with_cid_or_omit_them(self) -> None:
        first = make_event(
            age_categories=(),
            title="Embedded flyer",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="Stories for children ages 2 and under.",
            link="https://libwww.freelibrary.org/calendar/event/1001",
            image_url="https://libwww.freelibrary.org/images/first.png",
            branch=model.BRANCHES["CEN"],
        )
        second = replace(
            first,
            title="Unavailable flyer",
            link="https://libwww.freelibrary.org/calendar/event/1002",
            image_url="https://libwww.freelibrary.org/images/second.png",
        )
        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=[first, second],
            images={first.image_url: ("cid:event-01.png", "side")},
        )

        self.assertIn('src="cid:event-01.png"', payload["html"])
        self.assertNotIn(first.image_url, payload["html"])
        self.assertNotIn(second.image_url, payload["html"])
        self.assertEqual(
            payload["html"].count('class="event-poster-image-cell"'),
            1,
        )

    def test_child_name_is_configurable(self) -> None:
        payload = build_digest(
            child_name="Morgan",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["IND"]],
            reference_date=date(2026, 7, 17),
            events=[],
        )
        self.assertIn("for Morgan", payload["subject"])
        self.assertIn("LIBRARY FUN FOR MORGAN", payload["message"])
        self.assertIn("Library fun for Morgan", payload["html"])
        self.assertIn(
            "No matching entries in this digest. The official branch calendars can help you check for other events.",
            payload["html"],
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
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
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

    def test_weather_and_outdoors_chips_share_the_venue_decision(self) -> None:
        for description, expected in (
            ("In inclement weather, the program will be held indoors.", ()),
            (
                "In inclement weather, the library closes early.",
                (("action", "Weather dependent"), ("logistics", "Outdoors")),
            ),
        ):
            event = make_event(
                title="Community gathering",
                event_date=date(2026, 7, 20),
                start_time=time(10),
                description=description,
                link="https://example.test/gathering",
                image_url="",
                branch=model.BRANCHES["CEN"],
                age_categories=(),
                venue="Neighborhood Park",
            )
            with (
                self.subTest(description=description),
                patch.object(
                    email_render,
                    "event_location_note",
                    wraps=email_render.event_location_note,
                ) as location_note,
            ):
                self.assertEqual(email_render.event_chip_specs(event), expected)
                location_note.assert_called_once_with(event)

    def test_highlights_respect_weather_location_and_negation(self) -> None:
        event = make_event(
            title="Community gathering",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="",
            link="https://libwww.freelibrary.org/calendar/event/chips",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )

        location_change = make_event(
            event,
            description=(
                "Cooler weather? We will meet indoors. Warmer weather? "
                "We will meet in the park."
            ),
        )
        location_labels = {
            label for _kind, label in email_render.event_chip_specs(location_change)
        }
        self.assertNotIn("Weather dependent", location_labels)

        inclement_location_change = make_event(
            event,
            description="In inclement weather, the program will move indoors.",
        )

        for risk in (
            "Severe weather may cancel the event.",
            "Weather permitting.",
        ):
            with self.subTest(risk=risk):
                conditional_with_risk = make_event(
                    inclement_location_change,
                    description=f"{inclement_location_change.description} {risk}",
                )
                self.assertTrue(email_render.event_location_note(conditional_with_risk))
                risk_labels = {
                    label
                    for _kind, label in email_render.event_chip_specs(
                        conditional_with_risk
                    )
                }
                self.assertIn("Weather dependent", risk_labels)

        negated = make_event(
            event,
            description=(
                "Registration is required for adults only; children may drop in. "
                "AAC boards are not provided. The event will not be cancelled for "
                "weather. No materials are provided."
            ),
        )
        labels = {label for _kind, label in email_render.event_chip_specs(negated)}
        self.assertNotIn("Registration required", labels)
        self.assertNotIn("AAC board provided", labels)
        self.assertNotIn("Weather dependent", labels)
        self.assertNotIn("Materials provided", labels)
        self.assertIn("Drop-in", labels)

        american_spelling = make_event(
            event,
            description=(
                "Weather update: the event will not be canceled because of the weather."
            ),
        )
        self.assertNotIn(
            "Weather dependent",
            {
                label
                for _kind, label in email_render.event_chip_specs(american_spelling)
            },
        )

    def test_highlights_do_not_assert_explicitly_unavailable_features(self) -> None:
        event = make_event(
            age_categories=(),
            title="Community program",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            link="",
            image_url="",
            branch=model.BRANCHES["CEN"],
            description=(
                "No ASL interpretation will be available. This event is not "
                "sensory-friendly or bilingual. No drop-ins are welcome. "
                "It will not be outdoors. No crafts or music program. "
                "Caregiver participation is not required."
            ),
        )
        labels = {label for _kind, label in email_render.event_chip_specs(event)}
        for excluded in (
            "ASL interpreted",
            "Sensory-friendly",
            "Drop-in",
            "Outdoors",
            "Crafts",
            "Caregiver participation",
            "Bilingual",
            "Music",
        ):
            self.assertNotIn(excluded, labels)
        for description, excluded in (
            ("Drop-ins will not be welcome.", "Drop-in"),
            ("Crafts will not be offered.", "Crafts"),
            ("Drop-ins won't be welcome.", "Drop-in"),
            ("This event isn't sensory-friendly or bilingual.", "Sensory-friendly"),
            ("This event isn't sensory-friendly or bilingual.", "Bilingual"),
            ("No longer offering crafts.", "Crafts"),
            ("Crafts are no longer offered.", "Crafts"),
            ("This event is no longer sensory-friendly or bilingual.", "Bilingual"),
        ):
            with self.subTest(description=description):
                self.assertNotIn(
                    excluded,
                    {
                        label
                        for _kind, label in email_render.event_chip_specs(
                            make_event(event, description=description)
                        )
                    },
                )
        positive = make_event(
            event, description="No crafts. ASL interpretation is available."
        )
        self.assertIn(
            "ASL interpreted",
            {label for _kind, label in email_render.event_chip_specs(positive)},
        )

    def test_highlight_claim_grammar_matrix_preserves_positive_evidence(self) -> None:
        pattern = r"\bASL interpretation\b"
        predicates = (
            "available",
            "provided",
            "required",
            "offered",
            "welcome",
            "included",
            "planned",
        )
        negative_auxiliaries = (
            "not",
            "no longer",
            "is not",
            "is no longer",
            "are not",
            "are no longer",
            "was not",
            "was no longer",
            "were not",
            "were no longer",
            "will not be",
            "will no longer be",
            "has not been",
            "have not been",
            "isn't",
            "aren't",
            "wasn't",
            "weren't",
            "won't be",
            "hasn't been",
            "haven't been",
            "cannot be",
            "can't be",
        )
        positive_auxiliaries = (
            "",
            "is",
            "are",
            "was",
            "were",
            "will be",
            "has been",
            "have been",
        )
        cases = [
            (f"ASL interpretation {auxiliary} available.", False)
            for auxiliary in negative_auxiliaries
        ]
        cases.extend(
            (f"ASL interpretation is not {predicate}.", False)
            for predicate in predicates
        )
        cases.extend(
            (f"ASL interpretation {auxiliary} unavailable.", False)
            for auxiliary in positive_auxiliaries
        )
        cases.extend(
            (f"ASL interpretation {auxiliary} available.", True)
            for auxiliary in positive_auxiliaries
        )
        cases.extend(
            (f"ASL interpretation is {predicate}.", True) for predicate in predicates
        )
        cases.extend(
            (
                ("No ASL interpretation.", False),
                ("We will not provide ASL interpretation.", False),
                ("We no longer provide ASL interpretation.", False),
                ("There won't be any ASL interpretation.", False),
                ("No crafts. ASL interpretation is available.", True),
                ("No crafts or music; ASL interpretation will be provided.", True),
                ("We no longer offer crafts. ASL interpretation is available.", True),
                ("ASL interpretation is not unavailable.", True),
            )
        )
        for description, expected in dict.fromkeys(cases):
            for text in dict.fromkeys(
                (
                    description,
                    description.replace("'", "\N{RIGHT SINGLE QUOTATION MARK}"),
                )
            ):
                with self.subTest(description=text, expected=expected):
                    self.assertEqual(model.has_positive_claim(pattern, text), expected)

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

        self.assertEqual(email_render.event_directions_url(online), "")
        self.assertEqual(email_render.event_calendar_location(online), "Online")
        self.assertEqual(
            email_render.event_location_summary(hybrid),
            f"Parkway Central Library {email_render.MIDDLE_DOT} Storyhour Room"
            f" {email_render.MIDDLE_DOT} Online option",
        )
        self.assertTrue(email_render.event_directions_url(hybrid))

        online_card = email_render.render_event_card(
            digest._build_card(online), duration_minutes=60
        )
        self.assertIn('class="event-location"', online_card)
        self.assertIn("&#128205;</span>&nbsp;Online</div>", online_card)
        self.assertNotIn(">Online</a>", online_card)
        hybrid_card = email_render.render_event_card(
            digest._build_card(hybrid), duration_minutes=60
        )
        self.assertIn(
            '<span aria-hidden="true">&#128205;</span>&nbsp;'
            '<a class="event-location-link"',
            hybrid_card,
        )
        self.assertIn(
            f">Parkway Central Library {email_render.MIDDLE_DOT} Storyhour Room</a>"
            f" {email_render.MIDDLE_DOT} Online option",
            hybrid_card,
        )
        self.assertNotIn(
            "&#128205;</span>&nbsp;Parkway Central Library</a>", hybrid_card
        )
        self.assertNotRegex(hybrid_card, r">[^<]*Online option</a>")

        plain_text = email_render.render_plain_text(
            [digest._build_card(online)],
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            week_start=date(2026, 7, 20),
            week_end=date(2026, 7, 26),
            branches=[model.BRANCHES["CEN"]],
            duration_minutes=60,
            show_source_note=False,
        )
        self.assertIn(
            f" | {online.title}\nOnline\nLibrary age listing: Baby", plain_text
        )
        self.assertNotIn("\nOnline: \n", plain_text)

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
                    bool(email_render.event_directions_url(event)), expected != "online"
                )
                if "Storyhour Room" in description:
                    self.assertEqual(event.room, "Storyhour Room")
                    self.assertIn(
                        "Storyhour Room", email_render.event_location_summary(event)
                    )
                if (description, expected) not in location_cases:
                    continue
                for compact in (False, True):
                    card = email_render.render_event_card(
                        digest._build_card(event), duration_minutes=60, compact=compact
                    )
                    self.assertEqual("Online option" in card, expected == "hybrid")
                    self.assertEqual("maps/search/" in card, expected != "online")
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        email_render.google_calendar_url(event, 60)
                    ).query
                )
                self.assertEqual(
                    query["location"], [email_render.event_calendar_location(event)]
                )

    def test_card_times_name_a_shared_meridiem_once(self) -> None:
        day = date(2026, 7, 20)
        cases = (
            (time(10, 30), time(11, 30), "10:30\u201311:30 AM"),
            (time(10), time(11), "10\u201311 AM"),
            (time(11), time(13), "11 AM \u2013 1 PM"),
            (time(12), time(13), "12\u20131 PM"),
            (time(9), time(17), "9 AM \u2013 5 PM"),
            (time(11, 15), None, "11:15 AM"),
            (time(14), None, "2 PM"),
        )
        for start, end, expected in cases:
            event = make_event(
                event_date=day,
                start_time=start,
                end_at=datetime.combine(day, end) if end else None,
            )
            card = digest._build_card(event)
            for compact in (False, True):
                with self.subTest(expected=expected, compact=compact):
                    self.assertIn(
                        f'<div class="event-time">{expected}</div>',
                        email_render.render_event_card(
                            card, duration_minutes=60, compact=compact
                        ),
                    )

    def test_image_layout_follows_the_heading_with_a_smaller_poster(self) -> None:
        event = make_event(
            title="Family activity",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="A family activity for babies.",
            link="https://example.test/hero",
            image_url="cid:event-01.png",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )

        poster_card = digest._build_card(event)
        hero_card = replace(poster_card, image=(event.image_url, "hero"))
        hero = email_render.render_event_card(hero_card, duration_minutes=60)
        poster = email_render.render_event_card(poster_card, duration_minutes=60)

        self.assertIn('class="event-hero-image-cell"', hero)
        self.assertIn(f'width="{email_render.EMAIL_CONTENT_WIDTH}"', hero)
        self.assertIn("width:100%;max-width:100%;height:auto", hero)
        self.assertIn('class="event-poster-image-cell" colspan="2"', poster)
        width = email_render.EMAIL_POSTER_IMAGE_WIDTH
        self.assertIn(f'width="{width}" align="center"', poster)
        self.assertIn(
            f"width:100%;max-width:{width}px;height:auto;margin:0 auto",
            poster,
        )
        self.assertIn('class="event-heading-cell" colspan="2"', poster)
        for layout, card_html in (("hero", hero), ("poster", poster)):
            with self.subTest(layout=layout):
                self.assertLess(
                    card_html.index('class="event-heading-cell"'),
                    card_html.index(f'class="event-{layout}-image-cell"'),
                )
                self.assertLess(
                    card_html.index(f'class="event-{layout}-image-cell"'),
                    card_html.index('class="event-body-cell"'),
                )

    def test_event_cap_ranks_once_and_preserves_chronological_order_and_ties(
        self,
    ) -> None:
        day = date(2026, 7, 20)
        far, near = model.BRANCHES["CEN"], model.BRANCHES["SWK"]
        base = make_event(
            title="Baby Storytime",
            event_date=day,
            start_time=time(10),
            description="Stories and songs.",
            link="https://example.test/kept-tie",
            image_url="",
            branch=far,
            age_categories=("Baby",),
        )
        tied = replace(base, link="https://example.test/omitted-tie")
        early = replace(base, start_time=time(9), link="https://example.test/early")
        nearby = [
            replace(
                base,
                branch=near,
                start_time=time(hour),
                link=f"https://example.test/near-{hour}",
            )
            for hour in (11, 12)
        ]
        events = [tied, *reversed(nearby), base, early]
        kept = [early, base, *nearby]
        birth_date = date(2025, 11, 1)
        distances = {"SWK": 100.0, "CEN": 10_000.0}
        with (
            patch.object(digest, "MAX_EMAIL_EVENTS", 4),
            patch.object(
                digest, "distance_priority", wraps=digest.distance_priority
            ) as priority,
        ):
            payload = build_digest(
                child_name="Avery",
                birth_date=birth_date,
                filter_mode="Recommended",
                duration_minutes=60,
                selected_branches=(far, near),
                reference_date=day,
                events=events,
                distance_by_branch_code=distances,
            )

        render_args = {
            "child_name": "Avery",
            "birth_date": birth_date,
            "week_start": day,
            "week_end": date(2026, 7, 26),
            "branches": (far, near),
            "duration_minutes": 60,
            "show_source_note": False,
            "email_omitted_count": 1,
        }
        kept_cards = [digest._build_card(event) for event in kept]
        kept_ids = [model.event_identity(event) for event in kept]
        self.assertEqual(
            payload["html"],
            email_render.render_html(
                kept_cards,
                **render_args,
                full_event_ids=frozenset(kept_ids),
                rendered_cards={
                    (event_identity, False): email_render.render_event_card(
                        card, duration_minutes=60
                    )
                    for event_identity, card in zip(kept_ids, kept_cards, strict=True)
                },
                calendar_link_ids=frozenset(kept_ids),
            ),
        )
        self.assertEqual(
            payload["message"],
            email_render.render_plain_text(kept_cards, **render_args),
        )
        metadata = payload["metadata"]
        self.assertEqual(metadata["included_count"], 5)
        self.assertEqual(metadata["email_omitted_count"], 1)
        self.assertEqual(metadata["full_card_event_ids"], kept_ids)
        self.assertEqual(metadata["compact_card_count"], 0)
        self.assertEqual(metadata["html_bytes"], len(payload["html"].encode("utf-8")))
        self.assertEqual(priority.call_count, len(events))

    def test_html_budget_prioritizes_nearer_branches(self) -> None:
        description = "A detailed activity description with useful information. " * 80
        events = []
        for index in range(40):
            branch = model.BRANCHES["SWK"] if index % 2 else model.BRANCHES["CEN"]
            events.append(
                make_event(
                    title=f"General event {index}",
                    event_date=date(2026, 7, 20 + index % 6),
                    start_time=time(9 + index % 8, 30 if index % 2 else 0),
                    description=description,
                    link=f"https://libwww.freelibrary.org/calendar/event/{2000 + index}",
                    image_url="https://libwww.freelibrary.org/images/event.png",
                    branch=branch,
                    age_categories=("Baby",),
                )
            )

        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"], model.BRANCHES["CEN"]),
            reference_date=date(2026, 7, 19),
            events=events,
            distance_by_branch_code={"SWK": 100.0, "CEN": 10_000.0},
            routes={"SWK": "Walk 1 min", "CEN": "Walk 2 hr"},
        )

        metadata = payload["metadata"]
        self.assertLessEqual(metadata["html_bytes"], digest.MAX_DIGEST_HTML_BYTES)
        self.assertTrue(metadata["distance_priority_used"])
        self.assertGreater(metadata["compact_card_count"], 0)
        self.assertEqual(
            payload["html"].count("Walk "),
            metadata["compact_card_count"] + len(metadata["full_card_event_ids"]),
        )
        self.assertTrue(metadata["full_card_event_ids"])
        self.assertTrue(
            all(":SWK:" in identity for identity in metadata["full_card_event_ids"])
        )
        self.assertGreater(metadata["truncated_description_count"], 0)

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
                        displayed = digest._build_card(
                            make_event(
                                event,
                                end_at=explicit_end,
                                description=event.description
                                + " In inclement weather, we will move indoors.",
                            )
                        )
                        url = email_render.google_calendar_url(
                            displayed.event, 60, compact=compact
                        )
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                        details = query["details"][0]
                        self.assertLessEqual(
                            len(url), email_render.MAX_CALENDAR_URL_LENGTH
                        )
                        self.assertIn(f"Official event details: {event.link}", details)
                        self.assertIn(
                            email_render.event_location_note(displayed.event), details
                        )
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
                                    line, email_render.related_link_lines(event)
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
                        email_render.google_calendar_url(event, 60, compact=compact), ""
                    )
                    card = email_render.render_event_card(
                        digest._build_card(event), duration_minutes=60, compact=compact
                    )
                    self.assertIn(f'href="{link}"', card)
                    self.assertNotIn("Add to Google Calendar", card)
                    self.assertNotIn('href=""', card)
                payload = build_digest(
                    child_name="Avery",
                    birth_date=date(2025, 11, 1),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(model.BRANCHES["CEN"],),
                    reference_date=date(2026, 7, 19),
                    events=(event,),
                )
                self.assertEqual(
                    payload["metadata"]["included_occurrence_ids"],
                    [model.event_identity(event)],
                )
                for body in (payload["html"], payload["message"]):
                    self.assertIn(link, body)
                    self.assertNotIn("Add to Google Calendar", body)
                    self.assertNotIn("Their Google Calendar links use", body)
                self.assertIn("Monday from 1 library, with age notes.", payload["html"])
                self.assertNotIn("with calendar links", payload["html"])

        known_end = replace(
            event,
            title="Baby Storytime",
            link="https://example.test/known-end",
            end_at=naive_datetime(2026, 7, 20, 11),
        )
        omitted_known_end = replace(event, end_at=known_end.end_at)
        linked_fallback = replace(
            known_end, link="https://example.test/fallback", end_at=None
        )
        mixed_duration_note = (
            "No end time was found in the fetched data for some events. "
            "Their Google Calendar links use a 60-minute fallback duration; "
            "check the listing before saving."
        )
        for pair, expected_count, expect_note in (
            ((event, known_end), 1, False),
            ((omitted_known_end, linked_fallback), 1, True),
            ((known_end, linked_fallback), 2, True),
        ):
            with self.subTest(link_count=expected_count, fallback_note=expect_note):
                payload = build_digest(
                    child_name="Avery",
                    birth_date=date(2025, 11, 1),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(event.branch,),
                    reference_date=date(2026, 7, 19),
                    events=pair,
                )
                for body in (payload["html"], payload["message"]):
                    self.assertEqual(
                        body.count("Add to Google Calendar"), expected_count
                    )
                    if expect_note:
                        self.assertIn(mixed_duration_note, body)
                    else:
                        self.assertNotIn("Their Google Calendar links use", body)

    def test_final_html_budget_includes_photo_preheader_changes(self) -> None:
        events = [
            make_event(
                title=f"Baby activity {index}",
                event_date=date(2026, 7, 20),
                start_time=time(10 + index),
                description="A fun activity.",
                link=f"https://example.test/{index}",
                image_url="https://libwww.freelibrary.org/images/test.png",
                branch=model.BRANCHES["CEN"],
                age_categories=("Baby",),
            )
            for index in range(3)
        ]
        arguments = {
            "child_name": "Avery",
            "birth_date": date(2025, 11, 1),
            "week_start": date(2026, 7, 20),
            "week_end": date(2026, 7, 26),
            "branches": (model.BRANCHES["CEN"],),
            "duration_minutes": 60,
            "show_source_note": False,
        }
        cards = [digest._build_card(event) for event in events]
        rendered_cards = {
            (model.event_identity(card.event), True): email_render.render_event_card(
                card, duration_minutes=60, compact=True
            )
            for card in cards
        }
        compact = email_render.render_html(
            cards,
            **arguments,
            full_event_ids=frozenset(),
            rendered_cards=rendered_cards,
            calendar_link_ids=frozenset(
                model.event_identity(event)
                for event in events
                if email_render.google_calendar_url(event, 60, compact=True)
            ),
        )
        first_card_delta = len(
            email_render.render_event_card(cards[0], duration_minutes=60).encode(
                "utf-8"
            )
        ) - len(rendered_cards[(model.event_identity(events[0]), True)].encode("utf-8"))
        budget = len(compact.encode("utf-8")) + first_card_delta
        with patch.object(digest, "MAX_DIGEST_HTML_BYTES", budget):
            rendered, kept, full_ids, omitted = digest._render_budgeted_html(
                events,
                **arguments,
                distance_by_branch_code={},
            )
        self.assertLessEqual(len(rendered.encode("utf-8")), budget)
        self.assertEqual(
            [model.event_identity(card.event) for card in kept],
            [model.event_identity(event) for event in events],
        )
        self.assertEqual(omitted, 0)
        self.assertEqual(full_ids, frozenset())
        self.assertNotIn("with photos", rendered)

    def test_budgeted_cards_are_reused_without_changing_the_complete_response(
        self,
    ) -> None:
        events = [
            make_event(
                title=f"Baby activity {index} \N{SNOWMAN}",
                event_date=date(2026, 7, 20 + index % 6),
                start_time=time(10),
                description="Stories and play. " * 120,
                link=f"https://example.test/{index}",
                image_url="cid:original.png",
                branch=model.BRANCHES["CEN"],
                age_categories=("Baby",),
            )
            for index in range(100)
        ]
        arguments = {
            "child_name": "Avery",
            "birth_date": date(2025, 11, 1),
            "filter_mode": "Recommended",
            "duration_minutes": 60,
            "selected_branches": (model.BRANCHES["CEN"],),
            "reference_date": date(2026, 7, 19),
            "events": events,
        }
        for budget in (35_000, 80_000):
            with (
                self.subTest(budget=budget),
                patch.object(digest, "MAX_DIGEST_HTML_BYTES", budget),
            ):
                render_card = MagicMock(wraps=email_render.render_event_card)
                with (
                    patch.object(email_render, "render_event_card", new=render_card),
                    patch.object(digest, "render_event_card", new=render_card),
                ):
                    actual = build_digest(**arguments)
                self.assertLessEqual(render_card.call_count, 2 * len(events))
                self.assertLessEqual(actual["metadata"]["html_bytes"], budget)

        # The same occurrence needs a fresh render when display inputs change.
        arguments["events"] = events[:1]
        first = build_digest(**arguments)
        later = build_digest(
            **arguments,
            images={events[0].image_url: ("cid:later.png", "hero")},
        )
        self.assertIn("cid:original.png", first["html"])
        self.assertNotIn("cid:original.png", later["html"])
        self.assertIn("cid:later.png", later["html"])
        self.assertIn('class="event-hero-image-cell"', later["html"])

    def test_mobile_layout_keeps_every_card_rich_when_the_html_budget_allows(
        self,
    ) -> None:
        events = []
        for index in range(8):
            branch = model.BRANCHES["SWK"] if index < 5 else model.BRANCHES["CEN"]
            events.append(
                make_event(
                    title=f"Baby activity {index}",
                    event_date=date(2026, 7, 20 + index % 7),
                    start_time=time(9 + index % 8),
                    description="A useful activity for babies and caregivers.",
                    link=f"https://example.test/events/{index}",
                    image_url="https://libwww.freelibrary.org/images/event.png",
                    branch=branch,
                    age_categories=("Baby",),
                )
            )

        payload = build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"], model.BRANCHES["CEN"]),
            reference_date=date(2026, 7, 19),
            events=events,
            distance_by_branch_code={"SWK": 100.0, "CEN": 10_000.0},
        )

        metadata = payload["metadata"]
        self.assertEqual(metadata["included_count"], len(events))
        self.assertEqual(metadata["email_omitted_count"], 0)
        self.assertEqual(metadata["full_card_count"], len(events))
        self.assertEqual(metadata["compact_card_count"], 0)
        self.assertFalse(metadata["distance_priority_used"])
        self.assertEqual(payload["html"].count("<img "), len(events))
        self.assertEqual(
            payload["html"].count('class="event-description-paragraph"'), len(events)
        )
        self.assertNotIn('class="compact-calendar-link"', payload["html"])

    def test_pathological_event_count_has_an_explicit_bounded_overflow(self) -> None:
        events = [
            make_event(
                title=f"Baby activity {index}",
                event_date=date(2026, 7, 20 + index % 7),
                start_time=time(9 + index % 8, index % 60),
                description="A useful activity for babies and caregivers.",
                link=f"https://example.test/events/{index}",
                image_url="",
                branch=(model.BRANCHES["SWK"] if index % 2 else model.BRANCHES["CEN"]),
                age_categories=("Baby",),
            )
            for index in range(120)
        ]

        first_nearby = min(
            range(1, len(events), 2), key=lambda index: events[index].starts_at
        )
        source_url = "https://libwww.freelibrary.org/images/nearby.png"
        events[first_nearby] = replace(events[first_nearby], image_url=source_url)
        nearby = events[1::2]
        with patch.object(digest, "_build_card", wraps=digest._build_card) as display:
            payload = build_digest(
                child_name="Avery",
                birth_date=date(2025, 11, 1),
                filter_mode="Recommended",
                duration_minutes=60,
                selected_branches=(model.BRANCHES["SWK"], model.BRANCHES["CEN"]),
                reference_date=date(2026, 7, 19),
                events=events,
                images={source_url: ("cid:nearby.png", "side")},
                distance_by_branch_code={"SWK": 100.0, "CEN": 10_000.0},
            )

        self.assertLessEqual(display.call_count, digest.MAX_EMAIL_EVENTS)
        displayed = {call.args[0] for call in display.call_args_list}
        self.assertLessEqual(set(nearby), displayed)
        self.assertIn('src="cid:nearby.png"', payload["html"])

        metadata = payload["metadata"]
        self.assertEqual(metadata["included_count"], 120)
        self.assertLessEqual(metadata["html_bytes"], digest.MAX_DIGEST_HTML_BYTES)
        self.assertGreaterEqual(metadata["email_omitted_count"], 20)
        self.assertEqual(
            metadata["full_card_count"]
            + metadata["compact_card_count"]
            + metadata["email_omitted_count"],
            metadata["included_count"],
        )
        self.assertIn("matched activities were omitted", payload["html"])
        self.assertIn("matched activities were omitted", payload["message"])
        self.assertNotIn("Every matched event is included", payload["html"])

    def test_display_truncation_preserves_distinct_fallback_occurrence_ids(
        self,
    ) -> None:
        prefix = "A long baby activity title " * 12
        events = [
            make_event(
                title=prefix + suffix,
                event_date=date(2026, 7, 20),
                start_time=time(10),
                description="For babies and caregivers.",
                link="",
                image_url="",
                branch=model.BRANCHES["CEN"],
                age_categories=("Baby",),
            )
            for suffix in ("First occurrence", "Second occurrence")
        ]
        self.assertEqual(
            model.event_identity(digest._build_card(events[0]).event),
            model.event_identity(events[0]),
        )
        with patch.object(digest, "MAX_EMAIL_EVENTS", 1):
            payload = build_digest(
                child_name="Avery",
                birth_date=date(2025, 11, 1),
                filter_mode="Recommended",
                duration_minutes=60,
                selected_branches=(model.BRANCHES["CEN"],),
                reference_date=date(2026, 7, 19),
                events=events,
            )
        metadata = payload["metadata"]
        self.assertEqual(metadata["included_count"], 2)
        self.assertEqual(metadata["email_omitted_count"], 1)
        self.assertEqual(metadata["full_card_count"], 1)
        self.assertEqual(payload["html"].count('class="event-title"'), 1)
        self.assertEqual(
            metadata["full_card_event_ids"], [model.event_identity(events[0])]
        )
        self.assertIn("1 matched activity was omitted", payload["message"])
        self.assertNotIn("Every matched event is included", payload["html"])

    def test_dynamic_icons_use_words_instead_of_substrings(self) -> None:
        event = make_event(
            age_categories=(),
            title="Community Party",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="",
            link="",
            image_url="",
            branch=model.BRANCHES["CEN"],
        )
        self.assertEqual(email_render.icon_for(event), "\N{SPARKLES}")
        self.assertEqual(
            email_render.icon_for(replace(event, title="Bread Making")),
            "\N{SPARKLES}",
        )
        self.assertEqual(
            email_render.icon_for(replace(event, title="Art Workshop")),
            "\N{ARTIST PALETTE}",
        )
