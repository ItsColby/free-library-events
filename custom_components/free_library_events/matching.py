"""Age matching and fit classification for Free Library events."""

from __future__ import annotations

import re
from datetime import date

from .model import (
    ADULT_START_MONTHS,
    AGE_CATEGORY_ORDER,
    AGE_CATEGORY_WINDOWS,
    FILTER_MODE_FITS,
    Event,
    FitRank,
    age_in_months,
    event_is_active,
)

AGE_RANGE_RE = re.compile(
    r"\b(?:(?P<age_context>ages?|aged)|"
    r"children(?:\s+(?P<children_age_context>ages?|aged))?)\s*"
    r"(?P<low>\d{1,3})\s*"
    r"(?P<low_unit>months?|mos?|years?|yrs?)?\s*"
    r"(?:-|\u2013|to|through)\s*(?P<high>\d{1,3})"
    r"(?:\s*(?P<high_unit>months?|mos?|years?|yrs?))?\b",
    re.IGNORECASE,
)
_AGE_RANGE_OR_RE = re.compile(r"[ \t]+(?:old[ \t]+)?or[ \t]+", re.IGNORECASE)
_AGE_RANGE_LIST_END_RE = re.compile(
    r"[ \t]*(?:old\b[ \t]*)?"
    r"(?:(?:(?:are|is)[ \t]+(?:welcome|invited|eligible)"
    r"(?:[ \t]+to[ \t]+(?:attend|join|participate))?|"
    r"(?:can|may)[ \t]+(?:attend|join|participate))[ \t]*)?"
    r"(?=$|[.!?;\n]|\bor\b)",
    re.IGNORECASE,
)
NEWBORN_RANGE_RE = re.compile(
    r"\b(?:children\s+from\s+)?(?:newborns?|birth)\s*"
    r"(?:-|\u2013|to|through)\s*(?:age\s*)?(?P<high>\d{1,3})\s*"
    r"(?P<high_unit>months?|mos?|years?|yrs?)?\b",
    re.IGNORECASE,
)
AGE_AND_UNDER_RE = re.compile(
    r"\b(?:(?P<context>ages?|children|kids|friends|babies|toddlers|people)\s*)?"
    r"(?P<value>\d{1,3})\s*(?P<unit>months?|mos?|years?|yrs?)?\s+and under\b",
    re.IGNORECASE,
)
UNDER_AGE_RE = re.compile(
    r"\b(?:(?P<context>ages?|children|kids|friends|babies|toddlers|people)\s+)?"
    r"under\s+(?P<age_prefix>age\s+)?(?P<value>\d{1,3})\s*"
    r"(?P<unit>months?|mos?|years?|yrs?)?\b",
    re.IGNORECASE,
)
_MINIMUM_AGE_LEAD_RE = re.compile(
    r"\b(?:no|not|without)\s+(?:(?:children|kids|babies|toddlers|people|infants|one)\s+)?$",
    re.IGNORECASE,
)
_SUPERVISED_TRAIL_RE = re.compile(
    r"\W*(?:old\s+)?(?:unattended|alone|without|unaccompanied)\b", re.IGNORECASE
)
_ADULT_REQUIRED_TRAIL_RE = re.compile(
    r"[^\w.!?\n]*(?:old\s+)?(?:must|should|(?:will\s+)?needs?|requires?|(?:can|may)\s*not)\b"
    r"[^.!?\n]{0,40}"
    r"\b(?:adult|caregiver|parent|guardian|accompanied|unaccompanied|unattended|alone)\b",
    re.IGNORECASE,
)
_AGE_AND_UP_RE = re.compile(
    r"\b(?:age[sd]?|children|kids|teens)\s+(?P<value>\d{1,3})\s*"
    r"(?P<unit>months?|mos?|years?|yrs?)?\s*(?:old\s*)?"
    r"(?:\+|(?:(?:and|or)\s+|&\s*)(?:up|older|over|above)\b)"
    r"(?![^\w.!?\n]*(?:can|may)\b[^.!?\n]{0,40}\b(?:unattended|alone|without|unaccompanied)\b)"
    r"(?![^.!?\n]*\bbut\s+all\s+(?:ages\s+)?are\s+welcome\b)",
    re.IGNORECASE,
)


