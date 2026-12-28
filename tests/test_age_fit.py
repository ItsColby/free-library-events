"""Age fit on the event date for synthetic publisher wording."""

from __future__ import annotations

import unittest
from datetime import date

from custom_components.free_library_events import matching
from tests.support import make_event

_INFANT_BIRTH = date(2025, 11, 17)
_PROGRAM_DATE = date(2026, 7, 20)
_ALTERNATIVE_RANGE_DATE = date(2026, 12, 1)

_AGE_FIT_CASES = (
    # A stated minimum rules younger children out of a matching category, and a rule
    # about bringing an adult is not an upper age limit.
    *(
        (
            make_event(
                title="Library Program",
                description=description,
                event_date=date(2026, 7, 24),
                age_categories=("School Age",),
            ),
            date(2026 - age, 1, 15),
            expected,
        )
        for description, age, expected in (
            ("For ages 8 and up.", 6, "exclude"),
            ("For ages 8 and up.", 8, "best"),
            ("Ages 7+", 6, "exclude"),
            ("Ages 8 & up", 6, "exclude"),
            ("Recommended for kids 10 years and older.", 9, "exclude"),
            ("For ages 6 and up. Teens 13+ may help.", 7, "best"),
            ("Designed for ages 8+, but all are welcome.", 6, "best"),
            ("Children 8 and older may attend unattended.", 6, "best"),
            ("Children under 7 must be accompanied by an adult.", 9, "best"),
            ("Children under 9 may not be left unattended.", 10, "best"),
            ("Children 8 and under will need an adult with them.", 10, "best"),
            ("For children 8 and under.", 10, "exclude"),
            ("For ages 5 and under. Must be accompanied by an adult.", 8, "exclude"),
        )
    ),
    # A publisher category takes precedence over title inference.
    (
        make_event(
            title="Preschool Storytime",
            description="Stories, songs, and movement with caregivers.",
            event_date=date(2026, 7, 24),
            age_categories=("Toddler",),
        ),
        date(2025, 1, 15),
        "best",
    ),
    # Inclusive wording can override a nonmatching category.
    *(
        (
            make_event(
                title=title,
                description=description,
                event_date=date(2026, 7, 24),
                age_categories=categories,
            ),
            date(2025, 11, 7),
            expected,
        )
        for title, description, categories, expected in (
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
    ),
    (
        make_event(
            title="Family Art Workshop",
            description="Families can make art together.",
            event_date=date(2026, 7, 24),
        ),
        date(2025, 11, 7),
        "exclude",
    ),
    # Incidental references do not identify eligible babies.
    *(
        (
            make_event(title="Nature Club", description=description),
            _INFANT_BIRTH,
            "exclude",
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
        )
    ),
    # Baby program and participant wording.
    *(
        (make_event(title=title, description=description), _INFANT_BIRTH, "best")
        for title, description in (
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
    ),
    *(
        (
            make_event(
                title="Family Crafts", description=description, age_categories=()
            ),
            birth,
            "best",
        )
        for description, birth in (
            ("For toddlers.", date(2024, 9, 17)),
            ("For preschoolers.", date(2022, 9, 17)),
            ("For pre-school children.", date(2022, 9, 17)),
            ("For school-age children.", date(2018, 9, 17)),
            ("For school aged children.", date(2018, 9, 17)),
            ("For teens.", date(2012, 9, 17)),
            ("For teenagers.", date(2012, 9, 17)),
            ("For teenage children.", date(2012, 9, 17)),
        )
    ),
    # Group names need a program title or wording that invites participants.
    *(
        (
            make_event(
                title=title, description=description, age_categories=(category,)
            ),
            birth,
            expected,
        )
        for adjective, group, birth, category in (
            ("toddler", "toddlers", date(2024, 9, 17), "School Age"),
            ("preschool", "preschoolers", date(2022, 9, 17), "Young Adult"),
            ("school-age", "school-age children", date(2018, 9, 17), "Toddler"),
            ("teen", "teenagers", date(2012, 9, 17), "Toddler"),
        )
        for title, description, expected in (
            ("Community Program", f"For parents of {group}. Adults only.", "exclude"),
            (
                "Community Program",
                f"For parents of babies and {group}. Adults only.",
                "exclude",
            ),
            ("Community Program", f"Discuss the needs of {group}.", "exclude"),
            ("Community Program", f"This program is not for {group}.", "exclude"),
            (
                "Community Program",
                f"Learn how to organize {adjective} activities.",
                "exclude",
            ),
            ("Community Program", f"This is not a {adjective} program.", "exclude"),
            (f"{adjective.title()} Storytime", "Stories and songs.", "best"),
            (f"{adjective.title()} Games", "Play together.", "best"),
            (f"{adjective.title()} Games: Board Games", "Play together.", "best"),
            (f"{adjective.title()} Storytime - Fall Session", "Stories.", "best"),
            (f"{adjective.title()} Board Games", "Play together.", "best"),
            (f"{adjective.title()} Storytime with caregivers", "Stories.", "best"),
            ("Community Program", f"For {group}.", "best"),
            ("Community Program", f"Open to {group}.", "best"),
            ("Community Program", f"{group.title()} are welcome.", "best"),
            (f"Parent Workshop: {adjective.title()} Activities", "", "exclude"),
            *(
                (
                    f"{adjective.title()} {program} for {role}",
                    "Learn how to support your child.",
                    "exclude",
                )
                for program in ("Activities", "Games")
                for role in ("Parents", "Caregivers")
            ),
        )
    ),
    (
        make_event(description="For babies and toddlers with caregivers."),
        date(2023, 5, 17),
        "best",
    ),
    (
        make_event(
            title="Baby Activities for Parents",
            description="Learn how to support your child.",
        ),
        _INFANT_BIRTH,
        "exclude",
    ),
    *(
        (make_event(description=description, age_categories=("Adult",)), birth, "best")
        for description, birth in (
            ("For toddlers and preschoolers.", date(2021, 9, 17)),
            ("For preschoolers and school-age children.", date(2016, 9, 17)),
            ("For school-age children and teenagers.", date(2010, 9, 17)),
            ("For babies, toddlers, and preschoolers.", date(2021, 9, 17)),
            ("Bring your toddler.", date(2024, 9, 17)),
        )
    ),
    *(
        (
            make_event(
                title=title + suffix,
                description="Stories and songs.",
                age_categories=(category,),
            ),
            birth,
            expected,
        )
        for title, birth, category in (
            ("Toddler and Baby Storytime", date(2026, 1, 17), "School Age"),
            ("Family Baby Storytime", date(2025, 9, 17), "School Age"),
            ("Baby and Toddler Storytime", date(2023, 3, 17), "School Age"),
            ("Toddler and Preschool Storytime", date(2021, 9, 17), "Toddler"),
            ("Preschool and School-age Storytime", date(2016, 9, 17), "Toddler"),
            ("School-age and Teen Games", date(2012, 9, 17), "Toddler"),
        )
        for suffix, expected in (("", "best"), (" for Parents", "exclude"))
    ),
    # Supervision changes how a stated minimum age applies.
    *(
        (
            make_event(
                title=title, description=description, event_date=date(2026, 7, 25)
            ),
            birth,
            "exclude",
        )
        for title, description, birth in (
            ("Chess Club", "No children under 12 years old.", date(2016, 7, 25)),
            ("Class", "No one under age 12.", date(2026, 5, 25)),
            ("Class", "No infants under 6 months.", date(2026, 5, 25)),
        )
    ),
    *(
        (
            make_event(
                title="Story Time",
                description=description,
                event_date=date(2026, 7, 25),
                age_categories=("Toddler",),
            ),
            date(2024, 7, 25),
            "best",
        )
        for description in (
            "No children under 5 without an adult.",
            "No children under 5 unattended.",
            "No children under 5 years old alone.",
        )
    ),
    # Explicit ranges support newborns, mixed units, and alternative ages.
    *(
        (
            make_event(
                title="Family Program",
                description=description,
                event_date=date(2026, 7, 21),
            ),
            date(2025, 11, 7),
            expected,
        )
        for description, expected in (
            ("Children from newborn through age 5 are welcome.", "best"),
            ("Designed for children ages 6 months to 3 years.", "best"),
            ("Designed for children ages 2 years to 5 years.", "exclude"),
        )
    ),
    *(
        (
            make_event(
                title="Library program",
                description=description,
                event_date=date(2026, 7, 21),
            ),
            date(2026 - age, 7, 21),
            expected,
        )
        for description in (
            "For ages 3 to 5 or ages 6 to 8.",
            "Children ages 3 to 5 or children aged 6 to 8 are welcome.",
            "For children 3 to 5 years or children 6 to 8 years old.",
            "For children 3 to 5 years old or children 6 to 8 years old.",
            "Children ages 3 to 5 or ages 6 to 8 can participate.",
        )
        for age, expected in ((3, "best"), (5, "best"), (7, "best"), (9, "exclude"))
    ),
    *(
        (
            make_event(
                title="Toddler and Preschooler Storytime",
                description=description,
                event_date=date(2026, 9, 10),
                age_categories=("Preschool", "Toddler"),
            ),
            birth,
            expected,
        )
        for description, profiles in (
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
        for birth, expected in profiles
    ),
    (
        make_event(
            title="Chess Club for Kids",
            description="Kids 12 and under are welcome to play and learn.",
            event_date=_PROGRAM_DATE,
            age_categories=(),
        ),
        date(2025, 1, 15),
        "broad",
    ),
    (
        make_event(
            title="Baby Storytime",
            description="Intended for ages 2 and under and their caregivers.",
            event_date=_PROGRAM_DATE,
            age_categories=(),
        ),
        date(2025, 1, 15),
        "best",
    ),
    # Quantities are separate from age limits, and feed numbers are bounded.
    *(
        (
            make_event(
                title="Library program",
                description=f"{prefix} {age_text}".strip(),
                event_date=_PROGRAM_DATE,
                age_categories=categories,
            ),
            date(2022, 9, 15),
            expected,
        )
        for prefix in (
            "Snacks valued at $20 and under.",
            "Limited to 10 and under tables.",
            "Bring 5 and under items to swap.",
        )
        for age_text, expected, categories in (
            ("", "exclude", ()),
            ("For ages 2 and under.", "exclude", ("Preschool",)),
            ("For ages 5 and under.", "best", ("School Age",)),
            ("For 24 months and under.", "exclude", ("Preschool",)),
            ("For 60 months and under.", "best", ("School Age",)),
        )
    ),
    *(
        (
            make_event(
                title="Library program",
                description=description,
                event_date=_PROGRAM_DATE,
                age_categories=("Baby",),
            ),
            date(2025, 1, 15),
            expected,
        )
        for description, expected in (
            ("Finish a craft in under 1 hour.", "best"),
            ("Ages " + "9" * 5000 + " to 12.", "best"),
            ("For children from birth through " + "9" * 5000 + " years.", "best"),
            ("Under " + "9" * 5000 + " years.", "best"),
            ("Children under 1 are welcome.", "exclude"),
            ("For people under age 1.", "exclude"),
            ("For under 12 months.", "exclude"),
            ("Finish in under 1 hour. Children under 1 are welcome.", "exclude"),
        )
    ),
    (
        make_event(
            title="Baby storytime",
            description="For babies with caregivers.",
            event_date=_PROGRAM_DATE,
            age_categories=("Baby",),
        ),
        date(2026, 7, 21),
        "exclude",
    ),
    # Alternatives describe one audience only when the ranges form a list.
    *(
        (
            make_event(
                description=description,
                event_date=_ALTERNATIVE_RANGE_DATE,
                age_categories=(category,),
            ),
            date(2026 - age_months // 12, 12 - age_months % 12, 1),
            expected,
        )
        for description, age_months, category, expected in (
            ("For ages 3 to 5 or ages 9 to 11.", 7 * 12, "School Age", "exclude"),
            (
                "For ages 3 to 5 or ages 9 to 11 or ages 14 to 16.",
                15 * 12,
                "Adult",
                "best",
            ),
            ("For ages 6 to 12 months or ages 2 to 3 years.", 30, "School Age", "best"),
            *(
                (description, age_months, category, "exclude")
                for description, age_months, category in (
                    (
                        "For ages 3 to 5. Another program welcomes ages 6 to 8.",
                        7 * 12,
                        "School Age",
                    ),
                    ("For ages 3 to 5\nor ages 6 to 8.", 7 * 12, "School Age"),
                    (
                        "For ages 3 to 5; or ages 6 to 8 in a separate session.",
                        7 * 12,
                        "School Age",
                    ),
                    (
                        "For ages 3 to 5 in the morning or ages 6 to 8 in the afternoon.",
                        7 * 12,
                        "School Age",
                    ),
                    ("For ages 3 to 5 or ages 6 to 8 at 2 p.m.", 7 * 12, "School Age"),
                    (
                        "For ages 3 to 5 or ages 6 to 8 for the afternoon session.",
                        7 * 12,
                        "School Age",
                    ),
                    ("For ages 3 to 5 or caregivers ages 18 to 65.", 40 * 12, "Adult"),
                    (
                        "For ages 3 to 5 or ages 18 to 65 for caregivers.",
                        40 * 12,
                        "Adult",
                    ),
                    (
                        "For ages 3 to 5 or ages 18 to 65 are welcome for caregiving.",
                        40 * 12,
                        "Adult",
                    ),
                    (
                        "For ages 3 to 5 with caregivers ages 18 to 65.",
                        40 * 12,
                        "Adult",
                    ),
                    (
                        "For ages 3 to 5, ages 6 to 8 attend another session.",
                        7 * 12,
                        "School Age",
                    ),
                    ("For ages 3 to 5 or children 1 to 2 p.m.", 18, "Baby"),
                )
            ),
            (
                "We welcome children 1 to 2 p.m. Intended for children 3 to 5 years.",
                18,
                "Baby",
                "exclude",
            ),
            (
                "For ages 8 to 12. Snacks $20 and under. For ages 5 and under.",
                46,
                "Preschool",
                "exclude",
            ),
        )
    ),
)


class AgeFitTests(unittest.TestCase):
    def test_classification(self) -> None:
        for event, birth_date, expected in _AGE_FIT_CASES:
            with self.subTest(
                title=event.title,
                description=event.description[:100],
                birth_date=birth_date,
            ):
                self.assertEqual(matching.classify_event(event, birth_date), expected)

    def test_leeway_admits_only_stated_ages_within_it(self) -> None:
        birth_date = date(2025, 12, 1)
        for description, months, expected in (
            ("For ages 18 to 36 months.", 6, "good"),
            ("For ages 18 to 36 months.", 0, "exclude"),
            ("For ages 3 to 5 years.", 6, "exclude"),
            ("For ages 0 to 9 months.", 6, "good"),
            ("For ages 15 to 17 months.", 2, "good"),
            ("For ages 15 to 17 months.", 6, "good"),
        ):
            with self.subTest(description=description, months=months):
                event = make_event(
                    title="Library Program",
                    description=description,
                    event_date=date(2027, 1, 5),
                )
                self.assertEqual(
                    matching.classify_event(event, birth_date, months), expected
                )

    def test_strict_does_not_relax_a_minimum_for_a_matching_category(self) -> None:
        event = make_event(
            title="Library Program",
            description="For ages 18 months and up.",
            event_date=date(2027, 1, 5),
            age_categories=("Toddler",),
        )
        birth_date = date(2025, 12, 1)
        self.assertIsNone(matching.matching_fit(event, birth_date, "Strict", 6))
        self.assertEqual(
            matching.matching_fit(event, birth_date, "Recommended", 6), "best"
        )

    def test_ages_are_labeled_only_as_the_listing_states_them(self) -> None:
        for description, expected in (
            ("For ages 18 to 36 months.", "1½ - 3 years"),
            ("For ages 3 to 5 years.", "3 - 5 years"),
            ("For friends 5 and under.", "0 - 5 years"),
            ("For ages 0 to 18 months, then ages 2 to 5 years.", ""),
            ("Children 8 and under must be with an adult.", ""),
            ("All ages welcome!", "All ages"),
            ("Songs and stories.", ""),
        ):
            with self.subTest(description=description):
                self.assertEqual(
                    matching.stated_ages(
                        make_event(title="Library Program", description=description)
                    ),
                    expected,
                )

    def test_a_canceled_event_keeps_its_fit_but_does_not_match(
        self,
    ) -> None:
        cases = (
            (
                make_event(description="For babies and toddlers with caregivers."),
                date(2023, 5, 17),
                "Strict",
                "best",
            ),
            (
                make_event(
                    title="Baby Activities for Parents",
                    description="Learn how to support your child.",
                ),
                date(2025, 11, 17),
                "Recommended",
                None,
            ),
            (
                make_event(
                    title="Cancelled: Baby Storytime",
                    description="For babies and toddlers with caregivers.",
                ),
                date(2023, 5, 17),
                "Recommended",
                "best",
            ),
        )
        for event, birth_date, mode, expected in cases:
            with self.subTest(title=event.title, mode=mode):
                self.assertEqual(
                    matching.matching_fit(event, birth_date, mode, 0), expected
                )
                self.assertIs(
                    matching.event_matches(event, birth_date, mode, 0),
                    expected is not None and not event.title.startswith("Cancelled"),
                )

    def test_children_number_range_without_age_words_or_units_has_no_age_fit(
        self,
    ) -> None:
        self.assertIsNone(
            matching._explicit_age_fit("We welcome children 1 to 2 p.m.", 18)
        )
