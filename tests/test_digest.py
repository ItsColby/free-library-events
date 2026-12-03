from __future__ import annotations

import unittest
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import permutations
from unittest.mock import MagicMock, patch

from custom_components.free_library_events import (
    calendar_data,
    digest,
    email_render,
    matching,
    model,
)
from custom_components.free_library_events.const import (
    CONF_BIRTH_DATE,
    CONF_CALENDAR_DURATION,
    CONF_FILTER_MODE,
)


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
            f"<guid>{item['link']}</guid>"
            f"<startdate>{item['date']}</startdate>"
            f"<starttime>{item['time']}</starttime>"
            f"<eventimage>{item.get('image_url', '')}</eventimage>"
            "</item>"
        )
        for item in items
    ]
    return "<?xml version='1.0'?><rss><channel>" + "".join(rows) + "</channel></rss>"


class DigestTests(unittest.TestCase):
    def test_calendar_and_digest_use_the_same_snapshot_occurrences(self) -> None:
        sunday = date(2026, 7, 26)
        monday = date(2026, 7, 27)
        event = model.Event(
            "Family Night",
            sunday,
            time(23),
            "All ages. Runs from 11 p.m. to 12:30 a.m.",
            "https://example.org/events/family-night",
            "",
            model.BRANCHES["CEN"],
            end_at=model.explicit_end_at(
                sunday, time(23), "Runs from 11 p.m. to 12:30 a.m."
            ),
        )
        moved = replace(event, start_time=time(22), end_at=None)
        duplicate = replace(event, age_categories=("Baby",))
        next_week = replace(event, event_date=monday, end_at=None)
        config = {
            CONF_BIRTH_DATE: "2025-01-15",
            CONF_FILTER_MODE: "Broad",
            CONF_CALENDAR_DURATION: 60,
        }
        snapshot = model.merge_events([event, duplicate, moved, next_week])
        items = calendar_data.build_calendar_items(snapshot, config)
        _, included = digest.select_digest_events(
            snapshot,
            birth_date=date(2025, 1, 15),
            filter_mode="Broad",
            week_start=date(2026, 7, 20),
            week_end=sunday,
        )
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
                event = model.Event(
                    "Family Night",
                    day,
                    time(hour, 30),
                    "All ages.",
                    "",
                    "",
                    model.BRANCHES["CEN"],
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
                        [
                            value.strftime("%Y%m%dT%H%M%SZ")
                            for value in (item.start, item.end)
                        ],
                        [utc_start, utc_end],
                    )
                    self.assertEqual(
                        urllib.parse.parse_qs(url.query)["dates"],
                        [f"{utc_start}/{utc_end}"],
                    )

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
                event = model.Event(
                    "Family Night",
                    day,
                    start,
                    description,
                    "",
                    "",
                    model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                    end_at=model.explicit_end_at(day, start, description),
                )
                payload = digest.build_digest(
                    child_name="Avery",
                    birth_date=date(2025, 1, 15),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(event.branch,),
                    reference_date=day - timedelta(days=6),
                    events=(event,),
                    source_counts={},
                )
                self.assertIn(label, str(payload["html"]))
                self.assertIn(label, str(payload["message"]))

    def test_custom_feed_combines_branch_with_singular_age_parameter(self) -> None:
        url = model.BRANCHES["CEN"].rss_url_for_age("Baby")

        self.assertIn("location=CEN", url)
        self.assertIn("age=Baby", url)
        self.assertNotIn("ages=", url)

        expanded_url = model.BRANCHES["CEN"].rss_url_for_age_and_type(
            "Young Adult", "Family Programs"
        )
        self.assertIn("location=CEN", expanded_url)
        self.assertIn("age=Young+Adult", expanded_url)
        self.assertIn("type=Family+Programs", expanded_url)
        self.assertNotIn("types=", expanded_url)

    def test_age_source_plan_includes_overlapping_official_categories(self) -> None:
        self.assertEqual(
            model.age_categories_for_window(
                date(2025, 1, 15),
                date(2026, 7, 20),
                date(2026, 7, 26),
            ),
            ("Baby", "Toddler"),
        )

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
        self.assertEqual(
            model.source_age_categories_for_window(
                date(2025, 11, 7),
                date(2026, 7, 18),
                date(2026, 10, 16),
            ),
            ("Baby", "Toddler", "Preschool", "School Age", "Young Adult"),
        )
        self.assertEqual(
            model.source_age_categories_for_window(
                date(1996, 7, 18),
                date(2026, 7, 18),
                date(2026, 10, 16),
            ),
            ("Adult",),
        )
        self.assertEqual(
            model.source_age_categories_for_window(
                date(2008, 8, 15),
                date(2026, 6, 1),
                date(2026, 9, 1),
            ),
            ("Baby", "Toddler", "Preschool", "School Age", "Young Adult", "Adult"),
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
                self.assertEqual(
                    model.source_age_categories_for_window(
                        birth_date, start_date, end_date
                    ),
                    ("Baby", "Toddler", "Preschool", "School Age", "Young Adult")
                    if expected
                    else (),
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

    def test_official_age_category_precedes_title_only_inference(self) -> None:
        event = model.Event(
            title="Preschool Storytime",
            event_date=date(2026, 7, 24),
            start_time=time(10, 30),
            description="Stories, songs, and movement with caregivers.",
            link="https://example.test/events/structured-age",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Toddler",),
        )

        self.assertEqual(
            matching.classify_event(event, date(2025, 1, 15)),
            "best",
        )

    def test_explicit_inclusive_text_can_override_a_nonmatching_feed_category(
        self,
    ) -> None:
        cases = (
            (
                "Music with Ry",
                "A music program designed to get even the smallest kiddo clapping.",
                ("Toddler",),
                "good",
            ),
            (
                "Crafternoon for Kids",
                "Kids of all ages are welcome. Even the littlest littles can color.",
                ("School Age",),
                "good",
            ),
            (
                "Library Playgroup",
                "Toys good for a range of ages are available.",
                ("Toddler", "Preschool", "School Age"),
                "possible",
            ),
            (
                "Family Storytime with AAC",
                "An inclusive storytime where all children can communicate and take part.",
                ("Toddler",),
                "good",
            ),
        )

        for title, description, age_categories, expected in cases:
            with self.subTest(title=title):
                event = model.Event(
                    title=title,
                    event_date=date(2026, 7, 24),
                    start_time=time(10, 0),
                    description=description,
                    link=f"https://example.test/{title}",
                    image_url="",
                    branch=model.BRANCHES["SWK"],
                    age_categories=age_categories,
                )
                self.assertEqual(
                    matching.classify_event(event, date(2025, 11, 7)),
                    expected,
                )

    def test_nonmatching_feed_category_still_rejects_generic_family_copy(
        self,
    ) -> None:
        event = model.Event(
            title="Family Art Workshop",
            event_date=date(2026, 7, 24),
            start_time=time(10, 0),
            description="Families can make art together.",
            link="https://example.test/family-art",
            image_url="",
            branch=model.BRANCHES["SWK"],
            age_categories=("School Age",),
        )

        self.assertEqual(
            matching.classify_event(event, date(2025, 11, 7)),
            "exclude",
        )

    def test_incidental_baby_references_do_not_override_publisher_age(self) -> None:
        base = model.Event(
            title="Nature Club",
            event_date=date(2026, 9, 17),
            start_time=time(15, 30),
            description="",
            link="https://example.test/nature-club",
            image_url="",
            branch=model.BRANCHES["PCI"],
            age_categories=("School Age",),
        )
        for description in (
            "Watch eggs hatch into baby chicks.",
            "Learn how animal babies develop.",
            "Watch infant gorillas with the nature club.",
            "Learn to care for baby chicks.",
            "Bring your baby chicks to the nature club.",
            "Learn about gorillas and their infants in the rainforest.",
            "Observe gorillas caring for their infants.",
            "Learn how animals care for babies.",
            "Meet animal babies and their parents.",
            "Stories about how animals care for babies.",
            "Make blankets for infants.",
            "Learn how to organize baby activities.",
            "Babysitting stories and an infantry exhibit.",
        ):
            with self.subTest(description=description):
                event = replace(base, description=description)
                fit = matching.classify_event(event, date(2025, 11, 17))
                self.assertEqual(fit, "exclude")
                for mode in model.FILTER_MODES:
                    self.assertFalse(matching.include_fit(fit, mode))
                self.assertEqual(
                    matching.classify_event(event, date(2018, 9, 17)), "best"
                )
                self.assertEqual(
                    matching.classify_event(
                        replace(event, age_categories=("Baby",)),
                        date(2025, 11, 17),
                    ),
                    "best",
                )

    def test_baby_audience_and_program_wording_remains_strong_evidence(self) -> None:
        base = model.Event(
            title="Community Program",
            event_date=date(2026, 9, 17),
            start_time=time(10),
            description="",
            link="https://example.test/community-program",
            image_url="",
            branch=model.BRANCHES["PCI"],
            age_categories=("School Age",),
        )
        cases = (
            ("Baby Storytime", "Stories and songs."),
            ("Baby Music", "Songs and fingerplays."),
            ("Read, Baby, Read", "Stories and songs."),
            ("Infant Playtime", "Sensory activities."),
            ("Baby & Toddler Storytime", "Stories and songs."),
            ("Infant/Toddler Storytime", "Stories and songs."),
            ("Baby and Me", "Stories and songs."),
            ("Lap-sit Storytime", "Stories and songs."),
            ("Community Program", "Stories for babies and caregivers."),
            ("Community Program", "Stories and songs for infants."),
            ("Community Program", "A program for infants."),
            ("Community Program", "A music program for babies and caregivers."),
            ("Community Program", "This program is intended for babies."),
            ("Community Program", "Designed for babies and their caregivers."),
            ("Community Program", "For babies and toddlers with caregivers."),
            ("Community Program", "Babies are welcome!"),
            ("Community Program", "Infants can attend."),
            ("Community Program", "Your baby can enjoy stories."),
            ("Community Program", "Infants and their caregivers can join us."),
            ("Community Program", "Parents with babies can join us."),
            ("Community Program", "Bring your baby to this program."),
            ("Community Program", "Join us with your infant."),
        )
        for title, description in cases:
            with self.subTest(title=title, description=description):
                event = replace(base, title=title, description=description)
                self.assertEqual(
                    matching.classify_event(event, date(2025, 11, 17)), "best"
                )

    def test_age_group_words_do_not_match_unrelated_substrings(self) -> None:
        base = model.Event(
            title="Family Crafts",
            event_date=date(2026, 9, 17),
            start_time=time(10),
            description="",
            link="https://example.test/family-crafts",
            image_url="",
            branch=model.BRANCHES["PCI"],
        )
        cases = (
            ("A babysitting story.", date(2025, 11, 17)),
            ("An infantry exhibit.", date(2025, 11, 17)),
            ("Work as a twosome.", date(2024, 9, 17)),
            ("Try fifteen crafts.", date(2012, 9, 17)),
            ("A novel about adulthood.", date(2025, 11, 17)),
        )
        for description, birth_date in cases:
            with self.subTest(description=description):
                event = replace(base, description=description)
                self.assertEqual(matching.classify_event(event, birth_date), "broad")

        audience_cases = (
            ("For toddlers.", date(2024, 9, 17)),
            ("For preschoolers.", date(2022, 9, 17)),
            ("For pre-school children.", date(2022, 9, 17)),
            ("For school-age children.", date(2018, 9, 17)),
            ("For school aged children.", date(2018, 9, 17)),
            ("For teens.", date(2012, 9, 17)),
            ("For teenagers.", date(2012, 9, 17)),
            ("For teenage children.", date(2012, 9, 17)),
        )
        for description, birth_date in audience_cases:
            with self.subTest(description=description):
                event = replace(base, description=description)
                self.assertEqual(matching.classify_event(event, birth_date), "best")

    def test_age_group_audiences_require_participation_context(self) -> None:
        base = model.Event(
            title="Community Program",
            event_date=date(2026, 9, 17),
            start_time=time(10),
            description="",
            link="https://example.test/community-program",
            image_url="",
            branch=model.BRANCHES["PCI"],
            age_categories=("Adult",),
        )
        cases = (
            ("toddler", "toddlers", date(2024, 9, 17), "School Age"),
            ("preschool", "preschoolers", date(2022, 9, 17), "Young Adult"),
            ("school-age", "school-age children", date(2018, 9, 17), "Toddler"),
            ("teen", "teenagers", date(2012, 9, 17), "Toddler"),
        )
        for adjective, group, birth, category in cases:
            base = replace(base, age_categories=(category,))
            for description in (
                f"For parents of {group}. Adults only.",
                f"For parents of babies and {group}. Adults only.",
                f"Discuss the needs of {group}.",
                f"This program is not for {group}.",
                f"Learn how to organize {adjective} activities.",
                f"This is not a {adjective} program.",
            ):
                with self.subTest(description=description):
                    event = replace(base, description=description)
                    self.assertEqual(matching.classify_event(event, birth), "exclude")
                    self.assertEqual(
                        matching.classify_event(
                            replace(event, age_categories=()), birth
                        ),
                        "exclude",
                    )
                    _, selected = digest.select_digest_events(
                        [event],
                        birth_date=birth,
                        filter_mode="Broad",
                        week_start=event.event_date,
                        week_end=event.event_date,
                    )
                    self.assertEqual(selected, [])
                    self.assertEqual(
                        calendar_data.build_calendar_items(
                            [event],
                            {
                                CONF_BIRTH_DATE: birth.isoformat(),
                                CONF_FILTER_MODE: "Broad",
                                CONF_CALENDAR_DURATION: 60,
                            },
                        ),
                        (),
                    )
            for title, description in (
                (f"{adjective.title()} Storytime", "Stories and songs."),
                (f"{adjective.title()} Games", "Play together."),
                (f"{adjective.title()} Games: Board Games", "Play together."),
                (f"{adjective.title()} Storytime - Fall Session", "Stories."),
                (f"{adjective.title()} Board Games", "Play together."),
                (f"{adjective.title()} Storytime with caregivers", "Stories."),
                ("Community Program", f"For {group}."),
                ("Community Program", f"Open to {group}."),
                ("Community Program", f"{group.title()} are welcome."),
            ):
                with self.subTest(title=title, description=description):
                    event = replace(base, title=title, description=description)
                    self.assertEqual(matching.classify_event(event, birth), "best")
                    _, selected = digest.select_digest_events(
                        [event],
                        birth_date=birth,
                        filter_mode="Strict",
                        week_start=event.event_date,
                        week_end=event.event_date,
                    )

                    self.assertEqual(selected, [event])
                    self.assertEqual(
                        len(
                            calendar_data.build_calendar_items(
                                [event],
                                {
                                    CONF_BIRTH_DATE: birth.isoformat(),
                                    CONF_FILTER_MODE: "Strict",
                                    CONF_CALENDAR_DURATION: 60,
                                },
                            )
                        ),
                        1,
                    )

            with self.subTest(title="Parent Workshop"):
                event = replace(
                    base, title=f"Parent Workshop: {adjective.title()} Activities"
                )
                self.assertEqual(matching.classify_event(event, birth), "exclude")
            for program in ("Activities", "Games"):
                for role in ("Parents", "Caregivers"):
                    with self.subTest(program=program, role=role):
                        event = replace(
                            base,
                            title=f"{adjective.title()} {program} for {role}",
                            description="Learn how to support your child.",
                        )
                        self.assertEqual(
                            matching.classify_event(event, birth), "exclude"
                        )
                        _, selected = digest.select_digest_events(
                            [event],
                            birth_date=birth,
                            filter_mode="Broad",
                            week_start=event.event_date,
                            week_end=event.event_date,
                        )
                        self.assertEqual(selected, [])
                        self.assertEqual(
                            calendar_data.build_calendar_items(
                                [event],
                                {
                                    CONF_BIRTH_DATE: birth.isoformat(),
                                    CONF_FILTER_MODE: "Broad",
                                    CONF_CALENDAR_DURATION: 60,
                                },
                            ),
                            (),
                        )

        toddler = replace(
            base,
            age_categories=("School Age",),
            description="For babies and toddlers with caregivers.",
        )
        self.assertEqual(matching.classify_event(toddler, date(2023, 5, 17)), "best")
        baby = replace(
            base,
            age_categories=("School Age",),
            title="Baby Activities for Parents",
            description="Learn how to support your child.",
        )
        baby_birth = date(2025, 11, 17)
        self.assertEqual(matching.classify_event(baby, baby_birth), "exclude")
        _, selected = digest.select_digest_events(
            [baby],
            birth_date=baby_birth,
            filter_mode="Broad",
            week_start=baby.event_date,
            week_end=baby.event_date,
        )
        self.assertEqual(selected, [])
        self.assertEqual(
            calendar_data.build_calendar_items(
                [baby],
                {
                    CONF_BIRTH_DATE: baby_birth.isoformat(),
                    CONF_FILTER_MODE: "Broad",
                    CONF_CALENDAR_DURATION: 60,
                },
            ),
            (),
        )
        cases = (
            ("For toddlers and preschoolers.", date(2021, 9, 17)),
            ("For preschoolers and school-age children.", date(2016, 9, 17)),
            ("For school-age children and teenagers.", date(2010, 9, 17)),
            ("For babies, toddlers, and preschoolers.", date(2021, 9, 17)),
            ("Bring your toddler.", date(2024, 9, 17)),
        )
        for description, birth in cases:
            with self.subTest(description=description):
                self.assertEqual(
                    matching.classify_event(
                        replace(
                            base, age_categories=("Adult",), description=description
                        ),
                        birth,
                    ),
                    "best",
                )

    def test_coordinated_and_family_program_titles_match_each_audience(self) -> None:
        base = model.Event(
            title="",
            event_date=date(2026, 9, 17),
            start_time=time(10),
            description="Stories and songs.",
            link="https://example.test/coordinated-program",
            image_url="",
            branch=model.BRANCHES["PCI"],
        )
        cases = (
            ("Toddler and Baby Storytime", date(2026, 1, 17), "School Age"),
            ("Family Baby Storytime", date(2025, 9, 17), "School Age"),
            ("Baby and Toddler Storytime", date(2023, 3, 17), "School Age"),
            ("Toddler and Preschool Storytime", date(2021, 9, 17), "Toddler"),
            ("Preschool and School-age Storytime", date(2016, 9, 17), "Toddler"),
            ("School-age and Teen Games", date(2012, 9, 17), "Toddler"),
        )
        for title, birth, category in cases:
            with self.subTest(title=title):
                event = replace(base, title=title, age_categories=(category,))
                self.assertEqual(matching.classify_event(event, birth), "best")
                _, selected = digest.select_digest_events(
                    [event],
                    birth_date=birth,
                    filter_mode="Strict",
                    week_start=event.event_date,
                    week_end=event.event_date,
                )
                self.assertEqual(selected, [event])
                config = {
                    CONF_BIRTH_DATE: birth.isoformat(),
                    CONF_FILTER_MODE: "Strict",
                    CONF_CALENDAR_DURATION: 60,
                }
                self.assertEqual(
                    len(calendar_data.build_calendar_items([event], config)), 1
                )
                parent_event = replace(event, title=f"{title} for Parents")
                self.assertEqual(
                    matching.classify_event(parent_event, birth), "exclude"
                )
                _, selected = digest.select_digest_events(
                    [parent_event],
                    birth_date=birth,
                    filter_mode="Broad",
                    week_start=event.event_date,
                    week_end=event.event_date,
                )
                self.assertEqual(selected, [])
                config[CONF_FILTER_MODE] = "Broad"
                self.assertEqual(
                    calendar_data.build_calendar_items([parent_event], config), ()
                )

    def test_merge_events_retains_richer_safe_source_fields(self) -> None:
        base = model.Event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="Stories for babies.",
            link="https://example.test/events/shared",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )
        richer = replace(
            base,
            description="Stories, songs, rhymes, and movement for babies.",
            description_html=(
                '<p class="event-description-paragraph"><strong>Stories</strong>, '
                "songs, rhymes, and movement for babies.</p>"
            ),
            image_url="https://libwww.freelibrary.org/assets/images/event.jpg",
            age_categories=("Toddler",),
            end_at=naive_datetime(2026, 7, 20, 11, 30),
            description_links=(
                model.DescriptionLink("Resource", "https://example.test/resource"),
            ),
            venue="Sister Cities Park",
            room="Storyhour Room",
        )

        merged = model.merge_events((base, richer))[0]

        self.assertEqual(merged.description, richer.description)
        self.assertEqual(merged.image_url, richer.image_url)
        self.assertEqual(merged.end_at, richer.end_at)
        self.assertEqual(merged.description_links, richer.description_links)
        self.assertEqual(merged.description_html, richer.description_html)
        self.assertEqual(merged.venue, richer.venue)
        self.assertEqual(merged.room, richer.room)

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=(base, richer),
            source_counts={"Parkway Central Library": 2},
        )
        self.assertEqual(payload["metadata"]["scanned_count"], 1)
        self.assertIn("Storyhour Room", payload["html"])
        self.assertIn(richer.image_url, payload["html"])

    def test_merge_events_is_stable_for_reordered_duplicate_sources(self) -> None:
        base = model.Event(
            title="Baby Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="A detailed published description for this event.",
            link="https://example.test/events/42",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )
        cancelled = replace(
            base,
            title="Baby Storytime - Cancelled",
            description="Cancelled.",
            age_categories=("Toddler",),
        )
        illustrated = replace(
            base,
            description="Flyer available.",
            image_url="https://libwww.freelibrary.org/images/storytime.png",
            age_categories=("Preschool",),
        )

        merged_results = {
            model.merge_events(order)[0]
            for order in permutations((base, cancelled, illustrated))
        }

        self.assertEqual(len(merged_results), 1)
        merged = merged_results.pop()
        self.assertEqual(merged.title, cancelled.title)
        self.assertFalse(model.event_is_active(merged))
        self.assertEqual(merged.description, base.description)
        self.assertEqual(merged.image_url, illustrated.image_url)
        self.assertEqual(
            merged.age_categories,
            ("Baby", "Toddler", "Preschool"),
        )
        for order in permutations((base, cancelled, illustrated)):
            weekly, selected = digest.select_digest_events(
                order,
                birth_date=date(2025, 10, 7),
                filter_mode="Recommended",
                week_start=date(2026, 7, 20),
                week_end=date(2026, 7, 26),
            )
            self.assertEqual(weekly, [])
            self.assertEqual(selected, [])

    def test_next_week_start_treats_monday_as_current_week(self) -> None:
        self.assertEqual(model.next_week_start(date(2026, 7, 20)), date(2026, 7, 20))
        self.assertEqual(model.next_week_start(date(2026, 7, 17)), date(2026, 7, 20))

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

    def test_parser_rejects_non_feed_xml_instead_of_reporting_an_empty_feed(
        self,
    ) -> None:
        for payload in (
            "<html><body>Publisher temporarily unavailable</body></html>",
            "<error>Publisher temporarily unavailable</error>",
            "<rss />",
            "<rss><wrapper><channel /></wrapper></rss>",
            "<rss><channel /><channel /></rss>",
        ):
            with (
                self.subTest(payload=payload),
                self.assertRaisesRegex(ValueError, "one feed channel"),
            ):
                model.parse_feed(payload, model.BRANCHES["SWK"], "Baby")

        self.assertEqual(
            model.parse_feed("<rss><channel /></rss>", model.BRANCHES["SWK"], "Baby"),
            ([], 0),
        )

    def test_parser_skips_one_malformed_item_without_losing_the_feed(self) -> None:
        items = [
            {
                "title": "Bad date",
                "description": "This row should be skipped.",
                "date": "not-a-date",
                "time": "10:00 A.M.",
                "branch": "Charles Santore Library",
                "link": "https://example.test/bad",
            },
            {
                "title": "07/22/26: Baby Music - Charles Santore Library",
                "description": "A music program for babies and caregivers.",
                "date": "07/22/26",
                "time": "10:30 A.M.",
                "branch": "Charles Santore Library",
                "link": "https://example.test/good",
            },
        ]

        events, source_count = model.parse_feed(
            rss(items), model.BRANCHES["SWK"], "Baby"
        )

        self.assertEqual(source_count, 2)
        self.assertEqual(
            [event.link for event in events], ["https://example.test/good"]
        )
        self.assertEqual(events[0].age_categories, ("Baby",))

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
        rows = [valid, oversized]

        events, source_count = model.parse_feed(
            rss(rows), model.BRANCHES["SWK"], "Baby"
        )

        self.assertEqual(source_count, len(rows))
        self.assertEqual(
            [event.link for event in events], ["https://example.test/good"]
        )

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

    def test_parser_keeps_trusted_publisher_dotfile_image_names(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": "An inclusive storytime where all children can take part.",
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://example.test/events/171403",
            "image_url": (
                "https://libwww.freelibrary.org/assets/images/calendar/"
                "events/2026\\11\\.jpg"
            ),
        }

        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        self.assertEqual(
            events[0].image_url,
            "https://libwww.freelibrary.org/assets/images/calendar/events/2026/11/.jpg",
        )

        item["image_url"] = (
            "https://libwww.freelibrary.org/assets/images/calendar/"
            "events/2026/11/171403.jpg"
        )
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )
        self.assertEqual(events[0].image_url, item["image_url"])

        item["image_url"] = ""
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )
        self.assertEqual(events[0].image_url, "")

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
        description, links = model._description_data(
            raw_description,
            "",
        )
        description_html = model._description_render_html(raw_description, "")

        self.assertEqual(
            description,
            (
                "First important paragraph.\n\n"
                "Second gentle paragraph with a guide.\n\n"
                "One useful detail\n\nAnother detail\n\nunsafe link"
            ),
        )
        self.assertEqual(
            links,
            (model.DescriptionLink("a guide", "https://example.test/guide"),),
        )

        event = model.Event(
            title="Family Storytime with AAC",
            event_date=date(2026, 7, 25),
            start_time=time(11),
            description=description,
            link="https://libwww.freelibrary.org/calendar/event/171403",
            image_url=(
                "https://libwww.freelibrary.org/assets/images/calendar/"
                "events/2026/11/.jpg"
            ),
            branch=model.BRANCHES["SWK"],
            age_categories=("Baby", "Toddler", "Preschool"),
            description_links=links,
            description_html=description_html,
        )
        card = email_render.render_event_card(event, duration_minutes=60)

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

    def test_rich_description_strips_trailer_and_balances_malformed_markup(
        self,
    ) -> None:
        trailer = "07/25/26, 11:00 A.M. - Charles Santore Library"
        rendered = model._description_render_html(
            f"<p><strong>Bold <em>nested</p><p>{trailer}</p>",
            trailer,
        )

        self.assertIn("<strong>Bold <em>nested</em></strong>", rendered)
        self.assertNotIn(trailer, rendered)
        self.assertEqual(rendered.count('class="event-description-paragraph"'), 1)

    def test_event_chips_show_all_useful_source_backed_context(self) -> None:
        event = model.Event(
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

        card = email_render.render_event_card(event, duration_minutes=60)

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
        self.assertEqual(
            len(email_render.event_chip_specs(event)), email_render.MAX_EVENT_CHIPS
        )
        self.assertNotIn(">Crafts</span>", card)
        for generic_label in ("Family Programs", "Storytimes", "Children", "Family"):
            self.assertNotIn(f">{generic_label}</span>", card)
        self.assertLess(
            card.index(">Registration required</span>"),
            card.index("Join our AAC storytime"),
        )

        topic_card = email_render.render_event_card(
            replace(
                event,
                title="Inclusive program",
                description="An AAC storytime with live music.",
            ),
            duration_minutes=60,
        )
        for label in ("AAC", "Storytime", "Music"):
            self.assertIn(f">{label}</span>", topic_card)

        no_registration_event = replace(
            event,
            description="This outdoor AAC program requires no registration.",
        )
        self.assertNotIn(
            "Registration required",
            email_render.render_event_card(no_registration_event, duration_minutes=60),
        )

        title_repeats = replace(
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

        broad_published_audience = replace(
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

        incidental_music = replace(
            event,
            title="Baby and Toddler Playtime",
            description="Play with toys while listening to music.",
        )
        self.assertNotIn(
            "Music",
            {label for _kind, label in email_render.event_chip_specs(incidental_music)},
        )

    def test_parser_rejects_non_http_event_and_image_urls(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": "An inclusive storytime where all children can take part.",
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "javascript:alert(1)",
            "image_url": "data:image/svg+xml,unsafe",
        }

        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        self.assertEqual(events[0].link, "")
        self.assertEqual(events[0].image_url, "")

        payload = rss([item]).replace(
            "<guid>javascript:alert(1)</guid>",
            "<guid>https://example.test/fallback-event</guid>",
        )
        events, _source_count = model.parse_feed(
            payload, model.BRANCHES["SWK"], "Toddler"
        )
        self.assertEqual(events[0].link, "https://example.test/fallback-event")

    def test_parser_rejects_malformed_or_credentialed_urls_without_losing_item(
        self,
    ) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": (
                'Read the <a href="https://user:pass@example.test/guide">guide</a>.'
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "http://[::1",
            "image_url": "http://[::1",
        }

        events, source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        self.assertEqual(source_count, 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].link, "")
        self.assertEqual(events[0].image_url, "")
        self.assertEqual(events[0].description_links, ())

        item["link"] = "https://example.test/" + ("x" * model.MAX_URL_LENGTH)
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )
        self.assertEqual(events[0].link, "")

    def test_parser_does_not_auto_load_images_from_untrusted_hosts(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": "An inclusive storytime for children and caregivers.",
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://libwww.freelibrary.org/calendar/event/171403",
            "image_url": "https://tracking.example.test/open.gif",
        }

        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        self.assertEqual(events[0].image_url, "")

        item["image_url"] = (
            "http://libwww.freelibrary.org/assets/images/calendar/events/171403.jpg"
        )
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )
        self.assertEqual(events[0].image_url, "")

        for unsafe_port in ("8443", "invalid", "65536"):
            with self.subTest(port=unsafe_port):
                item["image_url"] = (
                    "https://libwww.freelibrary.org:"
                    f"{unsafe_port}/assets/images/calendar/events/171403.jpg"
                )
                events, _source_count = model.parse_feed(
                    rss([item]), model.BRANCHES["SWK"], "Toddler"
                )
                self.assertEqual(events[0].image_url, "")

        default_port_url = (
            "https://libwww.freelibrary.org:443/"
            "assets/images/calendar/events/171403.jpg"
        )
        item["image_url"] = default_port_url
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )
        self.assertEqual(events[0].image_url, default_port_url)

    def test_parser_resolves_safe_relative_source_urls(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": 'Read the <a href="/programs/literacy">literacy guide</a>.',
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
        self.assertEqual(
            events[0].description_links[0].url,
            "https://libwww.freelibrary.org/programs/literacy",
        )
        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["SWK"]],
            reference_date=date(2026, 7, 18),
            events=events,
            source_counts={"Charles Santore Library": 1},
        )
        self.assertIn(
            f"Event details: {model.BRANCHES['SWK'].calendar_url}",
            payload["message"],
        )

    def test_parser_ignores_anchors_without_a_destination(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": (
                'Read the <a href="/programs/literacy">guide</a>. <a>Register</a> '
                '<a href="">Empty</a> <a href="#">Top</a> <a href="#x">Anchor</a> '
                '<a href="?">Query</a>'
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "",
            "image_url": "",
        }

        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        self.assertEqual(len(events[0].description_links), 1)
        self.assertNotIn(">Register</a>", events[0].description_html)
        for label in ("Empty", "Top", "Anchor", "Query"):
            self.assertNotIn(f">{label}</a>", events[0].description_html)

    def test_explicit_minimum_age_is_not_read_as_a_maximum(self) -> None:
        event = model.Event(
            title="Chess Club",
            event_date=date(2026, 7, 25),
            start_time=time(10, 30),
            description="No children under 12 years old.",
            link="https://example.test/events/minimum-age",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("School Age",),
        )

        self.assertEqual(
            matching.classify_event(event, date(2016, 7, 25)),
            "exclude",
        )

    def test_supervised_minimum_age_phrases_keep_the_maximum_reading(self) -> None:
        for description in (
            "No children under 5 without an adult.",
            "No children under 5 unattended.",
            "No children under 5 years old alone.",
        ):
            with self.subTest(description=description):
                event = model.Event(
                    title="Story Time",
                    event_date=date(2026, 7, 25),
                    start_time=time(10, 30),
                    description=description,
                    link="https://example.test/events/supervised",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Toddler",),
                )
                self.assertEqual(
                    matching.classify_event(event, date(2024, 7, 25)), "best"
                )

    def test_no_one_or_infants_under_age_is_a_minimum(self) -> None:
        for description in (
            "No one under age 12.",
            "No infants under 6 months.",
        ):
            with self.subTest(description=description):
                event = model.Event(
                    title="Class",
                    event_date=date(2026, 7, 25),
                    start_time=time(10, 30),
                    description=description,
                    link="https://example.test/events/minimum",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("School Age",),
                )
                self.assertEqual(
                    matching.classify_event(event, date(2026, 5, 25)), "exclude"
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
        self.assertIn("<strong>Learn about</strong>", event.description_html)
        self.assertEqual(
            event.description_links,
            (
                model.DescriptionLink(
                    "Augmentative and Alternative Communication (AAC)",
                    "https://www.asha.org/public/speech/disorders/aac/",
                ),
            ),
        )
        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["SWK"]],
            reference_date=date(2026, 7, 18),
            events=events,
            source_counts={"Charles Santore Library": 1},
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
            with self.subTest(title=title):
                event = model.Event(
                    title=title,
                    event_date=date(2026, 7, 22),
                    start_time=time(10, 30),
                    description=description,
                    link="https://example.test/event",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                    venue=model.explicit_venue(title, description),
                )
                self.assertEqual(event.venue, expected)
                self.assertEqual(email_render.event_location_name(event), expected)
                self.assertEqual(
                    email_render.event_calendar_location(event),
                    f"{expected}, Philadelphia, PA",
                )
                calendar_query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        email_render.google_calendar_url(event, 60)
                    ).query
                )
                self.assertEqual(
                    calendar_query["location"], [f"{expected}, Philadelphia, PA"]
                )
                self.assertEqual(
                    email_render.event_location_summary(event),
                    f"{expected} {email_render.MIDDLE_DOT} Hosted by Parkway Central Library",
                )
                card = email_render.render_event_card(event, duration_minutes=60)
                self.assertIn(
                    '<span aria-hidden="true">&#128205;</span>&nbsp;'
                    '<a class="event-location-link"',
                    card,
                )
                self.assertIn(f">{expected}</a>", card)
                self.assertIn("Hosted by Parkway Central Library", card)
                compact_card = email_render.render_event_card(
                    event, duration_minutes=60, compact=True
                )
                self.assertIn(
                    '<span aria-hidden="true">&#128205;</span>&nbsp;'
                    '<a class="event-location-link"',
                    compact_card,
                )
                self.assertIn(f">{expected}</a>", compact_card)
                self.assertIn("Hosted by Parkway Central Library", compact_card)
                self.assertIn(
                    urllib.parse.quote_plus(expected),
                    email_render.event_directions_url(event),
                )
                self.assertNotIn(
                    urllib.parse.quote_plus(model.BRANCHES["CEN"].name),
                    email_render.event_directions_url(event),
                )

        self.assertEqual(
            model.explicit_venue(
                "Storytime in the park", "Join us in the park for stories."
            ),
            "",
        )
        self.assertEqual(
            model.explicit_venue("Storytime at The Park", "Join us in The Park."),
            "",
        )
        for title, description in (
            ("Storytime in The Park", "Let's meet at the park."),
            ("Storytime in Our Garden", "Let\u2019s meet at our garden."),
            ("Storytime in Spanish at The Park", "Stories and songs."),
            ("Storytime in English in the park", "Stories and songs."),
            ("Storytime in a playground", "Let's meet at A Playground."),
            ("Storytime in the library", "Stories in the Children's Room."),
        ):
            with self.subTest(title=title, description=description):
                self.assertEqual(model.explicit_venue(title, description), "")

    def test_conditional_weather_location_suppresses_a_fixed_destination(self) -> None:
        description = (
            "Cooler weather? We'll have storytime in the auditorium on the ground "
            "floor! Warmer weather? We'll be in Bluebird Park across the street."
        )
        event = model.Event(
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
        self.assertEqual(
            email_render.event_location_name(event), "Location depends on weather"
        )
        self.assertEqual(email_render.event_calendar_location(event), location)
        self.assertEqual(email_render.event_directions_url(event), "")
        self.assertIn(
            "Hosted by Parkway Central Library",
            email_render.event_location_summary(event),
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

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["CEN"],),
            reference_date=date(2026, 7, 19),
            events=[event],
            source_counts={"CEN": 1},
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
                event = model.Event(
                    title="Community gathering",
                    event_date=date(2026, 7, 20),
                    start_time=time(10),
                    description="Stories and songs. " * 200 + tail,
                    link="https://example.test/long-description",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                    age_categories=("Baby",),
                )
                displayed = digest._display_event(event)
                self.assertTrue(displayed.description_truncated)
                self.assertNotIn(tail, displayed.description)
                self.assertEqual(
                    model.event_identity(displayed), model.event_identity(event)
                )
                for compact in (False, True):
                    card = email_render.render_event_card(
                        displayed, duration_minutes=60, compact=compact
                    )
                    self.assertIn(expected, card)
                response = digest.build_digest(
                    child_name="Example",
                    birth_date=date(2025, 11, 15),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(event.branch,),
                    reference_date=date(2026, 7, 19),
                    events=(event,),
                    source_counts={event.branch.name: 1},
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
                event = model.Event(
                    title="Community gathering",
                    event_date=date(2026, 7, 20),
                    start_time=time(10),
                    description=beginning + "Stories and songs. " * 200 + ending,
                    link="https://example.test/qualified-description",
                    image_url="",
                    branch=model.BRANCHES["CEN"],
                )
                displayed = digest._display_event(event)
                self.assertTrue(displayed.description_truncated)
                self.assertNotIn(ending, displayed.description)
                self.assertEqual(displayed.display_highlights, ())
                for compact in (False, True):
                    card = email_render.render_event_card(
                        displayed, duration_minutes=60, compact=compact
                    )
                    self.assertNotIn('class="event-highlights"', card)

    def test_weather_location_note_survives_email_description_excerpt(self) -> None:
        event = model.Event(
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
        displayed = digest._display_event(event)
        self.assertFalse(event.weather_location_conditional)
        self.assertTrue(displayed.description_truncated)
        self.assertNotIn("weather", displayed.description)
        self.assertEqual(
            email_render.event_location_note(displayed),
            email_render.event_location_note(event),
        )
        self.assertEqual(model.event_identity(displayed), model.event_identity(event))
        self.assertEqual(email_render.event_directions_url(displayed), "")
        self.assertNotIn(
            "Weather affects location",
            {label for _kind, label in email_render.event_chip_specs(displayed)},
        )
        for compact in (False, True):
            with self.subTest(compact=compact):
                rendered = email_render.render_event_card(
                    displayed, duration_minutes=60, compact=compact
                )
                self.assertIn("Location depends on weather", rendered)
                self.assertNotIn("https://www.google.com/maps/search/", rendered)
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(
                        email_render.google_calendar_url(displayed, 60, compact=compact)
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
        base = model.Event(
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
                event = replace(base, description=description)
                self.assertTrue(email_render.event_location_note(event))
                self.assertEqual(email_render.event_directions_url(event), "")
                self.assertEqual(
                    email_render.event_calendar_location(event),
                    "Location depends on weather; check the official listing",
                )
                self.assertNotIn(
                    "Weather affects location",
                    {label for _kind, label in email_render.event_chip_specs(event)},
                )
                self.assertNotIn(
                    "Weather dependent",
                    {label for _kind, label in email_render.event_chip_specs(event)},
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
                event = replace(base, description=description)
                self.assertEqual(email_render.event_location_note(event), "")
                self.assertEqual(
                    email_render.event_calendar_location(event),
                    "Bluebird Park, Philadelphia, PA",
                )
                self.assertTrue(email_render.event_directions_url(event))
                self.assertNotIn(
                    "Weather affects location",
                    {label for _kind, label in email_render.event_chip_specs(event)},
                )

    def test_age_on_event_date(self) -> None:
        self.assertEqual(model.age_on(date(2025, 1, 15), date(2026, 7, 24)), (1, 6, 9))
        self.assertEqual(
            model.format_age(date(2025, 1, 15), date(2026, 7, 24)),
            "18 months",
        )

    def test_age_display_uses_conversational_units(self) -> None:
        self.assertEqual(
            model.format_age(date(2026, 7, 1), date(2026, 7, 18)), "2 weeks"
        )
        self.assertEqual(
            model.format_age(date(2026, 5, 18), date(2026, 7, 18)), "2 months"
        )
        self.assertEqual(
            model.format_age(date(2026, 1, 15), date(2026, 7, 18)), "6 months"
        )
        self.assertEqual(
            model.format_age(date(2024, 1, 15), date(2026, 7, 18)), "2½ years"
        )
        self.assertEqual(
            model.format_age(date(2023, 9, 15), date(2026, 7, 18)), "2 years"
        )
        self.assertEqual(
            model.format_age(date(2021, 1, 15), date(2026, 7, 18)), "5 years"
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
        self.assertEqual(
            model.explicit_end_at(
                date(2026, 7, 20),
                time(10, 30),
                "Storytime runs from 10:30 a.m. to 11:30 a.m.",
            ),
            naive_datetime(2026, 7, 20, 11, 30),
        )
        self.assertIsNone(
            model.explicit_end_at(
                date(2026, 7, 20),
                time(10, 30),
                "Playtime runs from 12:00 p.m. to 1:00 p.m.",
            )
        )
        self.assertEqual(
            model.explicit_end_at(
                date(2026, 7, 20),
                time(11, 30),
                "The program runs from 11:30 to 1:00 p.m.",
            ),
            naive_datetime(2026, 7, 20, 13, 0),
        )
        self.assertEqual(
            model.explicit_end_at(
                date(2026, 7, 20),
                time(10, 30),
                "Each 90-minute class is free.",
            ),
            naive_datetime(2026, 7, 20, 12, 0),
        )
        self.assertIsNone(
            model.explicit_end_at(
                date(2026, 7, 20),
                time(10, 30),
                "The event includes a 10-minute welcome and open-ended playtime.",
            )
        )

    def test_description_link_replaces_its_published_occurrence(self) -> None:
        item = {
            "title": "07/25/26: Family Storytime - Charles Santore Library",
            "description": (
                "The literacy guide is useful. Read the "
                '<a href="https://example.test/guide">literacy guide</a>.'
            ),
            "date": "07/25/26",
            "time": "11:00 A.M.",
            "branch": "Charles Santore Library",
            "link": "https://example.test/event",
        }
        events, _source_count = model.parse_feed(
            rss([item]), model.BRANCHES["SWK"], "Toddler"
        )

        rendered = email_render._description_html(events[0])

        self.assertTrue(rendered.startswith("The literacy guide is useful."))
        self.assertEqual(rendered.count("<a "), 1)
        self.assertIn(">literacy guide</a>.", rendered)

    def test_explicit_age_range_overrides_all_ages_wording(self) -> None:
        event = model.Event(
            title="Writing Workshop",
            event_date=date(2026, 7, 21),
            start_time=time(13, 0),
            description="Perfect for aspiring writers ages 8 to 12. Anyone is welcome.",
            link="https://example.test/1",
            image_url="",
            branch=model.BRANCHES["IND"],
        )
        self.assertEqual(matching.classify_event(event, date(2025, 1, 15)), "exclude")

    def test_explicit_age_ranges_support_newborn_and_mixed_units(self) -> None:
        cases = (
            ("Children from newborn through age 5 are welcome.", "best"),
            ("Designed for children ages 6 months to 3 years.", "best"),
            ("Designed for children ages 2 years to 5 years.", "exclude"),
        )
        for description, expected in cases:
            with self.subTest(description=description):
                event = model.Event(
                    title="Family Program",
                    event_date=date(2026, 7, 21),
                    start_time=time(13, 0),
                    description=description,
                    link="https://example.test/age-range",
                    image_url="",
                    branch=model.BRANCHES["IND"],
                    age_categories=("School Age",),
                )
                self.assertEqual(
                    matching.classify_event(event, date(2025, 11, 7)), expected
                )

    def test_explicit_alternative_age_ranges_preserve_each_audience(self) -> None:
        event = model.Event(
            title="Library program",
            event_date=date(2026, 7, 21),
            start_time=time(13),
            description="",
            link="https://example.test/alternative-age-ranges",
            image_url="",
            branch=model.BRANCHES["IND"],
            age_categories=("School Age",),
        )
        for description in (
            "For ages 3 to 5 or ages 6 to 8.",
            "For ages 6 to 8 or ages 3 to 5.",
            "Children ages 3 to 5 or children aged 6 to 8 are welcome.",
            "For children 3 to 5 years or children 6 to 8 years old.",
            "For children 3 to 5 years old or children 6 to 8 years old.",
            "For ages 6 to 8 years old or ages 3 to 5 years old.",
            "Children ages 3 to 5 or ages 6 to 8 can participate.",
        ):
            for age, expected in (
                (3, "best"),
                (5, "best"),
                (7, "best"),
                (9, "exclude"),
            ):
                with self.subTest(description=description, age=age):
                    candidate = replace(event, description=description)
                    birth_date = date(2026 - age, 7, 21)
                    self.assertEqual(
                        matching.classify_event(candidate, birth_date), expected
                    )
                    self.assertEqual(
                        bool(
                            matching.matching_events(
                                [candidate],
                                birth_date,
                                "Recommended",
                                candidate.event_date,
                                candidate.event_date,
                            )
                        ),
                        expected == "best",
                    )

        for description, age_months, expected in (
            ("For ages 3 to 5 or ages 9 to 11.", 7 * 12, "exclude"),
            (
                "For ages 3 to 5 or ages 9 to 11 or ages 14 to 16.",
                15 * 12,
                "best",
            ),
            (
                "For ages 3 to 5 years old or ages 9 to 11 years old or ages 14 to 16 years old.",
                15 * 12,
                "best",
            ),
            ("For ages 6 to 12 months or ages 2 to 3 years.", 30, "best"),
            ("For ages 2 to 3 years or ages 6 to 12 months.", 10, "best"),
        ):
            with self.subTest(description=description, age_months=age_months):
                self.assertEqual(
                    matching._explicit_age_fit(description, age_months), expected
                )

    def test_alternative_age_ranges_do_not_combine_roles_or_sessions(self) -> None:
        for description, age_months in (
            ("For ages 3 to 5. Another program welcomes ages 6 to 8.", 7 * 12),
            ("For ages 3 to 5\nor ages 6 to 8.", 7 * 12),
            ("For ages 3 to 5; or ages 6 to 8 in a separate session.", 7 * 12),
            (
                "For ages 3 to 5 in the morning or ages 6 to 8 in the afternoon.",
                7 * 12,
            ),
            ("For ages 3 to 5 or ages 6 to 8 at 2 p.m.", 7 * 12),
            ("For ages 3 to 5 or ages 6 to 8 for the afternoon session.", 7 * 12),
            ("For ages 3 to 5 or caregivers ages 18 to 65.", 40 * 12),
            ("For ages 3 to 5 or ages 18 to 65 for caregivers.", 40 * 12),
            (
                "For ages 3 to 5 or ages 18 to 65 are welcome for caregiving.",
                40 * 12,
            ),
            ("For ages 3 to 5 with caregivers ages 18 to 65.", 40 * 12),
            ("For ages 3 to 5, ages 6 to 8 attend another session.", 7 * 12),
            ("For ages 3 to 5 or children 1 to 2 p.m.", 18),
        ):
            with self.subTest(description=description, age_months=age_months):
                self.assertEqual(
                    matching._explicit_age_fit(description, age_months), "exclude"
                )

    def test_published_children_age_ranges_override_category_matches(self) -> None:
        event = model.Event(
            title="Toddler and Preschooler Storytime",
            event_date=date(2026, 9, 10),
            start_time=time(10),
            description="",
            link="https://example.test/children-age-range",
            image_url="",
            branch=model.BRANCHES["SWK"],
            age_categories=("Preschool", "Toddler"),
        )
        cases = (
            (
                "Intended for children 18 months to 5 years old.",
                ((date(2025, 11, 1), "exclude"), (date(2025, 3, 10), "best")),
            ),
            (
                "This program is intended for children aged 0-5.",
                ((date(2026, 1, 1), "best"), (date(2020, 9, 10), "exclude")),
            ),
            (
                "For children ages 18 months through 5 years.",
                ((date(2025, 11, 1), "exclude"), (date(2025, 3, 10), "best")),
            ),
        )
        for description, profiles in cases:
            for birth_date, expected in profiles:
                with self.subTest(description=description, birth_date=birth_date):
                    candidate = replace(event, description=description)
                    self.assertEqual(
                        matching.classify_event(candidate, birth_date), expected
                    )
                    self.assertEqual(
                        bool(
                            matching.matching_events(
                                [candidate],
                                birth_date,
                                "Recommended",
                                candidate.event_date,
                                candidate.event_date,
                            )
                        ),
                        expected == "best",
                    )

    def test_children_number_ranges_require_age_words_or_units(self) -> None:
        self.assertIsNone(
            matching._explicit_age_fit("We welcome children 1 to 2 p.m.", 18)
        )
        self.assertEqual(
            matching._explicit_age_fit(
                "We welcome children 1 to 2 p.m. Intended for children 3 to 5 years.",
                18,
            ),
            "exclude",
        )

    def test_broad_upper_age_limit_is_not_a_recommended_toddler_match(self) -> None:
        event = model.Event(
            title="Chess Club for Kids",
            event_date=date(2026, 7, 20),
            start_time=time(16, 0),
            description="Kids 12 and under are welcome to play and learn.",
            link="https://example.test/chess",
            image_url="",
            branch=model.BRANCHES["CEN"],
        )
        fit = matching.classify_event(event, date(2025, 1, 15))
        self.assertEqual(fit, "broad")
        self.assertFalse(matching.include_fit(fit, "Recommended"))

        event = replace(
            event,
            title="Baby Storytime",
            description="Intended for ages 2 and under and their caregivers.",
        )
        self.assertEqual(matching.classify_event(event, date(2025, 1, 15)), "best")

    def test_and_under_requires_age_evidence(self) -> None:
        event = model.Event(
            title="Library program",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="",
            link="",
            image_url="",
            branch=model.BRANCHES["CEN"],
        )
        birth = date(2022, 9, 15)
        for description in (
            "Snacks valued at $20 and under.",
            "Limited to 10 and under tables.",
            "Bring 5 and under items to swap.",
        ):
            with self.subTest(description=description):
                self.assertNotEqual(
                    matching.classify_event(
                        replace(event, description=description), birth
                    ),
                    "best",
                )

    def test_and_under_age_evidence_survives_preceding_quantities(self) -> None:
        event = model.Event(
            title="Library program",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="",
            link="https://example.test/age-evidence",
            image_url="",
            branch=model.BRANCHES["CEN"],
        )
        birth = date(2022, 9, 15)
        for prefix in (
            "Snacks valued at $20 and under.",
            "Limited to 10 and under tables.",
            "Bring 5 and under items to swap.",
        ):
            for age_text, expected, category in (
                ("For ages 2 and under.", "exclude", "Preschool"),
                ("For ages 5 and under.", "best", "School Age"),
                ("For 24 months and under.", "exclude", "Preschool"),
                ("For 60 months and under.", "best", "School Age"),
            ):
                for mode in model.FILTER_MODES:
                    with self.subTest(prefix=prefix, age_text=age_text, mode=mode):
                        candidate = replace(
                            event,
                            description=f"{prefix} {age_text}",
                            age_categories=(category,),
                        )
                        self.assertEqual(
                            matching.classify_event(candidate, birth), expected
                        )
                        weekly, selected = digest.select_digest_events(
                            [candidate],
                            birth_date=birth,
                            filter_mode=mode,
                            week_start=candidate.event_date,
                            week_end=candidate.event_date,
                        )
                        self.assertEqual(weekly, [candidate])
                        self.assertEqual(
                            selected, [candidate] if expected == "best" else []
                        )

        self.assertEqual(
            matching._explicit_age_fit(
                "For ages 8 to 12. Snacks $20 and under. For ages 5 and under.",
                46,
            ),
            "exclude",
        )

    def test_age_matching_requires_age_evidence_and_bounds_source_numbers(self) -> None:
        event = model.Event(
            title="Library program",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="",
            link="",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )
        for description in (
            "Finish a craft in under 1 hour.",
            "Ages " + "9" * 5000 + " to 12.",
            "For children from birth through " + "9" * 5000 + " years.",
            "Under " + "9" * 5000 + " years.",
        ):
            with self.subTest(description=description[:60]):
                self.assertEqual(
                    matching.classify_event(
                        replace(event, description=description),
                        date(2025, 1, 15),
                    ),
                    "best",
                )
        for description in (
            "Children under 1 are welcome.",
            "For people under age 1.",
            "For under 12 months.",
            "Finish in under 1 hour. Children under 1 are welcome.",
        ):
            with self.subTest(description=description):
                self.assertEqual(
                    matching.classify_event(
                        replace(event, description=description),
                        date(2025, 1, 15),
                    ),
                    "exclude",
                )

    def test_recommended_matching_is_deterministic(self) -> None:
        cases = [
            ("Baby Storytime", "For babies and toddlers with caregivers.", "best"),
            (
                "Crafternoon",
                "Kids of all ages are welcome, including the littlest littles.",
                "good",
            ),
            ("Playgroup", "Toys are available for a range of ages.", "possible"),
            ("Chair Yoga", "Suitable for all levels and ages.", "exclude"),
        ]
        for title, description, expected in cases:
            with self.subTest(title=title):
                event = model.Event(
                    title=title,
                    event_date=date(2026, 7, 24),
                    start_time=time(10, 0),
                    description=description,
                    link=f"https://example.test/{title}",
                    image_url="",
                    branch=model.BRANCHES["SWK"],
                )
                self.assertEqual(
                    matching.classify_event(event, date(2025, 1, 15)),
                    expected,
                )

    def test_inactive_events_are_not_returned(self) -> None:
        event = model.Event(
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
        self.assertEqual(
            matching.matching_events(
                [event],
                date(2025, 11, 7),
                "Recommended",
                date(2026, 7, 20),
                date(2026, 7, 26),
            ),
            [],
        )

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=[event],
            source_counts={"Parkway Central Library": 1},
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
        source_counts = {}
        for code, items in fixture_items.items():
            parsed, source_counts[code] = model.parse_feed(
                rss(items), model.BRANCHES[code]
            )
            events.extend(parsed)

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=list(model.BRANCHES.values()),
            reference_date=date(2026, 7, 17),
            events=events,
            source_counts=source_counts,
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
        self.assertNotIn(">Other calendars</a>", payload["html"])
        self.assertIn('class="email-button"', payload["html"])
        self.assertNotRegex(
            payload["html"],
            r"line-height:\d+(?:\.\d+)?(?=[;\"'])",
        )
        self.assertIn("mso-hide:all", payload["html"])
        self.assertIn("opacity:0", payload["html"])
        self.assertIn('class="event-day-heading"', payload["html"])
        self.assertIn('class="event-day-spacer"', payload["html"])
        self.assertNotIn('<div style="margin:0 0 24px">', payload["html"])
        self.assertIn(
            "No end time was found in the fetched data for these events. Their Google Calendar links use a 60-minute fallback duration; check the listing before saving.",
            payload["html"],
        )
        self.assertIn(
            "Wednesday–Friday from 4 libraries, with directions and calendar links.",  # noqa: RUF001
            payload["html"],
        )
        self.assertNotIn("4 age-matched library activities for Avery", payload["html"])
        self.assertIn(
            "4 activities selected for Avery across 4 libraries.",
            payload["html"],
        )
        self.assertNotIn("Listed for:", payload["html"])
        self.assertNotIn("Listed for:", payload["message"])
        self.assertNotIn("who is 18 months old", payload["html"])
        self.assertNotIn("Avery will be", payload["html"])
        self.assertNotIn("No registration information listed", payload["html"])
        self.assertNotIn("No cost information listed", payload["html"])
        self.assertNotIn("Not listed by the library", payload["html"])
        self.assertNotIn("18 South 7th Street", payload["html"])
        self.assertNotIn("215-685-1633", payload["html"])
        self.assertIn(
            'href="https://example.test/events/1003"',
            payload["html"],
        )
        self.assertIn(
            "https://www.google.com/maps/search/?api=1&amp;query=Independence+Library",
            payload["html"],
        )
        self.assertNotIn('href="tel:', payload["html"])
        self.assertNotIn("1905 Locust Street", payload["html"])
        self.assertNotIn(">Directions</a>", payload["html"])
        self.assertNotIn(">Event details</a>", payload["html"])
        self.assertNotIn("Prepared automatically by Home Assistant", payload["html"])
        self.assertEqual(payload["metadata"]["scanned_count"], 5)
        self.assertIn("<h2", payload["html"])
        self.assertIn("<h3", payload["html"])
        self.assertEqual(payload["html"].count("Wednesday, July 22"), 1)
        self.assertEqual(payload["message"].count("WEDNESDAY, JULY 22"), 1)
        self.assertIn("text-decoration:underline", payload["html"])
        self.assertIn("@media only screen and (max-width:620px)", payload["html"])
        self.assertIn(
            ".event-poster-image-cell img "
            "{width:100%!important;max-width:100%!important;"
            "height:auto!important;margin:0 auto!important}",
            payload["html"],
        )
        self.assertIn("@media only screen and (max-width:390px)", payload["html"])
        self.assertNotIn(".event-image-cell", payload["html"])
        self.assertIn(
            'class="event-location-link" href=',
            payload["html"],
        )
        self.assertIn(
            '<span aria-hidden="true">&#128205;</span>&nbsp;'
            '<a class="event-location-link"',
            payload["html"],
        )
        self.assertNotRegex(
            payload["html"],
            r'class="event-location-link"[^>]*><span aria-hidden="true">',
        )
        self.assertIn('class="branch-calendar-table"', payload["html"])
        self.assertEqual(payload["html"].count('class="branch-calendar-cell"'), 4)
        self.assertEqual(payload["html"].count('class="branch-calendar-link"'), 4)
        self.assertIn('class="email-button-cell"', payload["html"])
        self.assertIn('class="email-button-link"', payload["html"])
        self.assertIn(
            ".branch-calendar-cell {display:block!important;width:auto!important}",
            payload["html"],
        )
        self.assertIn("html,body {color-scheme:only light}", payload["html"])
        self.assertNotIn("color-scheme:light only", payload["html"])
        self.assertIn("Official branch calendars:", payload["html"])
        self.assertNotIn("See every published event:", payload["html"])

    def test_branch_distance_prioritization_never_renders_distance_copy(self) -> None:
        branch_event = model.Event(
            title="Baby Storytime",
            event_date=date(2026, 7, 22),
            start_time=time(10, 30),
            description="Stories for babies.",
            link="https://example.test/events/branch",
            image_url="",
            branch=model.BRANCHES["SWK"],
            age_categories=("Baby",),
        )
        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"],),
            reference_date=date(2026, 7, 19),
            events=[branch_event],
            source_counts={"SWK": 1},
            distance_by_branch_code={"SWK": 1_609.344},
        )

        self.assertNotRegex(payload["html"], r"(?:~|&lt;)?\d+(?:\.\d+)?\s*mi\b")
        self.assertNotIn("distance", payload["html"].lower())
        self.assertNotRegex(payload["message"], r"(?:~|<)?\d+(?:\.\d+)?\s*mi\b")
        self.assertNotIn("distance", payload["message"].lower())
        self.assertEqual(payload["html"].count('class="branch-calendar-cell"'), 1)
        self.assertEqual(payload["html"].count('class="branch-calendar-empty"'), 1)

        offsite_card = email_render.render_event_card(
            replace(branch_event, venue="Sister Cities Park"),
            duration_minutes=60,
        )
        self.assertNotRegex(offsite_card, r"(?:~|&lt;)?\d+(?:\.\d+)?\s*mi\b")

    def test_calendar_placeholder_note_distinguishes_all_some_and_none(self) -> None:
        event = model.Event(
            title="Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="Stories for young children.",
            link="https://example.test/events/placeholder",
            image_url="",
            branch=model.BRANCHES["CEN"],
        )
        with_end = replace(
            event,
            title="Music class",
            end_at=naive_datetime(2026, 7, 20, 11, 30),
        )

        self.assertEqual(
            email_render._calendar_placeholder_note([event], 60),
            "No end time was found in the fetched data for these events. Their Google Calendar links use a 60-minute fallback duration; check the listing before saving.",
        )
        self.assertEqual(
            email_render._calendar_placeholder_note([event, with_end], 60),
            "No end time was found in the fetched data for some events. Their Google Calendar links use a 60-minute fallback duration; check the listing before saving.",
        )
        self.assertEqual(email_render._calendar_placeholder_note([with_end], 60), "")

    def test_source_coverage_and_errors_are_disclosed_in_both_bodies(self) -> None:
        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=list(model.BRANCHES.values()),
            reference_date=date(2026, 7, 17),
            events=[],
            source_counts={"Philadelphia City Institute": 10},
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
            self.assertIn(
                "Some feed requests failed or have unresolved coverage limits. Use the official branch calendars to check for other events.",
                body,
            )
            self.assertNotIn(
                "Philadelphia City Institute — Toddler reached its 10-item limit",
                body,
            )
            self.assertNotIn("could not load: Parkway Central Library", body)
            self.assertNotIn("Charles Santore Library — School Age", body)
        self.assertLess(
            payload["html"].index(
                "Some feed requests failed or have unresolved coverage limits."
            ),
            payload["html"].index("Official branch calendars:"),
        )
        self.assertLess(
            payload["message"].index(
                "Some feed requests failed or have unresolved coverage limits."
            ),
            payload["message"].index("Official branch calendars:"),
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
        event = model.Event(
            title="Baby & Toddler Storytime!",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="Stories, songs, rhymes, and bounces for ages 2 and under.",
            link="https://libwww.freelibrary.org/calendar/event/166375",
            image_url="https://example.test/full-flyer.jpg",
            branch=model.BRANCHES["CEN"],
            end_at=naive_datetime(2026, 7, 20, 11, 30),
        )
        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=[event],
            source_counts={"Parkway Central Library": 1},
        )

        card = payload["html"]
        self.assertIn(
            "1 activity selected for Avery at 1 library.",
            card,
        )
        self.assertNotIn("event was checked", card)
        self.assertEqual(payload["metadata"]["scanned_count"], 1)
        self.assertIn(f"10:30 AM {model.EN_DASH} 11:30 AM", card)
        self.assertNotIn(">Ends</td>", card)
        self.assertNotIn("Registration</td>", card)
        self.assertNotIn("Cost</td>", card)
        self.assertNotIn("Why included", card)
        self.assertNotIn("The published maximum age includes Avery.", card)
        self.assertNotIn(model.BRANCHES["CEN"].address, card)
        self.assertNotIn("215-686-5322", card)
        self.assertIn(
            "https://www.google.com/maps/search/?api=1&amp;query=Parkway+Central+Library",
            card,
        )
        self.assertNotIn(">Directions</a>", card)
        self.assertNotIn(">Event details</a>", card)
        self.assertNotIn(">Other calendars</a>", card)
        self.assertNotIn(
            "calendar placeholder", email_render.google_calendar_url(event, 60)
        )
        self.assertNotIn("No end time was found", card)

        message = payload["message"]
        self.assertIn(
            f"10:30 AM {model.EN_DASH} 11:30 AM | Baby & Toddler Storytime!",
            message,
        )
        self.assertNotIn("Ends:", message)
        self.assertNotIn("Why included", message)
        self.assertNotIn("The published maximum age includes Avery.", message)
        self.assertNotIn(model.BRANCHES["CEN"].address, message)
        self.assertNotIn("215-686-5322", message)
        self.assertIn(
            f"Parkway Central Library: {email_render.directions_url(model.BRANCHES['CEN'])}",
            message,
        )
        self.assertNotIn("Directions:", message)

    def test_digest_can_replace_remote_images_with_cid_or_omit_them(self) -> None:
        first = model.Event(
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
        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 18),
            events=[first, second],
            source_counts={"Parkway Central Library": 2},
            image_url_overrides={
                model.event_identity(first): "cid:event-01.png",
                model.event_identity(second): "",
            },
        )

        self.assertIn('src="cid:event-01.png"', payload["html"])
        self.assertNotIn(first.image_url, payload["html"])
        self.assertNotIn(second.image_url, payload["html"])
        self.assertEqual(
            payload["html"].count('class="event-poster-image-cell"'),
            1,
        )

    def test_child_name_is_configurable(self) -> None:
        payload = digest.build_digest(
            child_name="Morgan",
            birth_date=date(2025, 1, 15),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["IND"]],
            reference_date=date(2026, 7, 17),
            events=[],
            source_counts={"IND": 0},
        )
        self.assertIn("for Morgan", payload["subject"])
        self.assertIn("LIBRARY FUN FOR MORGAN", payload["message"])
        self.assertIn("Library fun for Morgan", payload["html"])
        self.assertIn(
            "No matching entries in this digest. The official branch calendars can help you check for other events.",
            payload["html"],
        )

    def test_occurrence_identity_keeps_repeated_series_dates_distinct(self) -> None:
        first = model.Event(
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

        self.assertNotEqual(model.event_identity(first), model.event_identity(second))
        self.assertEqual(len(model.merge_events([first, second])), 2)

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=[model.BRANCHES["CEN"]],
            reference_date=date(2026, 7, 19),
            events=[first, second],
            source_counts={"Parkway Central Library": 2},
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

    def test_description_sanitizer_normalizes_nested_blocks_and_orphan_text(
        self,
    ) -> None:
        rendered = model._description_render_html(
            "<div>Outer<p><strong>Nested</strong> paragraph</p>tail</div>"
            "<table><tr><td>Table text</td></tr></table>",
            "",
        )

        self.assertNotRegex(rendered, r"<p[^>]*>[^<]*<p")
        self.assertEqual(rendered.count('<p class="event-description-paragraph"'), 4)
        self.assertIn("<strong>Nested</strong>", rendered)
        self.assertIn(">tail</p>", rendered)
        self.assertIn(">Table text</p>", rendered)

        malformed_list = model._description_render_html(
            "<ul>Loose text<strong> with emphasis</strong></ul>", ""
        )
        self.assertIn("<ul", malformed_list)
        self.assertIn("<li", malformed_list)
        self.assertNotRegex(malformed_list, r"<ul[^>]*>\s*<p")

    def test_highlights_prioritize_actions_bound_count_and_respect_negation(
        self,
    ) -> None:
        event = model.Event(
            title="Community gathering",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description=(
                "Storytime with live music, a playgroup, playtime, crafts, and AAC. "
                "This outdoor event welcomes siblings and kids of all ages. "
                "Receive AAC boards to take home. Weather permitting; while supplies "
                "last. Advance registration is required."
            ),
            link="https://libwww.freelibrary.org/calendar/event/chips",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )

        chips = email_render.event_chip_specs(event)

        self.assertLessEqual(len(chips), email_render.MAX_EVENT_CHIPS)
        self.assertEqual(chips[0], ("action", "Registration required"))
        self.assertIn(("action", "Weather dependent"), chips)
        self.assertIn(("action", "Limited supplies"), chips)

        location_change = replace(
            event,
            description=(
                "Cooler weather? We will meet indoors. Warmer weather? "
                "We will meet in the park."
            ),
        )
        location_labels = {
            label for _kind, label in email_render.event_chip_specs(location_change)
        }
        self.assertNotIn("Weather affects location", location_labels)
        self.assertNotIn("Weather dependent", location_labels)

        inclement_location_change = replace(
            event,
            description="In inclement weather, the program will move indoors.",
        )
        inclement_labels = {
            label
            for _kind, label in email_render.event_chip_specs(inclement_location_change)
        }
        self.assertNotIn("Weather affects location", inclement_labels)
        self.assertNotIn("Weather dependent", inclement_labels)

        for risk in (
            "Severe weather may cancel the event.",
            "Weather permitting.",
        ):
            with self.subTest(risk=risk):
                conditional_with_risk = replace(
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
                self.assertNotIn("Weather affects location", risk_labels)

        negated = replace(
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
        self.assertNotIn("Weather affects location", labels)
        self.assertNotIn("Materials provided", labels)
        self.assertIn("Drop-in", labels)

        american_spelling = replace(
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
        event = model.Event(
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
            ("ASL interpretation will not be available.", "ASL interpreted"),
            ("ASL interpretation is unavailable.", "ASL interpreted"),
            ("ASL interpretation will be unavailable.", "ASL interpreted"),
            ("Drop-ins will not be welcome.", "Drop-in"),
            ("Crafts will not be offered.", "Crafts"),
            ("ASL interpretation isn't available.", "ASL interpreted"),
            ("Drop-ins won't be welcome.", "Drop-in"),
            ("This event isn't sensory-friendly or bilingual.", "Sensory-friendly"),
            ("This event isn't sensory-friendly or bilingual.", "Bilingual"),
            ("No longer offering crafts.", "Crafts"),
            ("Crafts are no longer offered.", "Crafts"),
            ("ASL interpretation is no longer available.", "ASL interpreted"),
            ("This event is no longer sensory-friendly or bilingual.", "Bilingual"),
        ):
            with self.subTest(description=description):
                self.assertNotIn(
                    excluded,
                    {
                        label
                        for _kind, label in email_render.event_chip_specs(
                            replace(event, description=description)
                        )
                    },
                )
        positive = replace(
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
        # Cover each independent grammar alternative once; the separate consumer
        # tests retain compound-negation and sentence-boundary interactions.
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
        online = model.Event(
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
        hybrid = replace(
            online,
            description="Attend in person or online via Zoom.",
            modality="hybrid",
            room="Storyhour Room",
        )

        self.assertEqual(email_render.event_location_label(online), "Online")
        self.assertEqual(email_render.event_directions_url(online), "")
        self.assertEqual(email_render.event_calendar_location(online), "Online")
        self.assertIn("Online", email_render.event_location_label(hybrid))
        self.assertTrue(email_render.event_directions_url(hybrid))

        online_card = email_render.render_event_card(online, duration_minutes=60)
        self.assertIn('class="event-location"', online_card)
        self.assertIn("&#128205;</span>&nbsp;Online</div>", online_card)
        self.assertNotIn(">Online</a>", online_card)
        hybrid_card = email_render.render_event_card(hybrid, duration_minutes=60)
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
            [online],
            child_name="Avery",
            birth_date=date(2025, 10, 7),
            week_start=date(2026, 7, 20),
            week_end=date(2026, 7, 26),
            branches=[model.BRANCHES["CEN"]],
            duration_minutes=60,
            source_errors=(),
            source_warnings=(),
        )
        self.assertIn("Library age listing: Baby", plain_text)
        self.assertIn("\nOnline\n", plain_text)
        self.assertNotIn("\nOnline: \n", plain_text)

    def test_feed_modality_requires_explicit_event_wording(self) -> None:
        items = [
            {
                "title": "Virtual family workshop",
                "description": "Join us online via Zoom for this program.",
                "date": "07/20/26",
                "time": "10:00 A.M.",
                "branch": "Parkway Central Library",
                "link": "https://example.test/online",
            },
            {
                "title": "Hybrid storytime",
                "description": "Attend in person or online via Zoom.",
                "date": "07/21/26",
                "time": "10:00 A.M.",
                "branch": "Parkway Central Library",
                "link": "https://example.test/hybrid",
            },
            {
                "title": "Online play practice",
                "description": "Learn about safe online play through an in-library game.",
                "date": "07/22/26",
                "time": "10:00 A.M.",
                "branch": "Parkway Central Library",
                "link": "https://example.test/in-person",
            },
        ]

        events, _count = model.parse_feed(rss(items), model.BRANCHES["CEN"])

        self.assertEqual(
            [event.modality for event in events],
            ["online", "hybrid", "in_person"],
        )

    def test_negated_modality_does_not_replace_the_physical_location(self) -> None:
        cases = (
            (
                "This is not a virtual program. Meet in the Storyhour Room.",
                "in_person",
            ),
            ("This is not an online program. Meet at the library.", "in_person"),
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
            ("Not a hybrid event. Join us online via Zoom.", "online"),
            ("Not in person: join us online via Zoom.", "online"),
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
        for description, expected in cases:
            with self.subTest(description=description):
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
                        ]
                    ),
                    model.BRANCHES["CEN"],
                    "Baby",
                )
                event = events[0]
                self.assertEqual(event.modality, expected)
                self.assertEqual(
                    bool(email_render.event_directions_url(event)), expected != "online"
                )
                if "Storyhour Room" in description:
                    self.assertEqual(event.room, "Storyhour Room")
                    self.assertIn(
                        "Storyhour Room", email_render.event_location_summary(event)
                    )
                for compact in (False, True):
                    card = email_render.render_event_card(
                        event, duration_minutes=60, compact=compact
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

    def test_landscape_images_use_a_full_width_hero_row(self) -> None:
        event = model.Event(
            title="Family activity",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="A family activity for babies.",
            link="https://example.test/hero",
            image_url="cid:event-01.png",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
            image_layout="hero",
        )

        card = email_render.render_event_card(event, duration_minutes=60)

        self.assertIn('class="event-hero-image-cell"', card)
        self.assertIn(f'width="{email_render.EMAIL_CONTENT_WIDTH}"', card)
        self.assertIn("width:100%;max-width:100%;height:auto", card)
        self.assertNotIn('class="event-image-cell"', card)

    def test_square_images_use_a_media_first_poster_row(self) -> None:
        event = model.Event(
            title="Baby and Toddler Storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10, 30),
            description="Stories, songs, and playtime for young children.",
            link="https://example.test/poster",
            image_url="cid:event-02.png",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby", "Toddler"),
            image_layout="side",
        )

        card = email_render.render_event_card(event, duration_minutes=60)

        self.assertIn(
            'class="event-poster-image-cell" colspan="2"',
            card,
        )
        self.assertIn('width="440" align="center"', card)
        self.assertIn(
            "width:100%;max-width:440px;height:auto;margin:0 auto",
            card,
        )
        self.assertIn('class="event-heading-cell" colspan="2"', card)
        self.assertNotIn('class="event-image-cell"', card)
        self.assertLess(
            card.index('class="event-poster-image-cell"'),
            card.index('class="event-heading-cell"'),
        )

    def test_calendar_url_and_distance_prioritized_html_are_bounded(self) -> None:
        description = "A detailed activity description with useful information. " * 80
        events = []
        for index in range(40):
            branch = model.BRANCHES["SWK"] if index % 2 else model.BRANCHES["CEN"]
            events.append(
                model.Event(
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

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"], model.BRANCHES["CEN"]),
            reference_date=date(2026, 7, 19),
            events=events,
            source_counts={"SWK": 20, "CEN": 20},
            distance_by_branch_code={"SWK": 100.0, "CEN": 10_000.0},
        )

        metadata = payload["metadata"]
        self.assertLessEqual(metadata["html_bytes"], digest.MAX_DIGEST_HTML_BYTES)
        self.assertTrue(metadata["distance_priority_used"])
        self.assertGreater(metadata["compact_card_count"], 0)
        self.assertTrue(metadata["full_card_event_ids"])
        self.assertTrue(
            all(":SWK:" in identity for identity in metadata["full_card_event_ids"])
        )
        self.assertGreater(metadata["truncated_description_count"], 0)
        self.assertLessEqual(
            len(email_render.google_calendar_url(events[0], 60)),
            email_render.MAX_CALENDAR_URL_LENGTH,
        )

    def test_calendar_url_keeps_required_context_when_optional_details_are_long(
        self,
    ) -> None:
        base = model.Event(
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
            replace(
                base,
                description=base.description
                + " Multilingual storytime: 欢迎参加故事时间。" * 70,
            ),
            replace(
                base,
                description_links=tuple(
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
                        links=bool(event.description_links),
                        end=explicit_end,
                        compact=compact,
                    ):
                        displayed = digest._display_event(
                            replace(
                                event,
                                end_at=explicit_end,
                                description=event.description
                                + " In inclement weather, we will move indoors.",
                            )
                        )
                        url = email_render.google_calendar_url(
                            displayed, 60, compact=compact
                        )
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                        details = query["details"][0]
                        self.assertLessEqual(
                            len(url), email_render.MAX_CALENDAR_URL_LENGTH
                        )
                        self.assertIn(f"Official event details: {event.link}", details)
                        self.assertIn(
                            email_render.event_location_note(displayed), details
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
                )
                event = events[0]
                self.assertEqual(event.link, link)
                for compact in (False, True):
                    self.assertEqual(
                        email_render.google_calendar_url(event, 60, compact=compact), ""
                    )
                    card = email_render.render_event_card(
                        event, duration_minutes=60, compact=compact
                    )
                    self.assertIn(f'href="{link}"', card)
                    self.assertNotIn("Add to Google Calendar", card)
                    self.assertNotIn('href=""', card)
                payload = digest.build_digest(
                    child_name="Avery",
                    birth_date=date(2025, 11, 1),
                    filter_mode="Recommended",
                    duration_minutes=60,
                    selected_branches=(model.BRANCHES["CEN"],),
                    reference_date=date(2026, 7, 19),
                    events=events,
                    source_counts={"CEN": 1},
                )
                self.assertEqual(
                    payload["metadata"]["included_occurrence_ids"],
                    [model.event_identity(event)],
                )
                for body in (payload["html"], payload["message"]):
                    self.assertIn(link, body)
                    self.assertNotIn("Add to Google Calendar", body)
                    self.assertNotIn("Their Google Calendar links use", body)
                self.assertIn("Monday from 1 library.", payload["html"])
                self.assertNotIn("with calendar links", payload["html"])
                known_end = replace(
                    event,
                    title="Baby Storytime",
                    link="https://example.test/known-end",
                    end_at=naive_datetime(2026, 7, 20, 11),
                )
                self.assertEqual(
                    email_render._calendar_placeholder_note((event, known_end), 60), ""
                )
                omitted_known_end = replace(event, end_at=known_end.end_at)
                linked_fallback = replace(known_end, end_at=None)
                note = email_render._calendar_placeholder_note(
                    (omitted_known_end, linked_fallback), 60
                )
                self.assertIn("for some events", note)

    def test_final_html_budget_includes_photo_preheader_changes(self) -> None:
        events = [
            model.Event(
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
            "source_errors": (),
            "source_warnings": (),
        }
        compact = email_render.render_html(
            events,
            **arguments,
            full_event_ids=frozenset(),
            rendered_cards={
                (event, True): email_render.render_event_card(
                    event, duration_minutes=60, compact=True
                )
                for event in events
            },
            calendar_link_ids=frozenset(
                model.event_identity(event)
                for event in events
                if email_render.google_calendar_url(event, 60, compact=True)
            ),
        )
        first_card_delta = len(
            email_render.render_event_card(events[0], duration_minutes=60).encode(
                "utf-8"
            )
        ) - len(
            email_render.render_event_card(
                events[0], duration_minutes=60, compact=True
            ).encode("utf-8")
        )
        budget = len(compact.encode("utf-8")) + first_card_delta
        with patch.object(digest, "MAX_DIGEST_HTML_BYTES", budget):
            rendered, kept, full_ids, omitted = digest._render_budgeted_html(
                events,
                **arguments,
                distance_by_branch_code={},
                initially_omitted_count=0,
            )
        self.assertLessEqual(len(rendered.encode("utf-8")), budget)
        self.assertEqual(kept, events)
        self.assertEqual(omitted, 0)
        self.assertEqual(full_ids, frozenset())
        self.assertNotIn("with photos", rendered)

    def test_budgeted_cards_are_reused_without_changing_the_complete_response(
        self,
    ) -> None:
        events = [
            model.Event(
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
            "source_counts": {"CEN": 100},
        }
        for budget in (35_000, 80_000):
            with (
                self.subTest(budget=budget),
                patch.object(digest, "MAX_DIGEST_HTML_BYTES", budget),
            ):
                # digest.py pre-renders cards through its own imported name.
                render_card = MagicMock(wraps=email_render.render_event_card)
                with (
                    patch.object(email_render, "render_event_card", new=render_card),
                    patch.object(digest, "render_event_card", new=render_card),
                ):
                    actual = digest.build_digest(**arguments)
                self.assertLessEqual(render_card.call_count, 2 * len(events))
                self.assertLessEqual(actual["metadata"]["html_bytes"], budget)

        # A later invocation can reuse the same occurrence with different CID,
        # layout and duration. It must not reuse the earlier representation.
        arguments["events"] = events[:1]
        first = digest.build_digest(**arguments)
        later = digest.build_digest(
            **{**arguments, "duration_minutes": 90},
            image_url_overrides={model.event_identity(events[0]): "cid:later.png"},
            image_layout_overrides={model.event_identity(events[0]): "hero"},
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
                model.Event(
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

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"], model.BRANCHES["CEN"]),
            reference_date=date(2026, 7, 19),
            events=events,
            source_counts={
                "SWK": 5,
                "CEN": 3,
            },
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
        self.assertNotRegex(payload["html"], r"(?:~|&lt;)?\d+(?:\.\d+)?\s*mi\b")
        self.assertNotIn("distance", payload["html"].lower())
        self.assertNotIn(
            "Some listings have less detail to fit this email.",
            payload["html"],
        )
        self.assertNotIn('class="compact-calendar-link"', payload["html"])

    def test_pathological_event_count_has_an_explicit_bounded_overflow(self) -> None:
        events = [
            model.Event(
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

        payload = digest.build_digest(
            child_name="Avery",
            birth_date=date(2025, 11, 1),
            filter_mode="Recommended",
            duration_minutes=60,
            selected_branches=(model.BRANCHES["SWK"], model.BRANCHES["CEN"]),
            reference_date=date(2026, 7, 19),
            events=events,
            source_counts={"SWK": 60, "CEN": 60},
            distance_by_branch_code={"SWK": 100.0, "CEN": 10_000.0},
        )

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

    def test_nested_description_lists_preserve_their_parent_item(self) -> None:
        rendered = model._description_render_html(
            "<ul><li>First<ul><li>Nested</li></ul>Tail</li><li>Second</li></ul>",
            "",
        )
        root = ET.fromstring(rendered)  # noqa: S314
        self.assertEqual(root.tag, "ul")
        self.assertEqual([item.text for item in root], ["First", "Second"])
        self.assertEqual(root[0][0].tag, "ul")
        self.assertEqual(root[0][0][0].text, "Nested")
        self.assertEqual(root[0][0].tail, "Tail")

    def test_pre_birth_rows_are_excluded_without_breaking_matching(self) -> None:
        event = model.Event(
            title="Baby storytime",
            event_date=date(2026, 7, 20),
            start_time=time(10),
            description="For babies with caregivers.",
            link="",
            image_url="",
            branch=model.BRANCHES["CEN"],
            age_categories=("Baby",),
        )
        self.assertEqual(matching.classify_event(event, date(2026, 7, 21)), "exclude")
        self.assertEqual(
            matching.matching_events(
                [event],
                date(2026, 7, 21),
                "Recommended",
                date(2026, 7, 20),
                date(2026, 7, 26),
            ),
            [],
        )

    def test_display_truncation_preserves_distinct_fallback_occurrence_ids(
        self,
    ) -> None:
        prefix = "A long baby activity title " * 12
        events = [
            model.Event(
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
        self.assertNotEqual(
            model.event_identity(events[0]), model.event_identity(events[1])
        )
        self.assertEqual(
            model.event_identity(digest._display_event(events[0])),
            model.event_identity(events[0]),
        )
        with patch.object(digest, "MAX_EMAIL_EVENTS", 1):
            payload = digest.build_digest(
                child_name="Avery",
                birth_date=date(2025, 11, 1),
                filter_mode="Recommended",
                duration_minutes=60,
                selected_branches=(model.BRANCHES["CEN"],),
                reference_date=date(2026, 7, 19),
                events=events,
                source_counts={"CEN": 2},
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
        event = model.Event(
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


if __name__ == "__main__":
    unittest.main()