def _months_per_unit(unit: str | None) -> int:
    return 1 if unit and unit.lower().startswith("mo") else 12


def _is_broad_years_only_upper_limit(
    value: int, months_per_unit: int, child_months: float
) -> bool:
    """Detect upper limits too broad to establish an early-childhood fit."""

    return child_months < 36 and months_per_unit == 12 and value >= 6


def _has_age_range_evidence(match: re.Match[str]) -> bool:
    return any(
        match.group(field)
        for field in (
            "age_context",
            "children_age_context",
            "low_unit",
            "high_unit",
        )
    )


def _age_range_contains(match: re.Match[str], child_months: float) -> bool:
    low_unit = match.group("low_unit")
    high_unit = match.group("high_unit")
    low = int(match.group("low")) * _months_per_unit(low_unit or high_unit)
    upper = (int(match.group("high")) + 1) * _months_per_unit(high_unit or low_unit)
    return low <= child_months < upper


def _explicit_age_fit(text: str, child_months: float) -> FitRank | None:  # noqa: C901
    match = NEWBORN_RANGE_RE.search(text)
    if match:
        high_unit = match.group("high_unit")
        upper = (int(match.group("high")) + 1) * _months_per_unit(high_unit)
        return "best" if child_months < upper else "exclude"

    for match in AGE_RANGE_RE.finditer(text):
        if not _has_age_range_evidence(match):
            continue
        if _age_range_contains(match, child_months):
            return "best"
        current_range = match
        while connector := _AGE_RANGE_OR_RE.match(text, current_range.end()):
            alternative = AGE_RANGE_RE.match(text, connector.end())
            if (
                alternative is None
                or not _has_age_range_evidence(alternative)
                or not _AGE_RANGE_LIST_END_RE.match(text, alternative.end())
            ):
                break
            if _age_range_contains(alternative, child_months):
                return "best"
            current_range = alternative
        return "exclude"

    for match in AGE_AND_UNDER_RE.finditer(text):
        if not (match.group("context") or match.group("unit")):
            continue
        if _ADULT_REQUIRED_TRAIL_RE.match(text, match.end()):
            continue
        upper_value = int(match.group("value"))
        months_per_unit = _months_per_unit(match.group("unit"))
        upper = (upper_value + 1) * months_per_unit
        if child_months < upper:
            if _is_broad_years_only_upper_limit(
                upper_value, months_per_unit, child_months
            ):
                return "broad"
            return "best"
        return "exclude"

    for match in UNDER_AGE_RE.finditer(text):
        upper_unit = match.group("unit")
        if not (upper_unit or match.group("context") or match.group("age_prefix")):
            continue
        if _ADULT_REQUIRED_TRAIL_RE.match(text, match.end()):
            continue
        upper_value = int(match.group("value"))
        months_per_unit = _months_per_unit(upper_unit)
        upper = upper_value * months_per_unit
        if _MINIMUM_AGE_LEAD_RE.search(
            text, 0, match.start()
        ) and not _SUPERVISED_TRAIL_RE.match(text, match.end()):
            # "No children under 12" states a minimum age, not an upper limit;
            # "No children under 5 without an adult" lets a supervised child attend.
            if child_months < upper:
                return "exclude"
            continue
        if child_months < upper:
            if _is_broad_years_only_upper_limit(
                upper_value, months_per_unit, child_months
            ):
                return "broad"
            return "best"
        return "exclude"

    minimums = [
        int(match.group("value")) * _months_per_unit(match.group("unit"))
        for match in _AGE_AND_UP_RE.finditer(text)
    ]
    # An open-ended minimum rules younger children out but does not show a fit.
    return "exclude" if minimums and child_months < min(minimums) else None


