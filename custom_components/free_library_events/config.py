"""Config-entry normalization for Free Library Events."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any

import probatio
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from homeassistant.util.location import distance

from .const import (
    CONF_AGE_LEEWAY,
    CONF_BIRTH_DATE,
    CONF_BRANCHES,
    CONF_CALENDAR_DURATION,
    CONF_CHILD_NAME,
    CONF_EXTRA_FAVORITES,
    CONF_FILTER_MODE,
    CONF_LONGEST_WALK,
    CONF_PUBLISH_WEBCAL,
    CONF_SCAN_INTERVAL,
    CONF_WEBCAL_NAME,
    CONF_WEBCAL_TOKEN,
    DEFAULT_AGE_LEEWAY,
    DEFAULT_CALENDAR_DURATION,
    DEFAULT_FILTER_MODE,
    DEFAULT_LONGEST_WALK,
    DEFAULT_SCAN_INTERVAL,
    MAX_AGE_LEEWAY,
    MAX_CALENDAR_DURATION,
    MAX_EXTRA_FAVORITES,
    MAX_LONGEST_WALK,
    MAX_SCAN_INTERVAL,
    MAX_WEBCAL_NAME_LENGTH,
    MIN_CALENDAR_DURATION,
    MIN_SCAN_INTERVAL,
    NAME,
)
from .model import (
    BRANCHES,
    FILTER_MODE_FITS,
    MAX_EVENT_TITLE_LENGTH,
    Branch,
    normalize_child_name,
    normalize_display_name,
)


def normalize_profile(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize required profile data."""

    if CONF_CHILD_NAME not in values:
        raise ValueError("child_name_required")
    if CONF_BIRTH_DATE not in values:
        raise ValueError("birth_date_required")
    child_name = normalize_child_name(values[CONF_CHILD_NAME])
    birth_value = values[CONF_BIRTH_DATE]
    if isinstance(birth_value, datetime):
        raise TypeError("invalid_birth_date")
    try:
        birth_date = (
            birth_value
            if isinstance(birth_value, date)
            else date.fromisoformat(str(birth_value))
        )
    except ValueError:
        raise ValueError("invalid_birth_date") from None
    if birth_date > dt_util.now().date():
        raise ValueError("birth_date_in_future")
    return {CONF_CHILD_NAME: child_name, CONF_BIRTH_DATE: birth_date.isoformat()}


def normalize_branches(values: Mapping[str, Any]) -> list[str]:
    """Require an explicit selection in directory order, even on first setup."""

    if CONF_BRANCHES not in values:
        raise ValueError("branch_required")
    raw_codes = values[CONF_BRANCHES]
    requested = (
        {str(code) for code in raw_codes}
        if isinstance(raw_codes, (list, tuple, set))
        else None
    )
    if requested is None or requested - BRANCHES.keys():
        raise ValueError("invalid_branches")
    branch_codes = [code for code in BRANCHES if code in requested]
    if not branch_codes:
        raise ValueError("branch_required")
    return branch_codes


