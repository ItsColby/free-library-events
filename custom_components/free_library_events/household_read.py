"""Read the calendar and forecast that a render was told to use."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any, cast

from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .household import (
    CalendarEntry,
    DayOffRule,
    Household,
    find_days_off,
    parse_entries,
    parse_forecast,
)

_LOGGER = logging.getLogger(__name__)


async def _async_ask(
    hass: HomeAssistant,
    context: Context,
    entity_id: str,
    action: tuple[str, str, str],
    data: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Return one entity's list from a response action, or None without an answer."""

    domain, service, key = action
    try:
        response = await hass.services.async_call(
            domain,
            service,
            {"entity_id": entity_id, **data},
            blocking=True,
            context=context,
            return_response=True,
        )
        found = cast(dict[str, Any], response)[entity_id][key]
    except (HomeAssistantError, KeyError, TypeError) as err:
        _LOGGER.warning("Unable to read %s for the digest: %r", entity_id, err)
        return None
    return cast(list[dict[str, Any]], found)


async def _async_entries(
    hass: HomeAssistant, context: Context, entity_id: str, today: date, until: date
) -> tuple[CalendarEntry, ...] | None:
    def midnight(day: date) -> str:
        return datetime.combine(
            day, time.min, dt_util.get_default_time_zone()
        ).isoformat()

    raw = await _async_ask(
        hass,
        context,
        entity_id,
        ("calendar", "get_events", "events"),
        {
            "start_date_time": midnight(today - timedelta(days=365)),
            "end_date_time": midnight(until + timedelta(days=1)),
        },
    )
    return None if raw is None else parse_entries(raw)


async def _async_forecast(
    hass: HomeAssistant, context: Context, entity_id: str
) -> dict[date, tuple[str, float]]:
    state = hass.states.get(entity_id)
    features = int(state.attributes.get("supported_features", 0)) if state else 0
    kind = (
        "daily"
        if features & WeatherEntityFeature.FORECAST_DAILY
        else "twice_daily"
        if features & WeatherEntityFeature.FORECAST_TWICE_DAILY
        else None
    )
    if kind is None:
        _LOGGER.warning("%s offers no daily forecast for the digest", entity_id)
        return {}
    raw = await _async_ask(
        hass,
        context,
        entity_id,
        ("weather", "get_forecasts", "forecast"),
        {"type": kind},
    )
    return parse_forecast(raw or ())


async def async_read_household(
    hass: HomeAssistant,
    context: Context,
    *,
    calendar: str | None,
    weather: str | None,
    rules: tuple[DayOffRule, ...],
    today: date,
    week_end: date,
) -> Household:
    """Read what the render names; the email says when its calendar is missing."""

    # The email also names days off in the week after the one it lists.
    entries = (
        await _async_entries(
            hass, context, calendar, today, week_end + timedelta(days=7)
        )
        if calendar
        else ()
    )
    forecast = await _async_forecast(hass, context, weather) if weather else {}
    if entries is None:
        return Household(calendar_failed=True, forecast=forecast)
    return Household(
        entries=entries,
        busy=tuple(
            entry for entry in entries if not any(rule.marks(entry) for rule in rules)
        ),
        days_off=find_days_off(entries, rules),
        forecast=forecast,
    )