_BABY_TERM = r"(?:bab(?:y|ies)|infants?)"
_AUDIENCE_CONTINUATION = (
    r"(?=\s*(?:$|[.,;:!?)]|(?:and|or|with|who|to|from|under|up to|ages?|aged|"
    r"can|may|will|enjoys?|loves?|explores?|learns?|plays?)\b))"
)
_BABY_PROGRAMS = (
    r"(?:story[ -]?(?:time|hour)|music|play(?:time|group)|rhymes?|bounce|yoga|"
    r"massage|sign(?:ing| language)|program|event|session|class|stories|songs|activities)"
)
_GROUP_TERMS = (
    ("Baby", _BABY_TERM),
    ("Toddler", r"(?:toddlers?|twos)"),
    ("Preschool", r"pre-?school(?:ers?)?"),
    ("School Age", r"school[ -]aged?"),
    ("Young Adult", r"teen(?:s|age(?:rs?)?)?"),
)
_ANY_GROUP = (
    rf"(?:{'|'.join(term for _, term in _GROUP_TERMS)})(?:\s+(?:children|kids))?"
)
_GROUP_PROGRAM = (
    rf"(?:{_BABY_PROGRAMS}|crafts?|games?|club|(?:process\s+)?art(?:\s+studio)?)"
)
_SENTENCE_START = r"(?:^|[.!?]\s+)"


def _program_title_pattern(term: str) -> re.Pattern[str]:
    return re.compile(
        rf"^(?!.*\bfor\s+(?:(?:the|their)\s+)?(?:parents?|caregivers?)\b)"
        rf"(?:family\s+)?(?:{_ANY_GROUP}\s*(?:,\s*(?:(?:and|or)\s+)?|"
        rf"(?:and|or|&|/)\s*))*{term}\b[^\n]*\b{_GROUP_PROGRAM}\b"
    )


def _audience_pattern(term: str) -> re.Pattern[str]:
    """Recognize an age group as participants, not just a topic."""

    if term == _BABY_TERM:
        # Baby wording also names companions and recognizable programs in prose.
        companion = r"(?:caregivers?|parents?|toddlers?)"
        conjunction = r"\s*(?:&|and|with|/)\s*"
        audience = term
        subject = (
            rf"(?:(?:your\s+)?{term}(?:{conjunction}(?:(?:their|a)\s+)?{companion})?"
            rf"|{companion}{conjunction}{term})"
        )
        eligibility = rf"for\s+{audience}"
        program = _BABY_PROGRAMS
        named_programs = (
            r"\b(?:baby\s*(?:&|and)\s*me|read,?\s+baby,?\s+read|lap[ -]sit)\b|"
        )
    else:
        audience = subject = rf"{term}(?:\s+(?:children|kids))?"
        eligibility = (
            rf"(?:for|open to)\s+(?:{_ANY_GROUP}(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+|\s*&\s*))*"
            rf"{audience}"
        )
        program = _GROUP_PROGRAM
        named_programs = ""
    return re.compile(
        rf"{named_programs}{_SENTENCE_START}(?:(?:(?:this|the|a|our)\s+)?{program}"
        rf"(?:\s+(?:(?:and|&)\s+)?{program})*\s+(?:(?:is|are)\s+)?)?"
        r"(?:(?:designed|intended|suitable|appropriate|recommended|perfect)\s+)?"
        rf"{eligibility}{_AUDIENCE_CONTINUATION}"
        rf"|{_SENTENCE_START}{subject}\s+"
        r"(?:(?:(?:are|is)\s+)?welcome|(?:can|may)\s+(?:attend|join|participate|enjoy))\b"
        rf"|{_SENTENCE_START}(?:bring|join us with)\s+(?:your\s+)?{audience}"
        rf"{_AUDIENCE_CONTINUATION}",
        re.MULTILINE,
    )


_GROUP_AUDIENCES = tuple(
    (category, _audience_pattern(term), _program_title_pattern(term))
    for category, term in _GROUP_TERMS
)


def _age_span(low: int, high: int) -> str:
    """Label a range of months in the unit both ends read naturally in."""

    if high % 12 or low % 6 or low == 6:
        return f"{low} - {high} months"

    def years(months: int) -> str:
        whole, rest = divmod(months, 12)
        return f"{whole}½" if rest == 6 else f"{months / 12:g}"

    return f"{years(low)} - {years(high)} years"