def normalize_options(values: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize branch selection, behavior and WebCal settings."""

    filter_mode = str(values.get(CONF_FILTER_MODE, DEFAULT_FILTER_MODE))
    # Recommended now takes in everything the former Broad mode did.
    if filter_mode == "Broad":
        filter_mode = "Recommended"
    age_leeway = _normalize_integer(
        values.get(CONF_AGE_LEEWAY, DEFAULT_AGE_LEEWAY), "invalid_age_leeway"
    )
    longest_walk = _normalize_integer(
        values.get(CONF_LONGEST_WALK, DEFAULT_LONGEST_WALK), "invalid_longest_walk"
    )
    calendar_duration = _normalize_integer(
        values.get(CONF_CALENDAR_DURATION, DEFAULT_CALENDAR_DURATION),
        "invalid_calendar_duration",
    )
    scan_interval = _normalize_integer(
        values.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL), "invalid_scan_interval"
    )
    try:
        publish_webcal = cv.boolean(values.get(CONF_PUBLISH_WEBCAL, False))
    except probatio.Invalid:
        raise ValueError("invalid_config") from None
    webcal_name = values.get(CONF_WEBCAL_NAME, NAME)
    if not isinstance(webcal_name, str):
        raise TypeError("invalid_webcal_name")
    webcal_name = normalize_display_name(webcal_name, MAX_WEBCAL_NAME_LENGTH)
    if not webcal_name:
        raise ValueError("invalid_webcal_name")
    if filter_mode not in FILTER_MODE_FITS:
        raise ValueError("invalid_filter_mode")
    if not MIN_CALENDAR_DURATION <= calendar_duration <= MAX_CALENDAR_DURATION:
        raise ValueError("invalid_calendar_duration")
    if not MIN_SCAN_INTERVAL <= scan_interval <= MAX_SCAN_INTERVAL:
        raise ValueError("invalid_scan_interval")
    if not 0 <= age_leeway <= MAX_AGE_LEEWAY:
        raise ValueError("invalid_age_leeway")
    if not 0 <= longest_walk <= MAX_LONGEST_WALK:
        raise ValueError("invalid_longest_walk")

    options = {
        CONF_BRANCHES: normalize_branches(values),
        CONF_FILTER_MODE: filter_mode,
        CONF_AGE_LEEWAY: age_leeway,
        CONF_LONGEST_WALK: longest_walk,
        CONF_EXTRA_FAVORITES: _normalize_favorites(
            values.get(CONF_EXTRA_FAVORITES, [])
        ),
        CONF_CALENDAR_DURATION: calendar_duration,
        CONF_SCAN_INTERVAL: scan_interval,
        CONF_PUBLISH_WEBCAL: publish_webcal,
        CONF_WEBCAL_NAME: webcal_name,
    }
    token = values.get(CONF_WEBCAL_TOKEN)
    if publish_webcal and isinstance(token, str) and token:
        options[CONF_WEBCAL_TOKEN] = token
    return options


def _normalize_favorites(value: object) -> list[str]:
    """Return typed program and library names without blanks or repeats."""

    if not isinstance(value, (list, tuple)):
        raise TypeError("invalid_extra_favorites")
    names = [
        normalize_display_name(name, MAX_EVENT_TITLE_LENGTH)
        for name in value
        if isinstance(name, str) and name.strip()
    ]
    if None in names or len(names) > MAX_EXTRA_FAVORITES:
        raise ValueError("invalid_extra_favorites")
    return list(dict.fromkeys(name for name in names if name))


def _normalize_integer(value: object, error: str) -> int:
    """Accept whole UI numbers without truncating fractions."""

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not value.is_integer())
    ):
        raise ValueError(error)
    return int(value)


def updated_entry_options(
    current_options: Mapping[str, Any], normalized_options: Mapping[str, Any]
) -> dict[str, Any]:
    """Preserve unrecognized options while replacing current owned values."""

    options = {**current_options, **normalized_options}
    if CONF_WEBCAL_TOKEN not in normalized_options:
        options.pop(CONF_WEBCAL_TOKEN, None)
    return options


def entry_config(
    entry_data: Mapping[str, Any], entry_option_values: Mapping[str, Any]
) -> dict[str, Any]:
    """Return effective config: the profile from data, behavior from options."""

    profile = normalize_profile(entry_data)
    options = normalize_options(entry_option_values)
    options.pop(CONF_WEBCAL_TOKEN, None)
    return {**profile, **options}


def selected_branches(config: Mapping[str, Any]) -> tuple[Branch, ...]:
    """Return configured branches in stable display order."""

    return tuple(BRANCHES[branch_code] for branch_code in config[CONF_BRANCHES])


def branch_distances(
    branches: Iterable[Branch], latitude: float, longitude: float
) -> dict[str, float]:
    """Return known straight-line distances in meters from the given point."""

    distances = {}
    for branch in branches:
        meters = distance(latitude, longitude, branch.latitude, branch.longitude)
        if meters is not None:
            distances[branch.code] = meters
    return distances