def stated_ages(event: Event) -> str:
    """Return the ages the listing itself states, or nothing when it states none."""

    text = f"{event.title} {event.description}"
    if match := NEWBORN_RANGE_RE.search(text):
        unit = _months_per_unit(match.group("high_unit"))
        return _age_span(0, int(match.group("high")) * unit)
    ranges = [m for m in AGE_RANGE_RE.finditer(text) if _has_age_range_evidence(m)]
    if ranges:
        if len(ranges) > 1:
            return ""
        low_unit, high_unit = ranges[0].group("low_unit", "high_unit")
        return _age_span(
            int(ranges[0].group("low")) * _months_per_unit(low_unit or high_unit),
            int(ranges[0].group("high")) * _months_per_unit(high_unit or low_unit),
        )
    for match in AGE_AND_UNDER_RE.finditer(text):
        if (
            match.group("context") or match.group("unit")
        ) and not _ADULT_REQUIRED_TRAIL_RE.match(text, match.end()):
            unit = _months_per_unit(match.group("unit"))
            return _age_span(0, int(match.group("value")) * unit)
    return (
        "All ages"
        if re.search(
            r"\bfor all ages\b|\b(?:kids|children) of all ages\b"
            r"|\ball ages (?:are )?welcome\b|\beven the littlest\b",
            text,
            re.IGNORECASE,
        )
        else ""
    )


def _nearby_age_fit(
    text: str, child_months: float, leeway_months: int
) -> FitRank | None:
    """Return the fit of stated ages that miss the child's own age."""

    nearby = {
        _explicit_age_fit(text, max(0.0, child_months + shift))
        for shift in range(-leeway_months, leeway_months + 1)
    }
    if nearby & {"best", "broad"}:
        return "good"
    return None if None in nearby else "exclude"


def classify_event(event: Event, birth_date: date, leeway_months: int = 0) -> FitRank:
    """Classify age fit on the event date.

    The leeway keeps an event whose stated ages the child is that close to, on either
    side. It never widens the library's own age categories.
    """

    if event.event_date < birth_date:
        return "exclude"
    title_text = event.title.lower()
    description_text = event.description.lower()
    text = f"{title_text} {description_text}"
    child_months = age_in_months(birth_date, event.event_date)
    explicit = _explicit_age_fit(text, child_months)
    if explicit == "exclude" and leeway_months:
        explicit = _nearby_age_fit(text, child_months, leeway_months)
    if explicit is not None:
        return explicit

    if any(
        category in event.age_categories and minimum <= child_months < maximum
        for category, minimum, maximum in AGE_CATEGORY_WINDOWS
    ):
        return "best"

    audience_text = f"{title_text}\n{description_text}"
    for category, pattern, program_title in _GROUP_AUDIENCES:
        _, minimum, maximum = AGE_CATEGORY_WINDOWS[AGE_CATEGORY_ORDER[category]]
        if minimum <= child_months < maximum and (
            pattern.search(audience_text) or program_title.search(title_text)
        ):
            return "best"

    if child_months < 36 and any(
        term in text
        for term in ("smallest kiddo", "youngest children", "littlest littles")
    ):
        return "good"

    if child_months < ADULT_START_MONTHS and any(
        term in text
        for term in (
            "all children can",
            "all children are welcome",
            "all kids can",
            "all kids are welcome",
        )
    ):
        return "good"

    if (
        child_months < ADULT_START_MONTHS
        and any(
            term in text
            for term in (
                "kids of all ages",
                "children of all ages",
                "all ages are welcome",
                "all ages welcome",
            )
        )
        and any(term in text for term in ("kid", "child", "family", "littlest"))
    ):
        return "good"

    if child_months < 72 and ("range of ages" in text or "playgroup" in text):
        return "possible"

    return "exclude"


def include_fit(fit: FitRank, filter_mode: str) -> bool:
    return fit in FILTER_MODE_FITS[filter_mode]


def matching_fit(
    event: Event, birth_date: date, filter_mode: str, leeway_months: int
) -> FitRank | None:
    """Return the age fit of an event the filter includes, else None."""

    fit = classify_event(
        event, birth_date, leeway_months if filter_mode == "Recommended" else 0
    )
    return fit if include_fit(fit, filter_mode) else None


def event_matches(
    event: Event, birth_date: date, filter_mode: str, leeway_months: int
) -> bool:
    """Return whether an active event passes the configured age filter."""

    return (
        event_is_active(event)
        and matching_fit(event, birth_date, filter_mode, leeway_months) is not None
    )
