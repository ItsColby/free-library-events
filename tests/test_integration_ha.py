"""Home Assistant integration tests for Free Library Events."""

from __future__ import annotations

import asyncio
import json
import threading
import types
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import probatio
import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import CalendarEvent
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.const import CONF_API_KEY, STATE_UNAVAILABLE
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import (
    REQUEST_REFRESH_DEFAULT_COOLDOWN,
    UpdateFailed,
)
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMockResponse
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.free_library_events import (
    _async_render_digest,
    async_migrate_entry,
)
from custom_components.free_library_events import (
    async_setup_entry as native_setup_entry,
)
from custom_components.free_library_events.api import (
    OFFICIAL_EVENT_TYPES,
    SOURCE_ERROR_INVALID_FEED,
    SOURCE_ERROR_PARSE_FAILED,
    SOURCE_ERROR_REQUEST_FAILED,
    SOURCE_ERROR_UNEXPECTED,
    BranchFeed,
    LibraryApiError,
    LibraryClient,
)
from custom_components.free_library_events.calendar import LibraryCalendar
from custom_components.free_library_events.calendar_data import (
    build_calendar_items,
)
from custom_components.free_library_events.config import (
    entry_config,
    normalize_options,
    normalize_profile,
)
from custom_components.free_library_events.config_flow import (
    FreeLibraryEventsOptionsFlow,
)
from custom_components.free_library_events.const import (
    ATTR_CALENDAR,
    ATTR_DAYS_OFF,
    ATTR_EMBED_IMAGES,
    ATTR_FORCE_REFRESH,
    ATTR_PROGRAMS,
    ATTR_WEATHER,
    CONF_AGE_LEEWAY,
    CONF_BIRTH_DATE,
    CONF_BRANCHES,
    CONF_CALENDAR_DURATION,
    CONF_CHILD_NAME,
    CONF_DIGEST_ROUTES,
    CONF_EXTRA_FAVORITES,
    CONF_FILTER_MODE,
    CONF_LONGEST_WALK,
    CONF_PUBLISH_WEBCAL,
    CONF_SCAN_INTERVAL,
    CONF_WEBCAL_NAME,
    CONF_WEBCAL_TOKEN,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
    MAX_AGE_LEEWAY,
    MAX_CALENDAR_DURATION,
    MAX_LONGEST_WALK,
    MAX_SCAN_INTERVAL,
    MAX_WEBCAL_NAME_LENGTH,
    MIN_CALENDAR_DURATION,
    MIN_SCAN_INTERVAL,
    SERVICE_RENDER_DIGEST,
)
from custom_components.free_library_events.coordinator import LibraryData
from custom_components.free_library_events.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.free_library_events.digest import (
    build_digest,
    select_digest_events,
)
from custom_components.free_library_events.email_images import (
    EMAIL_IMAGE_DIRECTORY,
    DownloadedImage,
    ImageDownloadBatch,
    StoredImageBundle,
    store_downloaded_images,
)
from custom_components.free_library_events.matching import classify_event
from custom_components.free_library_events.model import (
    BRANCHES,
    Branch,
    DescriptionLink,
    Event,
    event_identity,
)
from custom_components.free_library_events.sensor import (
    LibraryStatusSensor,
    _next_projection_deadline,
)
from custom_components.free_library_events.webcal import (
    WEBCAL_PATH,
    render_icalendar,
    webcal_subscription_urls,
)
from tests.support import (
    BEHAVIOR_INPUT,
    PROFILE_INPUT,
    USER_INPUT,
    make_config_entry,
    make_coordinator,
    make_event,
    parsed_feed,
)

LOCAL_TIME_ZONE = ZoneInfo("America/New_York")
AFTER_REFRESH_COOLDOWN = timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN + 1)


async def test_user_flow_creates_single_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    form = result["data_schema"]
    assert form(PROFILE_INPUT)[CONF_BRANCHES] == []
    assert form(PROFILE_INPUT | {CONF_BRANCHES: list(BRANCHES)})[CONF_BRANCHES] == list(
        BRANCHES
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], PROFILE_INPUT | {CONF_BRANCHES: []}
    )
    assert result["errors"] == {"base": "branch_required"}

    with patch(
        "custom_components.free_library_events.async_setup_entry",
        new_callable=AsyncMock,
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            PROFILE_INPUT | {CONF_BRANCHES: ["LBH"]},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Free Library Events"
    assert result["data"] == PROFILE_INPUT
    assert result["options"] == {CONF_BRANCHES: ["LBH"]}


_MATRIX = "https://api.heigit.org/openrouteservice/v2/matrix"


def _distances(*, seconds=None, **values):
    result = {"distances": [[values.get(code, 9500) for code in BRANCHES]]}
    if seconds is not None:
        result["durations"] = [[seconds.get(code) for code in BRANCHES]]
    return result


@pytest.mark.parametrize(
    "units,expected",
    [
        (US_CUSTOMARY_SYSTEM, "Walk 0.8mi 16m · Drive 1.0mi 6m"),
        (METRIC_SYSTEM, "Walk 1.2km 16m · Drive 1.6km 6m"),
    ],
)
async def test_branch_picker_uses_home_and_keeps_selection(
    hass: HomeAssistant, aioclient_mock, units, expected: str
) -> None:
    key = "synthetic-key"
    entry = make_config_entry(
        options={CONF_BRANCHES: ["AND", "CEN"], CONF_API_KEY: key}
    )
    entry.add_to_hass(hass)
    hass.config.units = units
    aioclient_mock.post(
        f"{_MATRIX}/foot-walking",
        json=_distances(
            PCI=1249, CEN=1248, AND=None, seconds={"CEN": 959.5, "AND": 300}
        ),
    )
    aioclient_mock.post(
        f"{_MATRIX}/driving-car",
        json=_distances(PCI=1000, CEN=1632, AND=0, seconds={"CEN": 360}),
    )
    result = await _open_options_step(hass, entry, "branches")
    assert result["last_step"] is True
    schema = result["data_schema"]
    config = schema.schema[CONF_BRANCHES].config
    assert config["mode"] == "list" and config["multiple"]
    choices = config["options"]
    assert [item["value"] for item in choices[:2]] == ["CEN", "PCI"]
    assert len(choices) == len(BRANCHES)
    assert {item["value"] for item in choices} == set(BRANCHES)
    assert " ".join(choices[0]["label"].split()) == f"Parkway Central · {expected}"
    assert choices[-1]["value"] == "AND"
    assert "Walk — · Drive 0.0" in " ".join(choices[-1]["label"].split())
    assert schema({}) == {CONF_BRANCHES: ["AND", "CEN"]}
    assert aioclient_mock.call_count == 2
    for _, url, body, headers in aioclient_mock.mock_calls:
        assert headers["Authorization"] == key and not url.query
        assert body["sources"] == [0] and body["metrics"] == ["distance", "duration"]
        assert body["locations"][0] == [hass.config.longitude, hass.config.latitude]
        destinations = [body["locations"][i] for i in body["destinations"]]
        assert destinations == [[b.longitude, b.latitude] for b in BRANCHES.values()]
    manager = hass.config_entries.options
    result = await manager.async_configure(result["flow_id"], {CONF_BRANCHES: []})
    assert result["errors"] == {"base": "branch_required"}
    assert result["data_schema"].schema[CONF_BRANCHES].config == config
    assert aioclient_mock.call_count == 2
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as reload_entry:
        result = await manager.async_configure(result["flow_id"], schema({}))
        await hass.async_block_till_done()
        reload_entry.assert_not_awaited()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_BRANCHES] == ["AND", "CEN"]
    assert entry.options[CONF_API_KEY] == key
    assert set(entry.options) <= set(BEHAVIOR_INPUT) | {
        CONF_API_KEY,
        CONF_AGE_LEEWAY,
        CONF_EXTRA_FAVORITES,
        CONF_LONGEST_WALK,
        CONF_PUBLISH_WEBCAL,
        CONF_WEBCAL_NAME,
    }
    assert entry.data == PROFILE_INPUT


@pytest.mark.parametrize(
    "walking",
    [
        {"status": 403},
        {"status": 429},
        {"exc": TimeoutError()},
        {"text": "invalid"},
        {"json": {"distances": [[1]]}},
        {"text": " " * 65536 + json.dumps(_distances())},
    ],
)
async def test_missing_walks_never_hide_driving_or_shift_destinations(
    hass: HomeAssistant, aioclient_mock, walking
) -> None:
    entry = make_config_entry(options={CONF_API_KEY: "test-key"})
    entry.add_to_hass(hass)
    aioclient_mock.post(f"{_MATRIX}/foot-walking", **walking)
    aioclient_mock.post(
        f"{_MATRIX}/driving-car", json=_distances(AND=-4, PCI=True, CEN=1900)
    )
    result = await _open_options_step(hass, entry, "branches")
    choices = result["data_schema"].schema[CONF_BRANCHES].config["options"]
    labels = {item["value"]: " ".join(item["label"].split()) for item in choices}
    assert list(labels) == list(BRANCHES)
    assert "Walk — · Drive 1.9km" in labels["CEN"]
    assert all("Walk — · Drive —" in labels[code] for code in ("AND", "PCI"))


async def test_walk_limit_keeps_selections_and_only_saves_checked_branches(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = make_config_entry(
        options={CONF_BRANCHES: ["AND", "CEN"], CONF_API_KEY: "test-key"}
    )
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await _open_options_step(hass, entry, "walking")
    assert result["data_schema"]({}) == {"walk_minutes": 20}
    assert aioclient_mock.call_count == 0
    seconds = {
        "AND": 3601,
        "CEN": None,
        "PCI": 900,
        "SWK": 900.1,
        "WYO": True,
        "IND": -1,
    }
    aioclient_mock.post(f"{_MATRIX}/foot-walking", json=_distances(seconds=seconds))
    aioclient_mock.post(f"{_MATRIX}/driving-car", status=503)
    result = await manager.async_configure(result["flow_id"], {"walk_minutes": 15})
    schema = result["data_schema"]
    choices = schema.schema[CONF_BRANCHES].config["options"]
    assert {choice["value"] for choice in choices} == {"PCI", "AND", "CEN"}
    assert "1h1m" in choices[0]["label"]
    assert schema({})[CONF_BRANCHES] == ["AND", "CEN"]
    result = await manager.async_configure(result["flow_id"], {CONF_BRANCHES: []})
    assert result["errors"] == {"base": "branch_required"}
    assert result["data_schema"].schema[CONF_BRANCHES].config["options"] == choices
    await manager.async_configure(result["flow_id"], {CONF_BRANCHES: ["CEN", "PCI"]})
    assert set(entry.options[CONF_BRANCHES]) == {"CEN", "PCI"}
    assert "walk_minutes" not in entry.options
    assert aioclient_mock.call_count == 2


async def test_unusable_walk_times_restore_all_choices_without_losing_distances(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = make_config_entry(options={CONF_API_KEY: "test-key"})
    entry.add_to_hass(hass)
    aioclient_mock.post(
        f"{_MATRIX}/foot-walking", json={**_distances(), "durations": [[60]]}
    )
    aioclient_mock.post(f"{_MATRIX}/driving-car", status=503)
    result = await _open_options_step(hass, entry, "walking")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"walk_minutes": 20}
    )
    choices = result["data_schema"].schema[CONF_BRANCHES].config["options"]
    assert len(choices) == len(BRANCHES)
    assert "Walk 9.5km · Drive —" in " ".join(choices[0]["label"].split())
    assert "Showing all" in result["description_placeholders"]["routes"]


async def test_route_key_preview_and_removal(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = make_config_entry(options={"future": True})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    key = "synthetic-key"
    result = await _open_options_step(hass, entry, "routes")
    assert result["data_schema"].schema[CONF_API_KEY].config["type"] == "password"
    translations = await async_get_translations(hass, "en", "options", {DOMAIN})
    description = translations[f"component.{DOMAIN}.options.step.routes.description"]
    rendered = description.format_map(result["description_placeholders"])
    assert "](https://account.heigit.org/)" in rendered
    result = await manager.async_configure(result["flow_id"], {CONF_API_KEY: " "})
    assert result["errors"] == {CONF_API_KEY: "invalid_key"}
    assert aioclient_mock.call_count == 0
    aioclient_mock.post(f"{_MATRIX}/foot-walking", json=_distances())
    aioclient_mock.post(f"{_MATRIX}/driving-car", json=_distances())
    result = await manager.async_configure(result["flow_id"], {CONF_API_KEY: key})
    assert result["step_id"] == "branches"
    assert CONF_API_KEY not in entry.options
    assert key not in repr(result["description_placeholders"])
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as reload_entry:
        result = await manager.async_configure(
            result["flow_id"], result["data_schema"]({})
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_API_KEY] == key
        assert entry.options[CONF_DIGEST_ROUTES] is True
        assert CONF_API_KEY not in entry_config(entry.data, entry.options)
        result = await _open_options_step(hass, entry, "routes")
        assert CONF_API_KEY not in result["data_schema"]({})
        await manager.async_configure(result["flow_id"], {"remove_key": True})
        await hass.async_block_till_done()
        reload_entry.assert_not_awaited()
    assert CONF_API_KEY not in entry.options
    assert CONF_DIGEST_ROUTES not in entry.options
    assert entry.options["future"]
    assert aioclient_mock.call_count == 2


async def test_failed_key_replacement_preserves_existing_key_and_picker(
    hass: HomeAssistant, aioclient_mock
) -> None:
    entry = make_config_entry(options={CONF_API_KEY: "old-key"})
    entry.add_to_hass(hass)
    aioclient_mock.post(f"{_MATRIX}/foot-walking", status=401)
    aioclient_mock.post(f"{_MATRIX}/driving-car", status=503)
    result = await _open_options_step(hass, entry, "routes")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_API_KEY: "bad-key"}
    )
    assert result["errors"] == {"base": "routes_unavailable"}
    assert entry.options[CONF_API_KEY] == "old-key"
    hass.config_entries.options.async_abort(result["flow_id"])
    result = await _open_options_step(hass, entry, "branches")
    schema = result["data_schema"]
    assert [
        item["label"] for item in schema.schema[CONF_BRANCHES].config["options"]
    ] == [b.name for b in BRANCHES.values()]
    assert schema({})[CONF_BRANCHES] == entry.options[CONF_BRANCHES]
    assert "unavailable" in result["description_placeholders"]["routes"]


async def test_route_lookup_aborts_on_concurrent_change(hass: HomeAssistant) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)
    result = await _open_options_step(hass, entry, "routes")
    updated = {CONF_BRANCHES: ["WYO"]}

    async def update(*_):
        hass.config_entries.async_update_entry(entry, options=updated)
        return {"CEN": 1.0}, {}

    with patch(
        "custom_components.free_library_events.config_flow.async_branch_routes",
        side_effect=update,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_API_KEY: "new-key"}
        )
    assert result["reason"] == "options_changed"
    assert entry.options == updated


async def test_branch_review_does_not_overwrite_a_newer_selection(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await _open_options_step(hass, entry, "branches")
    updated = {CONF_BRANCHES: ["WYO"]}
    hass.config_entries.async_update_entry(entry, options=updated)
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as reload_entry:
        result = await manager.async_configure(
            result["flow_id"], {CONF_BRANCHES: ["PCI"]}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "options_changed"
        reload_entry.assert_not_awaited()
    assert entry.options == updated


async def test_branch_change_reloads_only_selected_feeds(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    token = "synthetic-branch-subscription"
    entry = make_config_entry(
        options={
            CONF_BRANCHES: ["PCI"],
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
            "future_option": True,
        }
    )
    entry.add_to_hass(hass)

    async def fetch(branch, age_category):
        return parsed_feed(_baby_storytime(branch, age_category))

    with (
        patch.object(LibraryClient, "async_fetch_feed", side_effect=fetch) as feeds,
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime(2026, 7, 20, 12, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert {call.args[0].code for call in feeds.await_args_list} == {"PCI"}
        feeds.reset_mock()
        result = await _open_options_step(hass, entry, "branches")
        assert result["data_schema"]({}) == {CONF_BRANCHES: ["PCI"]}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_BRANCHES: []}
        )
        assert result["errors"] == {"base": "branch_required"}
        assert entry.options[CONF_BRANCHES] == ["PCI"]
        feeds.assert_not_awaited()
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_BRANCHES: ["AND", "WYO"]}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert entry.options[CONF_BRANCHES] == ["AND", "WYO"]
        assert entry.options["future_option"] is True
        assert {call.args[0].code for call in feeds.await_args_list} == {"AND", "WYO"}
        calendar = hass.states.get("calendar.free_library_events_calendar")
        assert calendar.attributes["location"].startswith("Andorra Library")
        digest = await _render_digest(hass, {ATTR_FORCE_REFRESH: False})
        assert digest["metadata"]["source_counts"] == {
            "Andorra Library": 1,
            "Wyoming Library": 1,
        }
        client = await hass_client_no_auth()
        response = await client.get(WEBCAL_PATH.format(token=token))
        content = await response.text()
        assert "Andorra Library" in content and "Wyoming Library" in content
        assert "Philadelphia City Institute" not in content


async def test_migration_moves_only_branches(hass: HomeAssistant) -> None:
    options = {CONF_FILTER_MODE: "Strict", "future_option": True}
    data = PROFILE_INPUT | {"future_profile": True}
    selection = {CONF_BRANCHES: ["IND", "PCI"]}
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data | selection,
        options=options,
        version=1,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == CONFIG_ENTRY_MINOR_VERSION
    assert entry.data == data
    assert entry.options == options | selection
    assert await async_migrate_entry(hass, entry)


@pytest.mark.parametrize("branches", ([], ["UNKNOWN"]))
async def test_invalid_migration_keeps_original_entry(
    hass: HomeAssistant, branches: list[str]
) -> None:
    data = PROFILE_INPUT | {CONF_BRANCHES: branches}
    entry = MockConfigEntry(domain=DOMAIN, data=data, version=1, minor_version=3)
    entry.add_to_hass(hass)
    assert not await async_migrate_entry(hass, entry)
    assert entry.minor_version == 3
    assert entry.data == data
    assert not entry.options


@pytest.mark.parametrize("changed", (True, False), ids=("changed", "unchanged"))
async def test_reconfigure_flow_reloads_only_changed_profile(
    hass: HomeAssistant, changed: bool
) -> None:
    future_fields = {"future_profile": {"enabled": True}} if changed else {}
    entry = make_config_entry(
        data=PROFILE_INPUT | future_fields, options=BEHAVIOR_INPUT
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert CONF_BRANCHES not in result["data_schema"].schema

    updated_profile = PROFILE_INPUT
    if changed:
        updated_profile = PROFILE_INPUT | {
            CONF_CHILD_NAME: "Jordan",
        }
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], updated_profile
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == updated_profile | future_fields
    assert entry.options == BEHAVIOR_INPUT
    if changed:
        schedule_reload.assert_called_once_with(entry.entry_id)
    else:
        schedule_reload.assert_not_called()


async def test_user_flow_rejects_duplicate_entry(hass: HomeAssistant) -> None:
    make_config_entry().add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_options_flow_enables_and_rotates_webcal_feed(
    hass: HomeAssistant,
) -> None:
    future_option = {"future_behavior": {"enabled": True}}
    entry = make_config_entry(
        data=PROFILE_INPUT, options=BEHAVIOR_INPUT | future_option
    )
    entry.add_to_hass(hass)
    hass.config.external_url = "https://ha.example.test"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"
    assert result["menu_options"] == ["branches", "routes", "behavior", "webcal"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "webcal"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "webcal"

    first_token = "first-synthetic-subscription-token"
    with patch(
        "custom_components.free_library_events.config_flow.token_urlsafe",
        return_value=first_token,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_PUBLISH_WEBCAL: True,
                CONF_WEBCAL_NAME: "Neighborhood Library Events",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "webcal_url"
    assert result["description_placeholders"] == {
        "http_url": (
            "https://ha.example.test/api/free_library_events/calendar/"
            f"{first_token}.ics"
        ),
        "webcal_url": (
            "webcal://ha.example.test/api/free_library_events/calendar/"
            f"{first_token}.ics"
        ),
        "url_scope": "This URL uses an external or cloud Home Assistant address. Your calendar service must be able to reach that address; the URL has not been tested from outside your network.",
    }
    assert entry.options == BEHAVIOR_INPUT | future_option

    entry.runtime_data = Mock(source_result_count=2)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PUBLISH_WEBCAL] is True
    assert entry.options[CONF_WEBCAL_TOKEN] == first_token
    assert entry.options[CONF_WEBCAL_NAME] == "Neighborhood Library Events"
    assert entry.options["future_behavior"] == future_option["future_behavior"]

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [
        "branches",
        "routes",
        "behavior",
        "webcal",
        "regenerate_webcal",
    ]
    option_translations = await async_get_translations(hass, "en", "options", {DOMAIN})
    menu_prefix = f"component.{DOMAIN}.options.step.init.menu_options."
    assert all(
        option_translations.get(f"{menu_prefix}{option}", "").strip()
        for option in result["menu_options"]
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "regenerate_webcal"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "regenerate_webcal"

    second_token = "second-synthetic-subscription-token"
    with patch(
        "custom_components.free_library_events.config_flow.token_urlsafe",
        return_value=second_token,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {},
        )
    assert second_token in result["description_placeholders"]["webcal_url"]
    assert first_token not in result["description_placeholders"]["webcal_url"]
    assert entry.options[CONF_WEBCAL_TOKEN] == first_token
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_WEBCAL_TOKEN] == second_token
    assert entry.options["future_behavior"] == future_option["future_behavior"]


@pytest.mark.parametrize("outcome", ("save", "cancel", "disable", "options", "profile"))
async def test_webcal_rotation_survives_url_recovery(
    hass: HomeAssistant, outcome: str
) -> None:
    old_token = "old-synthetic-recovery-token"
    new_token = "new-synthetic-recovery-token"
    original_options = {
        **BEHAVIOR_INPUT,
        CONF_PUBLISH_WEBCAL: True,
        CONF_WEBCAL_TOKEN: old_token,
        CONF_WEBCAL_NAME: "Library Events",
        "future_behavior": {"enabled": True},
    }
    entry = make_config_entry(data=PROFILE_INPUT, options=original_options)
    entry.add_to_hass(hass)
    result = await _open_options_step(hass, entry, "regenerate_webcal")
    retry_input = {
        CONF_PUBLISH_WEBCAL: True,
        CONF_WEBCAL_NAME: "Recovered Library Events",
    }
    with (
        patch(
            "custom_components.free_library_events.config_flow.token_urlsafe",
            return_value=new_token,
        ) as generate_token,
        patch.object(
            hass.config_entries, "async_reload", new_callable=AsyncMock
        ) as async_reload,
    ):
        with patch(
            "custom_components.free_library_events.webcal.get_url",
            side_effect=NoURLAvailableError,
        ):
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {}
            )
            assert result["step_id"] == "webcal"
            assert result["errors"] == {"base": "webcal_url_unavailable"}
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], retry_input
            )
            assert result["step_id"] == "webcal"
            assert result["errors"] == {"base": "webcal_url_unavailable"}
            assert old_token not in str(result)
            assert new_token not in str(result)
        assert entry.options == original_options

        if outcome == "options":
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_FILTER_MODE: "Strict"}
            )
        elif outcome == "profile":
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_CHILD_NAME: "Jordan"}
            )
        accepted_owner = (dict(entry.data), dict(entry.options))
        hass.config.external_url = "https://ha.example.test"
        if outcome == "disable":
            retry_input[CONF_PUBLISH_WEBCAL] = False
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], retry_input
        )

        if outcome in ("options", "profile"):
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == "options_changed"
            assert (entry.data, entry.options) == accepted_owner
        elif outcome == "disable":
            assert result["type"] is FlowResultType.CREATE_ENTRY
            assert entry.options[CONF_PUBLISH_WEBCAL] is False
            assert CONF_WEBCAL_TOKEN not in entry.options
        else:
            assert result["step_id"] == "webcal_url"
            assert new_token in result["description_placeholders"]["webcal_url"]
            assert old_token not in result["description_placeholders"]["webcal_url"]
            assert entry.options == original_options
            if outcome == "cancel":
                hass.config_entries.options.async_abort(result["flow_id"])
                assert entry.options == original_options
            else:
                result = await hass.config_entries.options.async_configure(
                    result["flow_id"], {}
                )
                assert result["type"] is FlowResultType.CREATE_ENTRY
                assert entry.options[CONF_WEBCAL_TOKEN] == new_token
                assert entry.options[CONF_WEBCAL_NAME] == retry_input[CONF_WEBCAL_NAME]
        async_reload.assert_not_awaited()
        generate_token.assert_called_once_with(32)
        assert entry.options["future_behavior"] == {"enabled": True}


@pytest.mark.parametrize("update", ("behavior", "profile"))
async def test_webcal_preview_rejects_competing_update(
    hass: HomeAssistant, update: str
) -> None:
    original_options = BEHAVIOR_INPUT | {"future_behavior": {"enabled": True}}
    entry = make_config_entry(data=PROFILE_INPUT, options=original_options)
    entry.add_to_hass(hass)
    hass.config.external_url = "https://ha.example.test"

    webcal_result = await _open_options_step(hass, entry, "webcal")
    with patch(
        "custom_components.free_library_events.config_flow.token_urlsafe",
        return_value="pending-synthetic-subscription-token",
    ):
        webcal_result = await hass.config_entries.options.async_configure(
            webcal_result["flow_id"],
            {
                CONF_PUBLISH_WEBCAL: True,
                CONF_WEBCAL_NAME: "Pending Library Events",
            },
        )
    assert webcal_result["step_id"] == "webcal_url"

    if update == "behavior":
        behavior_result = await _open_options_step(hass, entry, "behavior")
    else:
        updated_data = {**entry.data, CONF_CHILD_NAME: "Jordan"}
        hass.config_entries.async_update_entry(entry, data=updated_data)
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as async_reload:
        if update == "behavior":
            behavior_result = await hass.config_entries.options.async_configure(
                behavior_result["flow_id"], {CONF_FILTER_MODE: "Strict"}
            )
            assert behavior_result["type"] is FlowResultType.CREATE_ENTRY
            assert entry.data == PROFILE_INPUT
            assert entry.options[CONF_CALENDAR_DURATION] == 60
            assert entry.options[CONF_SCAN_INTERVAL] == 21600
            assert entry.options["future_behavior"] == {"enabled": True}
        webcal_result = await hass.config_entries.options.async_configure(
            webcal_result["flow_id"], {}
        )

    assert webcal_result["type"] is FlowResultType.ABORT
    assert webcal_result["reason"] == "options_changed"
    if update == "behavior":
        assert entry.options[CONF_FILTER_MODE] == "Strict"
        assert CONF_WEBCAL_TOKEN not in entry.options
        assert async_reload.await_count == 1
    else:
        assert entry.data == updated_data
        assert entry.options == original_options
        async_reload.assert_not_awaited()


@pytest.mark.parametrize(
    ("step", "user_input", "error", "limits"),
    (
        (
            "behavior",
            {CONF_CALENDAR_DURATION: 60.5},
            "invalid_calendar_duration",
            f"{MIN_CALENDAR_DURATION} to {MAX_CALENDAR_DURATION} minutes",
        ),
        (
            "behavior",
            {CONF_SCAN_INTERVAL: 900.5},
            "invalid_scan_interval",
            f"{MIN_SCAN_INTERVAL} to {MAX_SCAN_INTERVAL} seconds",
        ),
        (
            "behavior",
            {CONF_AGE_LEEWAY: 2.5},
            "invalid_age_leeway",
            f"0 to {MAX_AGE_LEEWAY} months",
        ),
        (
            "behavior",
            {CONF_LONGEST_WALK: 2.5},
            "invalid_longest_walk",
            f"0 to {MAX_LONGEST_WALK} minutes",
        ),
        (
            "webcal",
            {CONF_PUBLISH_WEBCAL: False, CONF_WEBCAL_NAME: " "},
            "invalid_webcal_name",
            f"1\N{EN DASH}{MAX_WEBCAL_NAME_LENGTH} characters",
        ),
    ),
)
async def test_options_error_text_states_the_limits_from_the_constants(
    hass: HomeAssistant,
    step: str,
    user_input: dict[str, Any],
    error: str,
    limits: str,
) -> None:
    entry = make_config_entry(data=PROFILE_INPUT, options=BEHAVIOR_INPUT)
    entry.add_to_hass(hass)

    result = await _open_options_step(hass, entry, step)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )

    assert result["errors"] == {"base": error}
    translations = await async_get_translations(hass, "en", "options", [DOMAIN])
    text = translations[f"component.{DOMAIN}.options.error.{error}"]
    assert limits in text.format_map(result["description_placeholders"])
    if step == "webcal":
        helper = translations[
            f"component.{DOMAIN}.options.step.webcal.data_description.webcal_name"
        ]
        assert limits in helper.format_map(result["description_placeholders"])


@pytest.mark.parametrize("publish", (True, False), ids=("enable", "disable"))
async def test_options_flow_with_no_webcal_url(
    hass: HomeAssistant, publish: bool
) -> None:
    options = BEHAVIOR_INPUT
    if not publish:
        options = BEHAVIOR_INPUT | {
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: "disabled-synthetic-subscription-token",
            CONF_WEBCAL_NAME: "Neighborhood Library Events",
            "future_behavior": {"enabled": True},
        }
    entry = make_config_entry(data=PROFILE_INPUT, options=options)
    entry.add_to_hass(hass)

    with patch(
        "custom_components.free_library_events.webcal.get_url",
        side_effect=NoURLAvailableError,
    ):
        result = await _open_options_step(hass, entry, "webcal")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_PUBLISH_WEBCAL: publish,
                CONF_WEBCAL_NAME: "Neighborhood Library Events",
            },
        )

    if publish:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "webcal"
        assert result["errors"] == {"base": "webcal_url_unavailable"}
        translations = await async_get_translations(hass, "en", "options", [DOMAIN])
        helper = translations[
            f"component.{DOMAIN}.options.step.webcal.data_description.webcal_name"
        ]
        assert str(MAX_WEBCAL_NAME_LENGTH) in helper.format_map(
            result["description_placeholders"]
        )
        assert entry.options == options
    else:
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_PUBLISH_WEBCAL] is False
        assert entry.options["future_behavior"] == {"enabled": True}
    assert CONF_WEBCAL_TOKEN not in entry.options


def test_a_stored_broad_mode_becomes_recommended() -> None:
    config = entry_config(PROFILE_INPUT, BEHAVIOR_INPUT | {CONF_FILTER_MODE: "Broad"})
    assert config[CONF_FILTER_MODE] == "Recommended"


async def test_the_last_extra_favorite_can_be_removed(hass: HomeAssistant) -> None:
    entry = make_config_entry(options={CONF_EXTRA_FAVORITES: ["Music with Sam"]})
    entry.add_to_hass(hass)

    result = await _open_options_step(hass, entry, "behavior")
    form = result["data_schema"]({})
    assert CONF_EXTRA_FAVORITES not in form
    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock):
        await hass.config_entries.options.async_configure(result["flow_id"], form)
        await hass.async_block_till_done()
    assert entry.options[CONF_EXTRA_FAVORITES] == []


def test_entry_config_enforces_non_ui_bounds() -> None:
    with pytest.raises(ValueError, match="invalid_calendar_duration"):
        entry_config(PROFILE_INPUT, {CONF_CALENDAR_DURATION: 5})
    with pytest.raises(ValueError, match="invalid_scan_interval"):
        entry_config(PROFILE_INPUT, {CONF_SCAN_INTERVAL: 30})


@pytest.mark.parametrize(
    ("key", "expected_error", "value"),
    [
        (key, expected_error, value)
        for key, expected_error, in_range_fraction in (
            (CONF_CALENDAR_DURATION, "invalid_calendar_duration", 60.5),
            (CONF_SCAN_INTERVAL, "invalid_scan_interval", 900.5),
        )
        for value in (None, True, float("inf"), float("nan"), in_range_fraction)
    ],
)
def test_behavior_rejects_non_integral_values(
    key: str, expected_error: str, value: object
) -> None:
    with pytest.raises(ValueError, match=expected_error):
        normalize_options(BEHAVIOR_INPUT | {key: value})


@pytest.mark.parametrize("value", (900, 900.0))
def test_behavior_accepts_integral_ui_values(value: object) -> None:
    options = normalize_options(BEHAVIOR_INPUT | {CONF_SCAN_INTERVAL: value})
    assert options[CONF_SCAN_INTERVAL] == 900
    assert isinstance(options[CONF_SCAN_INTERVAL], int)


def test_profile_rejects_datetime_birth_date_without_private_details() -> None:
    with pytest.raises(TypeError, match=r"^invalid_birth_date$"):
        normalize_profile(
            PROFILE_INPUT
            | {CONF_BIRTH_DATE: datetime(2025, 1, 15, tzinfo=LOCAL_TIME_ZONE)}
        )


def test_profile_and_webcal_validation_reject_unknown_or_unsafe_values() -> None:
    with pytest.raises(ValueError, match="child_name_required"):
        normalize_profile(
            {
                key: value
                for key, value in PROFILE_INPUT.items()
                if key != CONF_CHILD_NAME
            }
        )
    with pytest.raises(ValueError, match="invalid_branches"):
        normalize_options({CONF_BRANCHES: ["SWK", "UNKNOWN"]})
    with pytest.raises(ValueError, match="branch_required"):
        normalize_options({CONF_BRANCHES: []})
    with pytest.raises(ValueError, match="invalid_webcal_name"):
        normalize_options(BEHAVIOR_INPUT | {CONF_WEBCAL_NAME: " \n "})
    with pytest.raises(TypeError, match="invalid_webcal_name"):
        normalize_options(BEHAVIOR_INPUT | {CONF_WEBCAL_NAME: None})

    private_detail = "synthetic-private-birth-date"
    with pytest.raises(ValueError, match="invalid_birth_date") as invalid_birth_date:
        normalize_profile(PROFILE_INPUT | {CONF_BIRTH_DATE: private_detail})
    assert invalid_birth_date.value.__cause__ is None
    assert private_detail not in repr(invalid_birth_date.value)


@pytest.mark.parametrize("name", ("Library\x00Calendar", "Library\x7fCalendar"))
def test_calendar_name_rejects_ics_control_characters(name: str) -> None:
    with pytest.raises(ValueError, match="invalid_webcal_name"):
        normalize_options({CONF_WEBCAL_NAME: name})


def test_calendar_name_normalizes_whitespace_and_preserves_unicode() -> None:
    options = normalize_options(
        BEHAVIOR_INPUT | {CONF_WEBCAL_NAME: "  Bibliothèque\n\tCalendar  "}
    )

    assert options[CONF_WEBCAL_NAME] == "Bibliothèque Calendar"


@pytest.mark.parametrize("offset", (-2, 1))
async def test_unsupported_minor_version_entry_is_rejected(
    hass: HomeAssistant, offset: int
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=PROFILE_INPUT,
        version=1,
        minor_version=CONFIG_ENTRY_MINOR_VERSION + offset,
    )
    entry.add_to_hass(hass)

    assert not await async_migrate_entry(hass, entry)
    assert entry.minor_version == CONFIG_ENTRY_MINOR_VERSION + offset
    assert entry.data == PROFILE_INPUT


@pytest.mark.parametrize(
    ("local_now", "next_monday", "elapsed_minutes"),
    (
        ("2026-03-02T00:00", "2026-03-09", 167 * 60),
        ("2026-10-26T00:00", "2026-11-02", 169 * 60),
        ("2026-07-22T15:00", "2026-07-27", 105 * 60),
        ("2026-07-26T23:59", "2026-07-27", 1),
    ),
)
def test_status_projection_deadline_uses_local_monday_across_dst(
    local_now: str, next_monday: str, elapsed_minutes: int
) -> None:
    now = datetime.fromisoformat(local_now).replace(tzinfo=LOCAL_TIME_ZONE)
    deadline = _next_projection_deadline(now, LOCAL_TIME_ZONE)
    expected = datetime.fromisoformat(next_monday).replace(tzinfo=LOCAL_TIME_ZONE)
    assert deadline == expected
    assert deadline.astimezone(UTC) - now.astimezone(UTC) == timedelta(
        minutes=elapsed_minutes
    )


@pytest.mark.parametrize("birth_day", (20, 25))
async def test_setup_status_for_current_week_newborn(
    hass: HomeAssistant, birth_day: int
) -> None:
    await hass.config.async_set_time_zone("America/New_York")
    birth_date = date(2026, 10, birth_day)
    entry = make_config_entry(
        data=PROFILE_INPUT | {CONF_BIRTH_DATE: birth_date.isoformat()},
        options={CONF_BRANCHES: list(BRANCHES)},
    )
    entry.add_to_hass(hass)

    async def fetch_feed(branch, age_category, _coverage_end=None):
        events = tuple(
            make_event(
                title="Baby Storytime",
                event_date=event_date,
                start_time=time(10, 30),
                description="Stories for babies and caregivers.",
                link=f"https://example.test/events/{event_date.isoformat()}",
                image_url="",
                branch=branch,
                age_categories=(age_category,),
            )
            for event_date in (birth_date - timedelta(days=1), birth_date)
        )
        return parsed_feed(*events)

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_feed,
        ),
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime(2026, 10, birth_day, 12, tzinfo=LOCAL_TIME_ZONE),
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            return_value=Mock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    status = hass.states.get("sensor.free_library_events_status")
    assert status is not None
    assert status.state == "ok"
    assert status.attributes["current_age_coverage_complete"] is True
    assert status.attributes["supplemental_age_coverage_complete"] is True
    assert status.attributes["week_events"] == len(BRANCHES)
    assert status.attributes["cached_events"] == 2 * len(BRANCHES)


@pytest.fixture
def projection_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[Callable[[datetime], None], datetime, Mock]]:
    calls: list[tuple[Callable[[datetime], None], datetime, Mock]] = []

    def track_projection(
        _hass: HomeAssistant, action: Callable[[datetime], None], deadline: datetime
    ) -> Mock:
        cancel = Mock()
        calls.append((action, deadline, cancel))
        return cancel

    monkeypatch.setattr(
        "custom_components.free_library_events.sensor.async_track_point_in_time",
        track_projection,
    )
    return calls


async def test_status_projection_checks_current_week_and_advances_at_monday(
    hass: HomeAssistant,
    projection_schedule: list[tuple[Callable[[datetime], None], datetime, Mock]],
) -> None:
    scheduled = projection_schedule
    await hass.config.async_set_time_zone("America/New_York")
    entry = make_config_entry()
    entry.add_to_hass(hass)
    event = make_event(
        title="Current-week storytime",
        event_date=date(2026, 7, 22),
        start_time=time(10, 30),
        description="Stories and songs for babies with caregivers.",
        link="https://example.test/events/current-week-storytime",
        image_url="",
        branch=BRANCHES["CEN"],
        age_categories=("Baby",),
    )

    async def fetch_feed(branch, age_category, _coverage_end=None):
        return BranchFeed(
            events=(
                (replace(event, branch=branch, age_categories=(age_category,)),)
                if branch.code == "CEN"
                else ()
            ),
            source_count=10,
            parsed_count=10,
            last_event_date=event.event_date,
            ordered=True,
            type_shards_queried=len(OFFICIAL_EVENT_TYPES),
            expanded_through=date(2026, 7, 26),
        )

    fetch_mock = AsyncMock(side_effect=fetch_feed)
    tuesday = datetime(2026, 7, 21, tzinfo=LOCAL_TIME_ZONE)
    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            new=fetch_mock,
        ),
        patch("homeassistant.util.dt.now", return_value=tuesday),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        initial = hass.states.get("sensor.free_library_events_status")
        assert initial is not None
        assert initial.state == "ok"
        assert initial.attributes["week_events"] == 1
        assert initial.attributes["current_age_coverage_complete"] is True
        cached_data = entry.runtime_data.data
        initial_fetch_count = fetch_mock.await_count
        assert len(scheduled) == 1
        assert scheduled[0][1] == datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE)

        scheduled[0][0](datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE))
        await hass.async_block_till_done()

    advanced = hass.states.get("sensor.free_library_events_status")
    assert advanced is not None
    assert advanced.state == "partial"
    assert advanced.attributes["week_events"] == 0
    assert advanced.attributes["current_age_coverage_complete"] is False
    assert advanced.attributes["current_age_coverage_warnings"]
    assert all(
        warning.endswith("later events through August 2 may be missing")
        for warning in advanced.attributes["current_age_coverage_warnings"]
    )
    assert entry.runtime_data.data is cached_data
    assert fetch_mock.await_count == initial_fetch_count
    assert len(scheduled) == 2
    assert scheduled[1][1] == datetime(2026, 8, 3, tzinfo=LOCAL_TIME_ZONE)


async def test_unchanged_status_projection_skips_state_write_and_source_io(
    hass: HomeAssistant,
    projection_schedule: list[tuple[Callable[[datetime], None], datetime, Mock]],
) -> None:
    scheduled = projection_schedule
    await hass.config.async_set_time_zone("America/New_York")
    entry = make_config_entry()
    entry.add_to_hass(hass)
    monday = datetime(2026, 7, 20, 23, 59, tzinfo=LOCAL_TIME_ZONE)
    with (
        patch.object(
            LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
        ) as fetch_mock,
        patch("homeassistant.util.dt.now", return_value=monday),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(scheduled) == 1
        assert scheduled[0][1] == datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE)
        initial_fetch_count = fetch_mock.await_count
        with patch.object(
            LibraryStatusSensor, "async_write_ha_state", autospec=True
        ) as write_state:
            scheduled[0][0](datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE))

        write_state.assert_not_called()
        assert len(scheduled) == 2
        assert scheduled[1][1] == datetime(2026, 8, 3, tzinfo=LOCAL_TIME_ZONE)
        assert fetch_mock.await_count == initial_fetch_count
        unchanged = hass.states.get("sensor.free_library_events_status")
        assert unchanged is not None
        assert unchanged.state == "ok"
        assert unchanged.attributes["week_events"] == 0
        assert await hass.config_entries.async_unload(entry.entry_id)

    scheduled[1][2].assert_called_once_with()


async def test_status_projection_reschedules_for_runtime_timezone_change(
    hass: HomeAssistant,
    projection_schedule: list[tuple[Callable[[datetime], None], datetime, Mock]],
) -> None:
    scheduled = projection_schedule
    await hass.config.async_set_time_zone("America/New_York")
    entry = make_config_entry()
    entry.add_to_hass(hass)
    utc_now = datetime(2026, 7, 20, 16, tzinfo=ZoneInfo("UTC"))

    def local_now(time_zone=None):
        return utc_now.astimezone(time_zone) if time_zone is not None else utc_now

    with (
        patch.object(
            LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
        ) as fetch_mock,
        patch("homeassistant.util.dt.now", side_effect=local_now),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(scheduled) == 1
        assert scheduled[0][1] == datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE)
        initial_fetch_count = fetch_mock.await_count

        with patch.object(
            LibraryStatusSensor, "async_write_ha_state", autospec=True
        ) as write_state:
            await hass.config.async_update(time_zone="America/Los_Angeles")
            await hass.async_block_till_done()

            write_state.assert_not_called()

        assert len(scheduled) == 2
        scheduled[0][2].assert_called_once_with()
        assert scheduled[1][1] == datetime(
            2026, 7, 27, tzinfo=ZoneInfo("America/Los_Angeles")
        )
        assert fetch_mock.await_count == initial_fetch_count
        assert await hass.config_entries.async_unload(entry.entry_id)
        scheduled[1][2].assert_called_once_with()

        await hass.config.async_update(time_zone="America/New_York")
        await hass.async_block_till_done()

    assert len(scheduled) == 2


async def test_status_projection_reschedules_on_failure_recovery_and_unload(
    hass: HomeAssistant,
    projection_schedule: list[tuple[Callable[[datetime], None], datetime, Mock]],
) -> None:
    scheduled = projection_schedule
    await hass.config.async_set_time_zone("America/New_York")
    entry = make_config_entry()
    entry.add_to_hass(hass)
    monday = datetime(2026, 7, 20, 12, tzinfo=LOCAL_TIME_ZONE)
    with (
        patch.object(
            LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
        ),
        patch("homeassistant.util.dt.now", return_value=monday),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert len(scheduled) == 1
        assert scheduled[0][1] == datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE)

        coordinator = entry.runtime_data
        assert coordinator.data is not None
        original_data = coordinator.data
        coordinator.async_set_update_error(
            UpdateFailed("synthetic source update failure")
        )
        await hass.async_block_till_done()

        failed_button = hass.states.get("button.free_library_events_refresh_events")
        assert failed_button is not None
        assert failed_button.state != STATE_UNAVAILABLE
        coordinator.async_request_refresh_and_wait = AsyncMock()
        with pytest.raises(HomeAssistantError) as failure:
            await _press_refresh(hass)
        assert failure.value.translation_domain == DOMAIN
        assert failure.value.translation_key == "manual_refresh_failed"
        assert failure.value.__cause__ is None
        assert coordinator.async_request_refresh_and_wait.await_count == 1

        failed = hass.states.get("sensor.free_library_events_status")
        assert failed is not None
        assert failed.state == "error"
        assert coordinator.data is original_data
        assert len(scheduled) == 2
        scheduled[0][2].assert_called_once_with()

        coordinator.async_set_updated_data(
            replace(
                original_data,
                fetched_at=original_data.fetched_at + timedelta(seconds=1),
            )
        )
        await hass.async_block_till_done()

        recovered = hass.states.get("sensor.free_library_events_status")
        assert recovered is not None
        assert recovered.state == "ok"
        await _press_refresh(hass)
        assert coordinator.async_request_refresh_and_wait.await_count == 2
        coordinator.async_request_refresh_and_wait.side_effect = UpdateFailed(
            "synthetic private refresh detail",
            translation_domain=DOMAIN,
            translation_key="library_refresh_failed",
        )
        with pytest.raises(HomeAssistantError) as timeout_failure:
            await _press_refresh(hass)
        assert timeout_failure.value.translation_domain == DOMAIN
        assert timeout_failure.value.translation_key == "manual_refresh_failed"
        assert timeout_failure.value.__cause__ is None
        assert timeout_failure.value.__suppress_context__ is True
        assert "synthetic private" not in repr(timeout_failure.value)
        assert coordinator.async_request_refresh_and_wait.await_count == 3
        assert len(scheduled) == 3
        scheduled[1][2].assert_called_once_with()
        assert scheduled[2][1] == datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE)
        assert await hass.config_entries.async_unload(entry.entry_id)

    scheduled[2][2].assert_called_once_with()


async def test_status_projection_cancels_on_aborted_add(
    tmp_path: Path,
    projection_schedule: list[tuple[Callable[[datetime], None], datetime, Mock]],
) -> None:
    hass = HomeAssistant(str(tmp_path))
    entry = make_config_entry()
    coordinator = make_coordinator(hass, entry, Mock(spec=LibraryClient), branches=())
    coordinator.data = LibraryData((), {}, {}, {}, datetime(2026, 7, 1, tzinfo=UTC))
    status = LibraryStatusSensor(entry, coordinator)
    status.add_to_platform_start(hass, Mock(), None)
    await status.async_added_to_hass()

    status.add_to_platform_abort()

    assert len(projection_schedule) == 1
    projection_schedule[0][2].assert_called_once_with()


async def test_status_publishes_each_consecutive_failure_attempt(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)

    with patch.object(
        LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
    ) as fetch_mock:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        assert coordinator.last_attempt is not None
        requested_source_count = coordinator.last_attempt.requested_source_count
        initial_fetch_count = fetch_mock.await_count

        fetch_mock.side_effect = LibraryApiError(
            SOURCE_ERROR_REQUEST_FAILED,
            retryable=True,
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        first_failure = hass.states.get("sensor.free_library_events_status")
        assert first_failure is not None
        assert first_failure.state == "error"
        assert first_failure.attributes["expedited_retry_scheduled"] is True
        first_attempt = first_failure.attributes["last_attempt"]

        with pytest.raises(HomeAssistantError) as failure:
            await _press_refresh(hass)
        assert failure.value.translation_domain == DOMAIN
        assert failure.value.translation_key == "manual_refresh_failed"

        second_failure = hass.states.get("sensor.free_library_events_status")
        assert second_failure is not None
        assert second_failure.state == "error"
        assert second_failure.attributes["last_attempt"] != first_attempt
        assert second_failure.attributes["expedited_retry_scheduled"] is False
        assert (
            fetch_mock.await_count == initial_fetch_count + 2 * requested_source_count
        )
        failed_button = hass.states.get("button.free_library_events_refresh_events")
        assert failed_button is not None
        assert failed_button.state != STATE_UNAVAILABLE

        fetch_mock.side_effect = None
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        recovered = hass.states.get("sensor.free_library_events_status")
        assert recovered is not None
        assert recovered.state == "ok"
        assert (
            recovered.attributes["last_attempt_successful_sources"]
            == requested_source_count
        )
        assert recovered.attributes["expedited_retry_scheduled"] is False
        assert (
            fetch_mock.await_count == initial_fetch_count + 3 * requested_source_count
        )
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("failure", "rollback_error"),
    (
        ("cancel_refresh", None),
        ("cancel_forwarding", None),
        ("cancel_forwarding", RuntimeError("rollback failed")),
        ("cancel_forwarding", asyncio.CancelledError("rollback cancelled")),
        ("forwarding_error", None),
        ("forwarding_error", RuntimeError("rollback failed")),
        ("forwarding_error", asyncio.CancelledError("rollback cancelled")),
    ),
)
async def test_failed_setup_releases_runtime_and_platforms_before_retry(
    hass: HomeAssistant, failure: str, rollback_error: BaseException | None
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)
    setup_started = asyncio.Event()
    release_setup = asyncio.Event()
    forward_platforms = hass.config_entries.async_forward_entry_setups
    unload_platforms = hass.config_entries.async_unload_platforms
    forwarding_errors: list[BaseException] = []
    setup_errors: list[BaseException] = []

    async def fetch_feed(_branch, _age_category):
        if failure == "cancel_refresh":
            setup_started.set()
            await release_setup.wait()
        return parsed_feed()

    async def forward_then_fail(config_entry, platforms):
        await forward_platforms(config_entry, platforms)
        if failure != "cancel_refresh":
            # Fail this entry's forwarding after Core's shared component setup.
            setup_started.set()
            try:
                await release_setup.wait()
                raise RuntimeError("platform forwarding failed")
            except (RuntimeError, asyncio.CancelledError) as err:
                forwarding_errors.append(err)
                raise

    async def unload_then_fail(*args):
        result = await unload_platforms(*args)
        if rollback_error is not None:
            raise rollback_error
        return result

    async def record_setup_failure(*args):
        try:
            return await native_setup_entry(*args)
        except (Exception, asyncio.CancelledError) as err:
            setup_errors.append(err)
            raise

    with patch(
        "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
        side_effect=fetch_feed,
    ):
        with (
            patch.object(
                hass.config_entries,
                "async_forward_entry_setups",
                side_effect=forward_then_fail,
            ),
            patch.object(
                hass.config_entries, "async_unload_platforms", unload_then_fail
            ),
            patch(
                "custom_components.free_library_events.async_setup_entry",
                record_setup_failure,
            ),
        ):
            if failure == "forwarding_error":
                release_setup.set()
                assert not await hass.config_entries.async_setup(entry.entry_id)
                coordinator = entry.runtime_data
            else:
                setup_task = asyncio.create_task(
                    hass.config_entries.async_setup(entry.entry_id)
                )
                try:
                    await setup_started.wait()
                    coordinator = entry.runtime_data
                    setup_task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await setup_task
                finally:
                    release_setup.set()
                    setup_task.cancel()
                    await asyncio.gather(setup_task, return_exceptions=True)

        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert len(setup_errors) == 1
        assert setup_errors[0] is not rollback_error
        if failure != "cancel_refresh":
            assert len(forwarding_errors) == 1
            assert setup_errors[0] is forwarding_errors[0]
            assert all(
                entry.entry_id not in component._platforms
                for component in hass.data["entity_components"].values()
            )
        assert coordinator._shutdown_requested is True
        assert not coordinator._listeners
        assert not coordinator._attempt_listeners
        assert coordinator._unsub_refresh is None
        assert coordinator._refresh_completion is None

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data is not coordinator
        assert len(entry.runtime_data._listeners) == 3
        assert len(entry.runtime_data._attempt_listeners) == 1
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_entities_action_and_redacted_diagnostics(
    hass: HomeAssistant,
    aioclient_mock,
) -> None:
    entry = make_config_entry(options={CONF_API_KEY: "private-routing-key"})
    entry.add_to_hass(hass)
    image_url = "https://libwww.freelibrary.org/images/storytime.png"
    fallback_url = "https://libwww.freelibrary.org/images/fallback.png"
    aioclient_mock.get(image_url, status=403)
    aioclient_mock.get(fallback_url, status=403)

    async def fetch_filtered(branch, age_category, _coverage_end=None):
        event = replace(
            _baby_storytime(branch, age_category),
            image_url=fallback_url if branch.code == "CEN" else image_url,
            end_at=datetime(2026, 7, 22, 12, 0, tzinfo=LOCAL_TIME_ZONE),
            related_links=(
                DescriptionLink("Early literacy", "https://example.test/literacy"),
            ),
            room="Storyhour Room",
        )
        return parsed_feed(event)

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_filtered,
        ),
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime(2026, 7, 20, 12, tzinfo=LOCAL_TIME_ZONE),
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            return_value=Mock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    registry_entries = [
        item
        for item in er.async_get(hass).entities.values()
        if item.config_entry_id == entry.entry_id and item.platform == DOMAIN
    ]
    assert {item.domain for item in registry_entries} == {
        "button",
        "calendar",
        "sensor",
    }
    assert (
        next(item.entity_id for item in registry_entries if item.domain == "calendar")
        == "calendar.free_library_events_calendar"
    )
    calendar_state = hass.states.get("calendar.free_library_events_calendar")
    assert calendar_state is not None
    assert "Avery" not in calendar_state.attributes["description"]
    assert "Library age listing: Baby" in calendar_state.attributes["description"]
    assert "Official details:" in calendar_state.attributes["description"]
    assert (
        "Related: Early literacy: https://example.test/literacy"
        in (calendar_state.attributes["description"])
    )
    assert "No end time was found" not in calendar_state.attributes["description"]
    assert datetime.fromisoformat(
        calendar_state.attributes["end_time"]
    ) - datetime.fromisoformat(calendar_state.attributes["start_time"]) == timedelta(
        minutes=90
    )
    assert calendar_state.attributes["location"].startswith("Charles Santore Library")
    assert "Storyhour Room" in calendar_state.attributes["location"]
    status_state = hass.states.get("sensor.free_library_events_status")
    assert status_state is not None
    assert status_state.state == "ok"
    assert status_state.attributes["device_class"] == "enum"
    assert status_state.attributes["options"] == ["ok", "limited", "partial", "error"]
    entity_translations = await async_get_translations(hass, "en", "entity", {DOMAIN})
    status_prefix = f"component.{DOMAIN}.entity.sensor.status.state."
    assert {
        key.removeprefix(status_prefix)
        for key in entity_translations
        if key.startswith(status_prefix)
    } == set(status_state.attributes["options"])
    assert status_state.attributes["week_events"] == 4
    assert status_state.attributes["current_age_coverage_complete"] is True
    assert status_state.attributes["supplemental_age_coverage_complete"] is True
    assert status_state.attributes["expanded_capped_sources"] == {}
    assert status_state.attributes["last_attempt_requested_sources"] == 20
    assert status_state.attributes["last_attempt_successful_sources"] == 20
    assert status_state.attributes["last_attempt_failed_sources"] == 0
    assert status_state.attributes["last_attempt_retryable_failures"] == 0
    assert status_state.attributes["last_attempt_error_categories"] == {}
    assert status_state.attributes["expedited_retry_scheduled"] is False
    assert status_state.attributes["cached_events_by_branch"] == {
        "Charles Santore Library": 1,
        "Independence Library": 1,
        "Parkway Central Library": 1,
        "Philadelphia City Institute": 1,
    }
    assert hass.services.has_service(DOMAIN, SERVICE_RENDER_DIGEST)

    with patch(
        "custom_components.free_library_events.dt_util.now",
        return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
    ):
        response = await _render_digest(hass, {ATTR_FORCE_REFRESH: False})
    assert response["metadata"]["included_count"] == 4
    assert response["metadata"]["expanded_capped_sources"] == {}
    assert response["metadata"]["fetched_at"] == status_state.attributes["last_refresh"]
    assert "Avery" in response["subject"]
    json.dumps(response)

    assert f'src="{image_url}"' in response["html"]
    assert "images" not in response
    image_path = Path(
        hass.config.media_dirs["local"],
        EMAIL_IMAGE_DIRECTORY,
        "run-0123456789abcdef0123456789abcdef",
        "event-01.png",
    )
    unused_image_url = "https://libwww.freelibrary.org/images/unused.png"
    unused_image_path = image_path.with_name("event-02.png")
    download_batch = ImageDownloadBatch(
        images=(
            DownloadedImage(image_url, b"image", ".png"),
            DownloadedImage(unused_image_url, b"unused", ".png"),
        ),
        requested_count=3,
        failure_count=1,
        failure_examples=("Publisher image request failed",),
        fallback_urls=(fallback_url,),
    )
    stored_bundle = StoredImageBundle(
        {
            image_url: "cid:event-01.png",
            unused_image_url: "cid:event-02.png",
        },
        (str(image_path), str(unused_image_path)),
        image_path.parent,
    )
    original_data = entry.runtime_data.data
    assert original_data is not None
    replacement_data = replace(
        original_data,
        events=(),
        fetched_at=original_data.fetched_at + timedelta(minutes=1),
    )

    async def download_while_snapshot_changes(*_args):
        entry.runtime_data.async_set_updated_data(replacement_data)
        return download_batch

    try:
        with (
            patch(
                "custom_components.free_library_events.async_download_event_images",
                side_effect=download_while_snapshot_changes,
            ),
            patch(
                "custom_components.free_library_events.store_downloaded_images",
                return_value=stored_bundle,
            ),
            patch("custom_components.free_library_events.purge_stored_image_runs"),
            patch("custom_components.free_library_events.async_call_later") as schedule,
            patch(
                "custom_components.free_library_events.dt_util.now",
                return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
            ),
        ):
            embedded = await _render_digest(
                hass, {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True}
            )
    finally:
        entry.runtime_data.async_set_updated_data(original_data)
    assert embedded["metadata"]["included_count"] == 4
    assert embedded["metadata"]["fetched_at"] == original_data.fetched_at.isoformat()
    assert embedded["images"] == [str(image_path)]
    assert embedded["attachments"] == [
        {
            "media_source": {
                "media_content_id": (
                    "media-source://media_source/local/"
                    f"{EMAIL_IMAGE_DIRECTORY}/"
                    "run-0123456789abcdef0123456789abcdef/event-01.png"
                ),
                "media_content_type": "image/png",
            },
            "filename": "event-01.png",
            "content_id": "event-01.png",
        }
    ]
    assert embedded["metadata"]["embedded_image_count"] == 1
    assert embedded["metadata"]["smtp_attachment_count"] == 1
    assert embedded["metadata"]["image_download_count"] == 3
    assert embedded["metadata"]["image_download_failure_count"] == 1
    assert 'src="cid:event-01.png"' in embedded["html"]
    assert f'src="{fallback_url}"' in embedded["html"]
    assert "cid:event-02.png" not in embedded["html"]
    json.dumps(embedded)
    schedule.assert_called_once()

    with (
        patch(
            "custom_components.free_library_events.async_download_event_images",
            new_callable=AsyncMock,
            return_value=download_batch,
        ),
        patch(
            "custom_components.free_library_events.store_downloaded_images",
            side_effect=OSError("storage unavailable"),
        ),
        patch(
            "custom_components.free_library_events.build_digest", wraps=build_digest
        ) as render,
        patch("custom_components.free_library_events.purge_stored_image_runs"),
        patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        remote_fallback = await _render_digest(
            hass, {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True}
        )
    assert remote_fallback["images"] == []
    assert remote_fallback["attachments"] == []
    assert remote_fallback["metadata"]["smtp_attachment_count"] == 0
    assert remote_fallback["metadata"]["image_download_failure_count"] == 3
    assert remote_fallback["metadata"]["image_download_failure_examples"] == [
        "Home Assistant could not store digest images"
    ]
    assert "storage unavailable" not in repr(remote_fallback)
    assert f'src="{image_url}"' in remote_fallback["html"]
    assert 'src="cid:' not in remote_fallback["html"]
    assert f'src="{unused_image_url}"' not in remote_fallback["html"]
    photos = render.call_args.kwargs["facts"].photos
    assert photos[fallback_url].src == fallback_url
    assert photos[image_url].src == image_url

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert "private-routing-key" not in repr(diagnostics)
    assert "Avery" not in repr(diagnostics)
    assert "2025-01-15" not in repr(diagnostics)
    assert list(diagnostics["sources"]) == [
        f"{BRANCHES[code].name} — {category}"
        for code in entry.options[CONF_BRANCHES]
        for category in ("Baby", "Toddler", "Preschool", "School Age", "Young Adult")
    ]
    assert diagnostics["last_attempt"]["requested_source_count"] == 20
    assert diagnostics["last_attempt"]["successful_source_count"] == 20
    assert diagnostics["last_attempt"]["failed_source_count"] == 0
    assert diagnostics["last_attempt"]["sources"] == {
        f"{BRANCHES[code].name} — {category}": {
            "available": True,
            "error_category": None,
        }
        for code in entry.options[CONF_BRANCHES]
        for category in ("Baby", "Toddler", "Preschool", "School Age", "Young Adult")
    }


async def test_digest_routing_requires_consent_and_fixed_branch_events(
    hass: HomeAssistant, aioclient_mock
) -> None:
    key = "synthetic-key"
    entry = make_config_entry(options={CONF_BRANCHES: ["CEN"], CONF_API_KEY: key})
    entry.add_to_hass(hass)
    event = make_event(
        title="Baby Storytime", age_categories=("Baby",), event_date=date(2026, 7, 20)
    )
    with (
        patch.object(
            LibraryClient, "async_fetch_feed", return_value=parsed_feed(event)
        ),
        patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=datetime(2026, 7, 20, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        settings = {ATTR_FORCE_REFRESH: False}
        baseline = await _render_digest(hass, settings)
        assert baseline["metadata"]["included_count"] == 1
        result = await _open_options_step(hass, entry, "routes")
        assert not result["data_schema"]({})[CONF_DIGEST_ROUTES]
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_DIGEST_ROUTES: True}
        )
        assert entry.options[CONF_API_KEY] == key
        other = (
            replace(event, modality="online"),
            replace(event, venue="Example Park", start_time=time(11)),
        )
        coordinator.data = replace(coordinator.data, events=other)
        await _render_digest(hass, settings)
        assert aioclient_mock.call_count == 0
        coordinator.data = replace(
            coordinator.data,
            events=(
                *other,
                make_event(
                    event,
                    description="In bad weather the program will move indoors.",
                    start_time=time(13),
                ),
                replace(event, start_time=time(14)),
            ),
        )
        aioclient_mock.post(
            f"{_MATRIX}/foot-walking", json=_distances(CEN=980, seconds={"CEN": 780})
        )
        aioclient_mock.post(f"{_MATRIX}/driving-car", status=429)
        result = await _render_digest(hass, settings)
        assert aioclient_mock.call_count == 2
        assert result["metadata"]["included_count"] == 4
        assert result["html"].count("13 min") == 2
        assert result["html"].count("openstreetmap.org/copyright") == 1
        assert key not in repr(result)
        assert "Walk" not in repr(result["metadata"])
        assert (
            result["metadata"]["source_warnings"]
            == baseline["metadata"]["source_warnings"]
        )
        aioclient_mock.clear_requests()
        aioclient_mock.post(f"{_MATRIX}/foot-walking", exc=TimeoutError())
        aioclient_mock.post(f"{_MATRIX}/driving-car", status=503)
        failed = await _render_digest(hass, settings)
        assert "openrouteservice" not in failed["html"]
        assert failed["metadata"]["included_count"] == 4

        async def revoke(*_):
            hass.config_entries.async_update_entry(
                entry, options={CONF_BRANCHES: ["CEN"]}
            )
            return {}, {}

        with (
            patch(
                "custom_components.free_library_events.async_branch_routes",
                side_effect=revoke,
            ),
            pytest.raises(HomeAssistantError) as error,
        ):
            await _render_digest(hass, settings)
        assert error.value.translation_key == "settings_changed_during_render"


async def test_digest_reads_the_household_and_remembers_programs(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    today = datetime(2027, 1, 3, 18, tzinfo=LOCAL_TIME_ZONE)
    event = replace(
        _baby_storytime(BRANCHES["SWK"], "Baby"), event_date=date(2027, 1, 4)
    )
    entry = make_config_entry(options={CONF_BRANCHES: ["SWK"]})
    entry.add_to_hass(hass)
    calls: list[ServiceCall] = []

    async def answer(call: ServiceCall) -> ServiceResponse:
        calls.append(call)
        entity_id = call.data["entity_id"]
        if call.domain == "weather":
            return {
                entity_id: {
                    "forecast": [
                        {
                            "datetime": "2027-01-04T06:00:00-05:00",
                            "is_daytime": True,
                            "condition": "rainy",
                            "temperature": 44,
                        }
                    ]
                }
            }
        return {
            entity_id: {
                "events": [
                    {
                        "start": "2027-01-04",
                        "end": "2027-01-05",
                        "summary": "Daycare closed",
                    }
                ]
            }
        }

    with (
        patch.object(
            LibraryClient, "async_fetch_feed", return_value=parsed_feed(event)
        ),
        patch("custom_components.free_library_events.dt_util.now", return_value=today),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        for domain, service in (
            ("calendar", "get_events"),
            ("weather", "get_forecasts"),
        ):
            hass.services.async_remove(domain, service)
            hass.services.async_register(
                domain, service, answer, supports_response=SupportsResponse.ONLY
            )
        hass.states.async_set("weather.outside", "rainy", {"supported_features": 4})
        request = {
            ATTR_FORCE_REFRESH: False,
            ATTR_CALENDAR: "calendar.family",
            ATTR_WEATHER: "weather.outside",
            ATTR_DAYS_OFF: [{"label": "No daycare", "match": "daycare closed"}],
            ATTR_PROGRAMS: [{"title": "Puppet Hour", "ends": "11:30"}],
        }
        response = await _render_digest(hass, request)
        await hass.async_block_till_done()

        assert "No daycare" in response["html"] and "44°" in response["html"]
        assert response["metadata"]["calendar_available"] is True
        assert {call.data.get("type") for call in calls} == {None, "twice_daily"}
        stored = hass_storage[f"{DOMAIN}.email"]["data"]
        assert stored["last_listed"] == {"Puppet Hour": "2027-01-03"}

        with patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=today + timedelta(weeks=5),
        ):
            data = entry.runtime_data.data
            key = next(iter(data.source_statuses))
            entry.runtime_data.data = replace(
                data,
                source_statuses={
                    **data.source_statuses,
                    key: replace(data.source_statuses[key], ordered=False),
                },
            )
            await _render_digest(hass, request)
            entry.runtime_data.data = data
            assert hass_storage[f"{DOMAIN}.email"]["data"]["stopped"] == []
            await _render_digest(hass, request)
        await hass.async_block_till_done()
        status = hass.states.get("sensor.free_library_events_status")
        assert status is not None
        assert status.attributes["stopped_programs"] == ["Puppet Hour"]
        assert status.attributes["new_programs"] == []

        hass.services.async_remove("calendar", "get_events")
        response = await _render_digest(hass, request)
        assert response["metadata"]["calendar_available"] is False

        with pytest.raises(probatio.Invalid):
            await _render_digest(
                hass, {ATTR_DAYS_OFF: [{"label": "Off", "match": "("}]}
            )

    assert await hass.config_entries.async_remove(entry.entry_id)
    assert f"{DOMAIN}.email" not in hass_storage


async def test_sunday_refresh_prepares_only_matching_images_before_a_challenge(
    hass: HomeAssistant, aioclient_mock, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-07-18 16:00:00+00:00")
    entry = make_config_entry(
        options={CONF_BRANCHES: ["SWK"], CONF_FILTER_MODE: "Broad"}
    )
    entry.add_to_hass(hass)
    url = "https://libwww.freelibrary.org/images/storytime.png"
    other = "https://libwww.freelibrary.org/images/other.png"
    event = replace(_baby_storytime(BRANCHES["SWK"], "Baby"), image_url=url)
    later = replace(event, event_date=date(2026, 7, 29), image_url=other)

    async def fetch(branch, age_category):
        return parsed_feed(event, later) if age_category == "Baby" else parsed_feed()

    aioclient_mock.get(
        url,
        content=b"\x89PNG\r\n\x1a\n" + b"test" * 8,
        headers={"Cache-Control": "max-age=3600"},
    )
    with (
        patch.object(LibraryClient, "async_fetch_feed", side_effect=fetch),
        patch.object(AiohttpClientMockResponse, "content_length", None, create=True),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        coordinator = entry.runtime_data
        await hass.async_block_till_done(wait_background_tasks=True)
        assert aioclient_mock.call_count == 0
        assert (await async_get_config_entry_diagnostics(hass, entry))[
            "image_preparation"
        ] is None
        freezer.move_to("2026-07-19 09:00:00+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        await coordinator.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert aioclient_mock.call_count == 1
        assert str(aioclient_mock.mock_calls[0][1]) == url
        prepared = (await async_get_config_entry_diagnostics(hass, entry))[
            "image_preparation"
        ]
        assert prepared["week_start"] == "2026-07-20"
        assert prepared["attempted_count"] == prepared["fresh_count"] == 1
        assert prepared["expired_count"] == 0
        assert prepared["error_category_counts"] == {}
        assert prepared["completed_at"]
        assert url not in repr(prepared) and event.title not in repr(prepared)
        assert aioclient_mock.call_count == 1
        aioclient_mock.clear_requests()
        aioclient_mock.get(url, status=403, headers={"cf-mitigated": "challenge"})
        aioclient_mock.get(other, status=403, headers={"cf-mitigated": "challenge"})
        options = {ATTR_FORCE_REFRESH: True, ATTR_EMBED_IMAGES: True}
        result = await _render_digest(hass, options)
        assert aioclient_mock.call_count == 0
        assert result["metadata"]["prepared_image_count"] == 1
        assert result["metadata"]["image_download_failure_count"] == 0
        assert len(result["attachments"]) == 1
        assert f'src="cid:{result["attachments"][0]["content_id"]}"' in result["html"]
        original = event
        event = replace(event, image_url=other)
        freezer.tick(AFTER_REFRESH_COOLDOWN)
        changed = await _render_digest(hass, options)
        assert f'src="{other}"' in changed["html"]
        event = original
        freezer.tick(timedelta(hours=1))
        expired = await _render_digest(hass, options)
        assert expired["metadata"]["prepared_image_count"] == 1
        assert expired["metadata"]["image_preparation"]["expired_count"] == 1
        assert expired["metadata"]["image_preparation"]["fresh_count"] == 0
        assert result["metadata"]["image_preparation"] == prepared
        assert expired["metadata"]["image_download_failure_count"] == 0
        assert f'src="{url}"' not in expired["html"]
        assert aioclient_mock.call_count == 2
        freezer.move_to("2026-07-27 09:00:00+00:00")
        await coordinator.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert aioclient_mock.call_count == 3
        assert str(aioclient_mock.mock_calls[-1][1]) == other
        missed = await _render_digest(hass, options)
        assert aioclient_mock.call_count == 4
        blocked = (await async_get_config_entry_diagnostics(hass, entry))[
            "image_preparation"
        ]
        assert blocked == missed["metadata"]["image_preparation"]
        assert blocked["week_start"] == "2026-07-27"
        assert blocked["attempted_count"] == 1
        assert blocked["fresh_count"] == blocked["expired_count"] == 0
        assert blocked["error_category_counts"] == {"cloudflare_challenge": 1}
        assert other not in repr(blocked)
        assert missed["metadata"]["image_download_failure_examples"][0].endswith(
            "HTTP 403"
        )
        assert f'src="{other}"' in missed["html"]


async def test_unload_cancels_preparation_without_waiting_for_a_download(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-07-20 09:00:00+00:00")
    entry = make_config_entry(options={CONF_BRANCHES: ["SWK"]})
    entry.add_to_hass(hass)
    event = replace(
        _baby_storytime(BRANCHES["SWK"], "Baby"),
        image_url="https://libwww.freelibrary.org/images/story.png",
    )
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    with (
        patch.object(
            LibraryClient, "async_fetch_feed", return_value=parsed_feed(event)
        ),
        patch(
            "custom_components.free_library_events.email_images._async_download_one",
            pending,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert started.is_set()
        pending_batch = (await async_get_config_entry_diagnostics(hass, entry))[
            "image_preparation"
        ]
        assert pending_batch["attempted_count"] == 1
        assert pending_batch["completed_at"] is None
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert stopped.is_set()


async def test_digest_keeps_chronological_groups_when_image_download_fails(
    hass: HomeAssistant,
    aioclient_mock,
) -> None:
    far, near = BRANCHES["CEN"], BRANCHES["SWK"]
    entry = make_config_entry(options={CONF_BRANCHES: [far.code, near.code]})
    entry.add_to_hass(hass)
    hass.config.latitude = near.latitude
    hass.config.longitude = near.longitude
    image_url = "https://libwww.freelibrary.org/images/storytime.png"
    aioclient_mock.get(image_url, status=403)
    far_monday = make_event(
        title="Baby Storytime",
        branch=far,
        age_categories=("Baby",),
        event_date=date(2026, 7, 20),
        image_url=image_url,
    )
    near_monday = replace(far_monday, branch=near, start_time=time(11))
    near_tuesday = replace(near_monday, event_date=date(2026, 7, 21))
    later = replace(far_monday, event_date=date(2026, 7, 27))
    events = (far_monday, near_monday, near_tuesday, later)

    async def fetch_filtered(branch, age_category, _coverage_end=None):
        return parsed_feed(
            *(
                event
                for event in events
                if event.branch == branch and age_category == "Baby"
            )
        )

    with (
        patch.object(LibraryClient, "async_fetch_feed", side_effect=fetch_filtered),
        patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=datetime(2026, 7, 20, tzinfo=LOCAL_TIME_ZONE),
        ),
        patch(
            "custom_components.free_library_events.select_digest_events",
            wraps=select_digest_events,
        ) as select,
        patch(
            "custom_components.free_library_events.async_download_event_images",
            return_value=ImageDownloadBatch(
                images=(),
                requested_count=1,
                failure_count=1,
                failure_examples=("Image not found",),
            ),
        ) as download,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        response = await _render_digest(
            hass, {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True}
        )

    select.assert_called_once()
    assert [event_identity(event) for event in download.await_args.args[1]] == [
        event_identity(event) for event in (near_monday, near_tuesday, far_monday)
    ]
    assert response["message"].count("Monday 20") == 1
    assert response["message"].index("Monday 20") < response["message"].index(
        "Tuesday 21"
    )
    assert response["metadata"]["included_occurrence_ids"] == [
        event_identity(event) for event in events[:3]
    ]
    assert response["metadata"]["source_counts"] == {far.name: 2, near.name: 2}
    assert response["metadata"]["image_download_failure_count"] == 1
    assert response["images"] == []
    assert "<img " not in response["html"]


async def test_cancelled_image_storage_retains_its_expiry_cleanup(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)
    store_started = asyncio.Event()
    release_store = threading.Event()
    stored_runs: list[Path] = []
    batch = ImageDownloadBatch(
        images=(
            DownloadedImage(
                "https://libwww.freelibrary.org/images/storytime.png", b"image", ".png"
            ),
        ),
        requested_count=1,
        failure_count=0,
        failure_examples=(),
    )

    def delayed_store(image_root, download_batch):
        hass.loop.call_soon_threadsafe(store_started.set)
        if not release_store.wait(timeout=10):
            raise TimeoutError("test did not release image storage")
        result = store_downloaded_images(image_root, download_batch)
        assert result.run_directory is not None
        stored_runs.append(result.run_directory)
        return result

    with (
        patch.object(
            LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
        ),
        patch(
            "custom_components.free_library_events.async_download_event_images",
            return_value=batch,
        ),
        patch(
            "custom_components.free_library_events.store_downloaded_images",
            # The HA fixture executes Mock executor targets inline; retain a
            # real function so storage can still be running when we cancel.
            new=delayed_store,
        ),
        patch("custom_components.free_library_events.async_call_later") as schedule,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        render_task = asyncio.create_task(
            _async_render_digest(
                ServiceCall(
                    hass,
                    DOMAIN,
                    SERVICE_RENDER_DIGEST,
                    {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True},
                )
            )
        )
        try:
            await store_started.wait()
            render_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await render_task
            schedule.assert_not_called()
        finally:
            release_store.set()
            if not render_task.done():
                render_task.cancel()
            await asyncio.gather(render_task, return_exceptions=True)
            await hass.async_block_till_done()

        assert len(stored_runs) == 1
        assert stored_runs[0].is_dir()
        schedule.assert_called_once()
        await schedule.call_args.args[2](datetime.now(UTC))
        assert not stored_runs[0].exists()
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("supersession", ("profile", "coordinator"))
async def test_render_digest_rejects_superseded_entry_during_refresh(
    hass: HomeAssistant, supersession: str
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)

    with (
        patch.object(
            LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            return_value=Mock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator = entry.runtime_data

    async def refresh_while_entry_is_superseded() -> None:
        if supersession == "profile":
            hass.config_entries.async_update_entry(
                entry,
                data={**dict(entry.data), CONF_CHILD_NAME: "Jordan"},
            )
        else:
            entry.runtime_data = Mock()

    with (
        patch.object(
            coordinator,
            "async_request_refresh_and_wait",
            side_effect=refresh_while_entry_is_superseded,
        ),
        pytest.raises(HomeAssistantError) as failure,
    ):
        await _render_digest(hass, {ATTR_FORCE_REFRESH: True})

    assert failure.value.translation_domain == DOMAIN
    assert failure.value.translation_key == "settings_changed_during_render"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_removing_the_entry_during_a_photo_download_leaves_no_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)
    event = replace(
        make_event(event_date=datetime.now(LOCAL_TIME_ZONE).date()),
        image_url="https://libwww.freelibrary.org/images/storytime.png",
    )

    async def remove_entry(*_: Any) -> ImageDownloadBatch:
        await hass.config_entries.async_remove(entry.entry_id)
        return ImageDownloadBatch((), 1, 1, ("failed",))

    with (
        patch.object(
            LibraryClient, "async_fetch_feed", return_value=parsed_feed(event)
        ),
        patch(
            "custom_components.free_library_events.async_download_event_images",
            side_effect=remove_entry,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        with pytest.raises(HomeAssistantError) as failure:
            await _render_digest(
                hass, {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True}
            )
        await hass.async_block_till_done()

    assert failure.value.translation_key == "settings_changed_during_render"
    assert f"{DOMAIN}.email" not in hass_storage


async def test_digest_and_button_wait_for_an_inflight_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    aioclient_mock,
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)
    image_url = "https://libwww.freelibrary.org/images/storytime.png"
    aioclient_mock.get(image_url, status=403)
    source_started = asyncio.Event()
    release_source = asyncio.Event()
    callers_started = asyncio.Event()
    waiting_callers = 0
    block_source = False

    async def fetch_feed(branch, age_category):
        events = ()
        if block_source:
            source_started.set()
            await release_source.wait()
            events = (
                make_event(
                    title="Newly refreshed storytime",
                    event_date=date(2026, 7, 22),
                    start_time=time(10, 30),
                    description="Stories and songs for babies with caregivers.",
                    link=f"https://example.test/events/{branch.code}-refreshed",
                    image_url=image_url,
                    branch=branch,
                    age_categories=(age_category,),
                ),
            )
        return parsed_feed(*events)

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_feed,
        ) as fetch,
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            return_value=Mock(),
        ),
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime(2026, 7, 20, 6, 30, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        prior_data = coordinator.data
        fetch.reset_mock()
        wait_for_refresh = coordinator.async_request_refresh_and_wait

        async def tracked_wait() -> None:
            nonlocal waiting_callers
            waiting_callers += 1
            if waiting_callers == 2:
                callers_started.set()
            await wait_for_refresh()

        block_source = True
        refresh_task = asyncio.create_task(coordinator.async_refresh())
        pending_tasks = [refresh_task]
        try:
            await source_started.wait()
            with patch.object(
                coordinator, "async_request_refresh_and_wait", side_effect=tracked_wait
            ):
                digest_task = asyncio.create_task(
                    _render_digest(
                        hass, {ATTR_FORCE_REFRESH: True, ATTR_EMBED_IMAGES: True}
                    )
                )
                button_task = asyncio.create_task(_press_refresh(hass))
                pending_tasks.extend((digest_task, button_task))
                await callers_started.wait()
                assert not digest_task.done()
                assert not button_task.done()
                release_source.set()
                await asyncio.gather(*pending_tasks)
            response = digest_task.result()
            assert response["metadata"]["included_count"] == 4
            assert "Newly refreshed storytime" in response["html"]
            assert coordinator.data is not prior_data
            freezer.tick(AFTER_REFRESH_COOLDOWN)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert coordinator.last_attempt is not None
            assert fetch.await_count == coordinator.last_attempt.requested_source_count
            assert aioclient_mock.call_count == 1
            assert f'src="{image_url}"' in response["html"]
        finally:
            release_source.set()
            for task in pending_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending_tasks, return_exceptions=True)
            assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.freeze_time(ignore=["aiohttp.web_log"])
@pytest.mark.parametrize("recovery_trigger", ("button", "scheduled"))
async def test_refresh_replaces_partial_data_retains_failed_cache_and_recovers(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    freezer: FrozenDateTimeFactory,
    recovery_trigger: str,
) -> None:
    freezer.move_to(datetime(2026, 7, 20, 12, tzinfo=UTC))
    branch = BRANCHES["CEN"]
    other_branch = BRANCHES["IND"]
    branch_url = branch.rss_url_for_age("Adult")
    other_url = other_branch.rss_url_for_age("Adult")
    token = "synthetic-refresh-recovery-token"
    entry = make_config_entry(
        data=PROFILE_INPUT | {CONF_BIRTH_DATE: "1980-01-15"},
        options={
            CONF_BRANCHES: [branch.code, other_branch.code],
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
        },
    )
    entry.add_to_hass(hass)

    def item(title: str, day: int) -> str:
        return (
            f"<item><title>{title}</title><startdate>07/{day}/26</startdate>"
            f"<starttime>10:30 AM</starttime></item>"
        )

    def feed(*items: str) -> bytes:
        return f"<rss><channel>{''.join(items)}</channel></rss>".encode()

    bad_row = "<item><title>Undated event</title></item>"
    not_rss = b"<html>Source unavailable</html>"
    payloads = {
        branch_url: feed(item("Original event", 26)),
        other_url: feed(item("Other branch event", 26)),
    }

    with patch.object(
        LibraryClient, "_async_get", side_effect=lambda url: payloads[url]
    ) as fetch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        client = await hass_client_no_auth()
        path = WEBCAL_PATH.format(token=token)
        status_id = "sensor.free_library_events_status"
        calendar_id = "calendar.free_library_events_calendar"
        assert hass.states.get(status_id).state == "ok"
        assert coordinator.last_attempt.successful_source_count == 2

        payloads.update(
            {
                branch_url: feed(item("Partial replacement", 26), bad_row),
                other_url: not_rss,
            }
        )
        await _press_refresh(hass)
        partial = hass.states.get(status_id)
        assert partial.state == "partial"
        assert partial.attributes["last_attempt_successful_sources"] == 1
        assert partial.attributes["last_attempt_error_categories"] == {
            SOURCE_ERROR_INVALID_FEED: 1
        }
        retained = coordinator.data
        assert [event.title for event in retained.events] == ["Partial replacement"]
        assert (
            hass.states.get(calendar_id).attributes["message"] == "Partial replacement"
        )
        response = await client.get(path)
        assert response.status == 200
        body = await response.text()
        assert "SUMMARY:Partial replacement" in body
        assert "Original event" not in body
        assert "Other branch event" not in body
        etag = response.headers["ETag"]

        payloads[branch_url] = feed(bad_row)
        freezer.tick(AFTER_REFRESH_COOLDOWN)
        async_fire_time_changed(hass)
        with pytest.raises(HomeAssistantError) as failure:
            await _press_refresh(hass)
        assert failure.value.translation_key == "manual_refresh_failed"
        failed = hass.states.get(status_id)
        assert failed.state == "error"
        assert failed.attributes["last_attempt_error_categories"] == {
            SOURCE_ERROR_INVALID_FEED: 2
        }
        assert failed.attributes["last_attempt_retryable_failures"] == 0
        assert failed.attributes["last_refresh"] == partial.attributes["last_refresh"]
        assert failed.attributes["last_attempt"] > partial.attributes["last_attempt"]
        assert hass.states.get(calendar_id).state == STATE_UNAVAILABLE
        assert coordinator.data is retained
        response = await client.get(path, headers={"If-None-Match": etag})
        assert response.status == 304
        calls_before_read = fetch.await_count
        cached_digest = await _render_digest(hass, {ATTR_FORCE_REFRESH: False})
        assert cached_digest["metadata"]["included_count"] == 1
        assert fetch.await_count == calls_before_read
        payloads[other_url] = b""
        freezer.tick(AFTER_REFRESH_COOLDOWN)
        async_fire_time_changed(hass)
        with pytest.raises(HomeAssistantError) as failure:
            await _render_digest(hass, {ATTR_FORCE_REFRESH: True})
        assert failure.value.translation_key == "library_refresh_failed"
        failed_again = hass.states.get(status_id)
        assert (
            failed_again.attributes["last_attempt"] > failed.attributes["last_attempt"]
        )
        assert failed_again.attributes["last_attempt_error_categories"] == {
            SOURCE_ERROR_INVALID_FEED: 1,
            SOURCE_ERROR_PARSE_FAILED: 1,
        }

        recovered = item("Recovered Sunday event", 26)
        payloads[branch_url] = feed(recovered, recovered, item("Next Monday event", 27))
        payloads[other_url] = feed()
        calls_before_recovery = fetch.await_count
        if recovery_trigger == "scheduled":
            freezer.tick(timedelta(seconds=USER_INPUT[CONF_SCAN_INTERVAL]))
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
        else:
            freezer.tick(AFTER_REFRESH_COOLDOWN)
            async_fire_time_changed(hass)
            await _press_refresh(hass)
        assert fetch.await_count == calls_before_recovery + 2
        assert entry.runtime_data is coordinator
        assert entry.state is ConfigEntryState.LOADED
        status = hass.states.get(status_id)
        assert status.state == "ok"
        assert status.attributes["week_events"] == 1
        assert status.attributes["cached_events"] == 2
        assert status.attributes["last_attempt_error_categories"] == {}
        assert (
            hass.states.get(calendar_id).attributes["message"]
            == "Recovered Sunday event"
        )
        response = await client.get(path, headers={"If-None-Match": etag})
        assert response.status == 200
        body = await response.text()
        assert body.count("BEGIN:VEVENT") == 2
        assert body.count("SUMMARY:Recovered Sunday event") == 1
        assert "SUMMARY:Next Monday event" in body
        assert "Partial replacement" not in body
        response = await _render_digest(hass, {ATTR_FORCE_REFRESH: False})
        assert response["metadata"]["included_count"] == 1
        assert "Recovered Sunday event" in response["html"]
        assert response["html"].index("Recovered") < response["html"].index(
            "Next Monday event"
        )
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
async def selection_calendar(hass: HomeAssistant) -> LibraryCalendar:
    """Three real source events, including one with a fallback duration."""

    events = tuple(
        make_event(
            title=f"Storytime {hour}",
            event_date=date(2026, 7, 22),
            start_time=time(hour),
            description="Stories and songs.",
            link=f"https://example.test/events/storytime-{hour}",
            image_url="",
            branch=BRANCHES["IND"],
            age_categories=("Baby",),
            end_at=datetime.combine(date(2026, 7, 22), time(hour + 1))
            if hour != 12
            else None,
        )
        for hour in (10, 11, 12)
    )
    entry = make_config_entry(data=PROFILE_INPUT | {CONF_BIRTH_DATE: "2025-11-15"})
    entry.add_to_hass(hass)
    coordinator = make_coordinator(hass, entry, Mock(spec=LibraryClient))
    coordinator.data = LibraryData(
        events, {}, {}, {}, datetime(2026, 7, 22, tzinfo=UTC)
    )
    return LibraryCalendar(entry, coordinator)


@pytest.mark.parametrize(
    ("hour", "expected_hour"), ((9, 10), (11, 11), (12, 12), (13, None))
)
def test_calendar_constructs_only_the_current_or_next_native_event(
    selection_calendar: LibraryCalendar, hour: int, expected_hour: int | None
) -> None:
    with (
        patch(
            "custom_components.free_library_events.calendar.dt_util.now",
            return_value=datetime(2026, 7, 22, hour, tzinfo=LOCAL_TIME_ZONE),
        ),
        patch(
            "custom_components.free_library_events.calendar.CalendarEvent",
            wraps=CalendarEvent,
        ) as construct,
    ):
        event = selection_calendar.event

    assert construct.call_count == (0 if expected_hour is None else 1)
    if expected_hour is None:
        assert event is None
    else:
        assert isinstance(event, CalendarEvent)
        assert event.start == datetime(
            2026, 7, 22, expected_hour, tzinfo=LOCAL_TIME_ZONE
        )
        assert event.end == datetime(
            2026, 7, 22, expected_hour + 1, tzinfo=LOCAL_TIME_ZONE
        )
        assert event.uid == event_identity(
            selection_calendar.coordinator.data.events[expected_hour - 10]
        )
        if expected_hour == 12:
            assert "60 minutes as a fallback" in event.description


@pytest.mark.parametrize(
    ("start_hour", "end_hour", "expected_hours"),
    (
        (9, 10, []),
        (10, 11, [10]),
        (11, 12, [11]),
        (12, 14, [12]),
        (13, 14, []),
        (9, 14, [10, 11, 12]),
    ),
)
async def test_calendar_converts_only_events_overlapping_the_requested_range(
    hass: HomeAssistant,
    selection_calendar: LibraryCalendar,
    start_hour: int,
    end_hour: int,
    expected_hours: list[int],
) -> None:
    with patch(
        "custom_components.free_library_events.calendar.CalendarEvent",
        wraps=CalendarEvent,
    ) as construct:
        events = await selection_calendar.async_get_events(
            hass,
            datetime(2026, 7, 22, start_hour, tzinfo=LOCAL_TIME_ZONE).astimezone(UTC),
            datetime(2026, 7, 22, end_hour, tzinfo=LOCAL_TIME_ZONE).astimezone(UTC),
        )

    assert construct.call_count == len(expected_hours)
    assert [
        event.start_datetime_local.astimezone(LOCAL_TIME_ZONE).hour for event in events
    ] == expected_hours
    assert all(isinstance(event, CalendarEvent) for event in events)


async def test_calendar_overlaps_the_second_repeated_hour(
    hass: HomeAssistant, selection_calendar: LibraryCalendar
) -> None:
    event = replace(
        selection_calendar.coordinator.data.events[0],
        event_date=date(2026, 11, 1),
        start_time=time(1, 30),
        end_at=None,
    )
    coordinator = selection_calendar.coordinator
    coordinator.data = replace(coordinator.data, events=(event,))
    second_115 = datetime(2026, 11, 1, 1, 15, tzinfo=LOCAL_TIME_ZONE, fold=1)
    second_130 = second_115.replace(minute=30)
    with patch(
        "custom_components.free_library_events.calendar.dt_util.now",
        return_value=second_115,
    ):
        current = selection_calendar.event

    assert current is not None
    assert current.start == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert current.end == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    assert await selection_calendar.async_get_events(hass, second_115, second_130) == [
        current
    ]
    assert (
        await selection_calendar.async_get_events(
            hass, second_130, second_130.replace(minute=45)
        )
        == []
    )
    webcal = render_icalendar(
        build_calendar_items(
            (event,),
            entry_config(
                selection_calendar._entry.data, selection_calendar._entry.options
            ),
        ),
        fetched_at=datetime(2026, 11, 1, tzinfo=UTC),
        refresh_seconds=3600,
    )
    assert "DTSTART:20261101T053000Z\r\nDTEND:20261101T063000Z\r\n" in webcal


async def test_calendar_classifies_each_snapshot_once(
    hass: HomeAssistant,
    selection_calendar: LibraryCalendar,
) -> None:
    coordinator = selection_calendar.coordinator
    events = coordinator.data.events
    with patch(
        "custom_components.free_library_events.matching.classify_event",
        wraps=classify_event,
    ) as classify:
        first = selection_calendar._calendar_items()
        assert selection_calendar._calendar_items() is first
        assert classify.call_count == len(events)

        hass.config_entries.async_update_entry(
            selection_calendar._entry,
            options={**selection_calendar._entry.options, CONF_CALENDAR_DURATION: 45},
        )
        updated = selection_calendar._calendar_items()
        assert updated[-1].end == first[-1].end - timedelta(minutes=15)
        assert classify.call_count == 2 * len(events)

        hass.config_entries.async_update_entry(
            selection_calendar._entry,
            options={
                **selection_calendar._entry.options,
                CONF_CALENDAR_DURATION: 45,
                CONF_WEBCAL_NAME: "Updated calendar",
            },
        )
        renamed = selection_calendar._calendar_items()
        assert renamed == updated
        assert renamed is not updated
        assert selection_calendar._calendar_items() is renamed
        assert classify.call_count == 3 * len(events)

        coordinator.data = replace(coordinator.data, events=events[:2])
        assert len(selection_calendar._calendar_items()) == 2


async def test_calendar_keeps_recurring_series_occurrences_distinct(
    hass: HomeAssistant, selection_calendar: LibraryCalendar
) -> None:
    first = replace(
        selection_calendar.coordinator.data.events[0],
        event_date=date(2026, 7, 20),
        start_time=time(10, 30),
        end_at=None,
    )
    second = replace(first, event_date=date(2026, 7, 27))
    coordinator = selection_calendar.coordinator
    coordinator.data = replace(coordinator.data, events=(first, second))

    rendered = await selection_calendar.async_get_events(
        hass, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
    )

    assert [item.uid for item in rendered] == [
        event_identity(first),
        event_identity(second),
    ]
    assert rendered[0].uid != rendered[1].uid


@pytest.mark.parametrize(
    ("venue", "modality", "categories", "expected_location", "expected_context"),
    (
        (
            "Maple Square Park",
            "in_person",
            ("Toddler", "Baby", "Baby"),
            "Maple Square Park, Philadelphia, PA",
            "Library age listing: Baby · Toddler\n\nHosted by Independence Library",
        ),
        (
            "Maple Square Park",
            "hybrid",
            ("Baby",),
            "Maple Square Park, Philadelphia, PA (hybrid)",
            "Library age listing: Baby\n\nHosted by Independence Library",
        ),
        (
            "Maple Square Park",
            "online",
            ("Baby",),
            "Online",
            "Library age listing: Baby",
        ),
        (
            "",
            "in_person",
            (),
            "Independence Library, 18 South 7th Street, Philadelphia, PA 19106-2314",
            "",
        ),
    ),
)
async def test_calendar_and_webcal_preserve_publisher_context_without_changing_location(
    hass: HomeAssistant,
    venue: str,
    modality: Literal["in_person", "online", "hybrid"],
    categories: tuple[str, ...],
    expected_location: str,
    expected_context: str,
) -> None:
    event = make_event(
        title="Family Storytime",
        event_date=date(2026, 7, 22),
        start_time=time(10, 30),
        description="Stories and songs for babies with caregivers.",
        link="https://example.test/events/family-storytime",
        image_url="",
        branch=BRANCHES["IND"],
        age_categories=categories,
        end_at=datetime.combine(date(2026, 7, 22), time(11, 15)),
        venue=venue,
        modality=modality,
    )
    profile = PROFILE_INPUT | {CONF_BIRTH_DATE: "2025-11-15"}
    entry = make_config_entry(data=profile)
    coordinator = make_coordinator(hass, entry, Mock(spec=LibraryClient))
    coordinator.data = LibraryData(
        (event,), {}, {}, {}, datetime(2026, 7, 22, tzinfo=UTC)
    )
    calendar = LibraryCalendar(entry, coordinator)
    ha_items = await calendar.async_get_events(
        hass, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
    )

    expected_description = "\n\n".join(
        part
        for part in (
            event.description,
            expected_context,
            "Official details: https://example.test/events/family-storytime",
        )
        if part
    )
    assert len(ha_items) == 1
    assert ha_items[0].description == expected_description
    assert ha_items[0].location == expected_location
    assert ha_items[0].uid == (
        "https://example.test/events/family-storytime:IND:2026-07-22:10:30:00"
    )


async def test_webcal_urls_disclose_internal_only_scope(hass: HomeAssistant) -> None:
    hass.config.external_url = None
    hass.config.internal_url = "http://ha.internal.test:8123"

    urls = webcal_subscription_urls(hass, "synthetic-internal-url-token")

    assert urls.http_url.startswith("http://ha.internal.test:8123/api/")
    assert urls.webcal_url.startswith("webcal://ha.internal.test:8123/api/")
    assert urls.external_url_configured is False


@pytest.mark.parametrize(
    ("venue", "modality", "weather_permitting", "expected_location", "has_note"),
    (
        (
            "",
            "in_person",
            False,
            "Location depends on weather; check the official listing",
            True,
        ),
        (
            "Shakespeare Park",
            "in_person",
            False,
            "Location depends on weather; check the official listing",
            True,
        ),
        ("", "online", False, "Online", False),
        (
            "Shakespeare Park",
            "in_person",
            True,
            "Shakespeare Park, Philadelphia, PA",
            False,
        ),
    ),
)
async def test_native_calendars_explain_conditional_venue_without_changing_occurrence(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    venue: str,
    modality: Literal["in_person", "online", "hybrid"],
    weather_permitting: bool,
    expected_location: str,
    has_note: bool,
) -> None:
    description = (
        "Join Miss Mary for stories, songs, rhymes, and bounces! Stay for playtime "
        "immediately following storytime! Intended for our friends ages 2 and under "
        "and their caregivers.\n\nCooler weather? We'll have storytime in the auditorium "
        "on the ground floor! Warmer weather? We'll be in Shakespeare Park, "
        "across the street from the library!"
    )
    if weather_permitting:
        description = (
            "Stories and songs for babies in Shakespeare Park, weather permitting."
        )
    event = make_event(
        title="Baby & Toddler Storytime!",
        event_date=date(2026, 9, 28),
        start_time=time(10, 30),
        description=description,
        link="https://libwww.freelibrary.org/calendar/event/174699",
        image_url="",
        branch=BRANCHES["CEN"],
        age_categories=("Baby", "Toddler"),
        venue=venue,
        room="" if weather_permitting else "ground floor",
        modality=modality,
    )
    profile = PROFILE_INPUT | {CONF_BIRTH_DATE: "2025-11-15"}
    token = "synthetic-conditional-location-token"
    entry = make_config_entry(
        data=profile,
        options={
            CONF_BRANCHES: ["CEN"],
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
        },
    )
    entry.add_to_hass(hass)

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        if age_category not in {"Baby", "Toddler"}:
            return parsed_feed()
        return parsed_feed(replace(event, age_categories=(age_category,)))

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_feed,
        ),
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime(2026, 9, 21, 12, tzinfo=LOCAL_TIME_ZONE),
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            return_value=Mock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("calendar.free_library_events_calendar")
    assert state is not None
    assert state.attributes["location"] == expected_location
    native_description = state.attributes["description"]
    assert native_description.startswith(description + "\n\n")
    assert "Library age listing: Baby · Toddler" in native_description
    note = "Location depends on weather; check the official listing before traveling."
    assert (note in native_description) is has_note
    expected_host_count = int(bool(venue or has_note) and modality != "online")
    assert (
        native_description.count("Hosted by Parkway Central Library")
        == expected_host_count
    )
    item = build_calendar_items((event,), entry_config(entry.data, entry.options))[0]
    assert item.description == native_description
    assert (
        item.uid
        == "https://libwww.freelibrary.org/calendar/event/174699:CEN:2026-09-28:10:30:00"
    )
    assert item.start == datetime(2026, 9, 28, 10, 30, tzinfo=LOCAL_TIME_ZONE)
    assert item.end == item.start + timedelta(minutes=60)

    client = await hass_client_no_auth()
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 200
    unfolded = (await response.text()).replace("\r\n ", "")
    escaped_description = (
        native_description.replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")
    )
    assert f"DESCRIPTION:{escaped_description}\r\n" in unfolded
    escaped_location = expected_location.replace(";", "\\;").replace(",", "\\,")
    assert f"LOCATION:{escaped_location}\r\n" in unfolded
    assert f"UID:{item.uid}@free-library-events.home-assistant\r\n" in unfolded
    assert profile[CONF_CHILD_NAME] not in unfolded
    assert profile[CONF_BIRTH_DATE] not in unfolded


def test_webcal_serializes_current_filtered_events_as_rfc5545() -> None:
    event = make_event(
        title="Stories, Songs; and Café Fun",
        event_date=date(2026, 7, 22),
        start_time=time(10, 30),
        description=("Stories, songs, and café activities. " * 8).strip(),
        link="https://example.test/events/storytime-1001",
        image_url="",
        branch=BRANCHES["IND"],
        age_categories=("Baby",),
    )
    items = build_calendar_items(
        (event,),
        USER_INPUT | {CONF_BIRTH_DATE: "2025-11-15", CONF_AGE_LEEWAY: 0},
    )

    rendered = render_icalendar(
        items,
        fetched_at=datetime(2026, 7, 19, 16, 15, tzinfo=ZoneInfo("UTC")),
        refresh_seconds=21600,
        calendar_name="Neighborhood Library Events",
    )
    unfolded = rendered.replace("\r\n ", "")

    assert rendered.startswith("BEGIN:VCALENDAR\r\n")
    assert rendered.endswith("END:VCALENDAR\r\n")
    assert "\n" not in rendered.replace("\r\n", "")
    assert all(len(line.encode("utf-8")) <= 75 for line in rendered.split("\r\n"))
    assert "METHOD:PUBLISH\r\n" in rendered
    assert "X-WR-CALNAME:Neighborhood Library Events\r\n" in rendered
    assert "REFRESH-INTERVAL;VALUE=DURATION:PT6H\r\n" in rendered
    assert "X-PUBLISHED-TTL:PT6H\r\n" in rendered
    assert "DTSTAMP:20260719T161500Z\r\n" in rendered
    assert "DTSTART:20260722T143000Z\r\n" in rendered
    assert "DTEND:20260722T153000Z\r\n" in rendered
    assert "SUMMARY:Stories\\, Songs\\; and Café Fun\r\n" in unfolded
    assert "URL:https://example.test/events/storytime-1001\r\n" in unfolded
    assert "Official details: https://example.test/events/storytime-1001" in unfolded
    assert USER_INPUT[CONF_CHILD_NAME] not in rendered


async def test_webcal_view_is_token_gated_dynamic_and_unloads(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    token = "valid-synthetic-subscription-token"
    entry = make_config_entry(
        options={
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
            CONF_WEBCAL_NAME: "Neighborhood Library Events",
        },
    )
    entry.add_to_hass(hass)

    async def fetch_filtered(branch, age_category, _coverage_end=None):
        event = replace(
            _baby_storytime(branch, age_category),
            title=f"{branch.name} Storytime",
        )
        return parsed_feed(event)

    with patch(
        "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
        side_effect=fetch_filtered,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    client = await hass_client_no_auth()
    response = await client.get(WEBCAL_PATH.format(token="wrong-token"))
    assert response.status == 404
    response = await client.head(WEBCAL_PATH.format(token="wrong-token"))
    assert response.status == 404
    response = await client.get(WEBCAL_PATH.format(token="invalid-☃"))
    assert response.status == 404

    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 200
    assert response.headers["Content-Type"] == "text/calendar; charset=utf-8"
    assert response.headers["Content-Disposition"] == (
        'inline; filename="free-library-events.ics"'
    )
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["ETag"].startswith('"')
    assert response.headers["ETag"].endswith('"')
    first_body = await response.text()
    first_etag = response.headers["ETag"]
    first_last_modified = response.headers["Last-Modified"]
    first_length = response.headers["Content-Length"]
    assert "Storytime" in first_body
    assert "Library age listing: Baby" in first_body.replace("\r\n ", "")
    assert "X-WR-CALNAME:Neighborhood Library Events" in first_body
    assert USER_INPUT[CONF_CHILD_NAME] not in first_body

    response = await client.head(WEBCAL_PATH.format(token=token))
    assert response.status == 200
    assert response.headers["Content-Type"] == "text/calendar; charset=utf-8"
    assert response.headers["Content-Disposition"] == (
        'inline; filename="free-library-events.ics"'
    )
    assert response.headers["ETag"] == first_etag
    assert response.headers["Content-Length"] == first_length
    assert await response.read() == b""

    for request in (client.head, client.get):
        response = await request(
            WEBCAL_PATH.format(token=token), headers={"If-None-Match": first_etag}
        )
        assert response.status == 304
        assert response.headers["ETag"] == first_etag

    response = await client.get(
        WEBCAL_PATH.format(token=token), headers={"If-None-Match": "*"}
    )
    assert response.status == 304

    response = await client.get(
        WEBCAL_PATH.format(token=token),
        headers={"If-Modified-Since": first_last_modified},
    )
    assert response.status == 304
    assert response.headers["Last-Modified"] == first_last_modified

    response = await client.get(
        WEBCAL_PATH.format(token=token),
        headers={
            "If-None-Match": '"different-representation"',
            "If-Modified-Since": first_last_modified,
        },
    )
    assert response.status == 200
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert token not in repr(diagnostics)
    assert CONF_WEBCAL_TOKEN not in repr(diagnostics)

    coordinator = entry.runtime_data
    assert coordinator.data is not None
    changed_at = max(entry.modified_at, coordinator.data.fetched_at) + timedelta(
        seconds=2
    )
    with patch("homeassistant.config_entries.utcnow", return_value=changed_at):
        hass.config_entries.async_update_entry(
            entry,
            options={**entry.options, CONF_WEBCAL_NAME: "Renamed Library Events"},
        )
    response = await client.get(
        WEBCAL_PATH.format(token=token),
        headers={"If-Modified-Since": first_last_modified},
    )
    assert response.status == 200
    assert response.headers["ETag"] != first_etag
    assert response.headers["Last-Modified"] == format_datetime(
        changed_at.replace(microsecond=0), usegmt=True
    )
    renamed_etag = response.headers["ETag"]
    renamed_body = await response.text()
    assert "X-WR-CALNAME:Renamed Library Events" in renamed_body
    assert f"DTSTAMP:{changed_at:%Y%m%dT%H%M%SZ}" in renamed_body

    added_event = make_event(
        title="Newly fetched event",
        event_date=date(2026, 7, 23),
        start_time=time(14, 0),
        description="A newly cached library event.",
        link="https://example.test/events/newly-fetched",
        image_url="",
        branch=BRANCHES["IND"],
        age_categories=("Baby",),
    )
    coordinator = entry.runtime_data
    assert coordinator.data is not None
    coordinator.data = replace(
        coordinator.data,
        events=(*coordinator.data.events, added_event),
        fetched_at=changed_at + timedelta(minutes=1),
    )

    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 200
    assert response.headers["ETag"] != renamed_etag
    assert response.headers["Last-Modified"] == format_datetime(
        (changed_at + timedelta(minutes=1)).replace(microsecond=0), usegmt=True
    )
    assert "Newly fetched event" in await response.text()

    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_PUBLISH_WEBCAL: False,
            CONF_WEBCAL_TOKEN: token,
        },
    )
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 404
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
        },
    )
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 200

    assert await hass.config_entries.async_unload(entry.entry_id)
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 404


async def test_webcal_only_options_edit_applies_live_without_reload(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
) -> None:
    token = "live-synthetic-subscription-token"
    entry = make_config_entry(
        options={
            **BEHAVIOR_INPUT,
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
            CONF_WEBCAL_NAME: "Original Library Events",
        },
    )
    entry.add_to_hass(hass)

    with patch.object(
        LibraryClient, "async_fetch_feed", autospec=True, return_value=parsed_feed()
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data
    client = await hass_client_no_auth()
    hass.config.external_url = "https://ha.example.test"

    async def edit_webcal(user_input: dict[str, Any]) -> None:
        result = await _open_options_step(hass, entry, "webcal")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input
        )
        if result["type"] is FlowResultType.FORM:
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {}
            )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

    await edit_webcal(
        {CONF_PUBLISH_WEBCAL: True, CONF_WEBCAL_NAME: "Renamed Library Events"}
    )
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is coordinator
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 200
    assert "X-WR-CALNAME:Renamed Library Events" in await response.text()

    await edit_webcal(
        {CONF_PUBLISH_WEBCAL: False, CONF_WEBCAL_NAME: "Renamed Library Events"}
    )
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is coordinator
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 404


@pytest.mark.parametrize("sparse", (False, True), ids=("full", "sparse"))
@pytest.mark.parametrize(
    ("changes", "reloads"),
    (
        ({CONF_WEBCAL_NAME: "Renamed"}, False),
        ({CONF_PUBLISH_WEBCAL: False, CONF_WEBCAL_TOKEN: "other"}, False),
        ({CONF_FILTER_MODE: "Strict"}, True),
        ({CONF_WEBCAL_NAME: "Renamed", CONF_SCAN_INTERVAL: 43200}, True),
    ),
)
async def test_options_flow_reloads_unless_only_webcal_keys_change(
    hass: HomeAssistant, changes: dict[str, Any], reloads: bool, sparse: bool
) -> None:
    webcal_options = {
        CONF_PUBLISH_WEBCAL: True,
        CONF_WEBCAL_TOKEN: "synthetic-token",
        CONF_WEBCAL_NAME: "Library Events",
    }
    options = webcal_options if sparse else {**BEHAVIOR_INPUT, **webcal_options}
    entry = make_config_entry(data=PROFILE_INPUT, options=options)
    entry.add_to_hass(hass)
    flow = FreeLibraryEventsOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id

    current = normalize_options(entry.options)
    flow._save_options(normalize_options(current | changes))

    assert flow.automatic_reload is reloads


async def test_coordinator_recomputes_age_feeds_as_time_advances(
    hass: HomeAssistant,
) -> None:
    """The same config entry advances to new official feeds without hard-coding."""

    entry = make_config_entry()

    client = types.SimpleNamespace(
        async_fetch_feed=AsyncMock(return_value=parsed_feed())
    )
    coordinator = make_coordinator(
        hass,
        entry,
        client,
        branches=(BRANCHES["CEN"],),
        birth_date=date(2008, 8, 15),
    )

    with patch(
        "custom_components.free_library_events.coordinator.dt_util.now",
        return_value=datetime(2026, 4, 1, tzinfo=LOCAL_TIME_ZONE),
    ):
        await coordinator._async_update_data()
    assert [call.args[1] for call in client.async_fetch_feed.await_args_list] == [
        "Baby",
        "Toddler",
        "Preschool",
        "School Age",
        "Young Adult",
    ]

    client.async_fetch_feed.reset_mock()
    with patch(
        "custom_components.free_library_events.coordinator.dt_util.now",
        return_value=datetime(2026, 10, 1, tzinfo=LOCAL_TIME_ZONE),
    ):
        await coordinator._async_update_data()
    assert [call.args[1] for call in client.async_fetch_feed.await_args_list] == [
        "Young Adult",
        "Adult",
    ]


@pytest.mark.parametrize(
    ("reference", "monday", "sunday"),
    (
        (date(2026, 7, 17), date(2026, 7, 20), date(2026, 7, 26)),
        (date(2026, 7, 20), date(2026, 7, 20), date(2026, 7, 26)),
        (date(2026, 7, 21), date(2026, 7, 27), date(2026, 8, 2)),
    ),
)
async def test_digest_week_matches_acquisition_horizon(
    hass: HomeAssistant, reference: date, monday: date, sunday: date
) -> None:
    entry = make_config_entry(options={CONF_BRANCHES: ["CEN"]})
    entry.add_to_hass(hass)
    capped = BranchFeed(
        events=(),
        source_count=10,
        parsed_count=10,
        last_event_date=date(2026, 7, 25),
        ordered=True,
    )

    async def expand_feed(_branch, _category, feed, coverage_end):
        return replace(
            feed,
            type_shards_queried=len(OFFICIAL_EVENT_TYPES),
            expanded_through=coverage_end,
        )

    with (
        patch.object(LibraryClient, "async_fetch_feed", return_value=capped),
        patch.object(
            LibraryClient, "async_expand_feed", side_effect=expand_feed
        ) as expand,
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime.combine(reference, time(12), tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        response = await _render_digest(hass, {ATTR_FORCE_REFRESH: False})

    assert {call.args[3] for call in expand.await_args_list} == {sunday}
    assert response["metadata"]["week_start"] == monday.isoformat()
    assert response["metadata"]["week_end"] == sunday.isoformat()
    assert response["metadata"]["source_warnings"] == []


@pytest.mark.parametrize(
    "operational_failure", (False, True), ids=("healthy-limit", "failed-source")
)
async def test_supplemental_coverage_disclosure(
    hass: HomeAssistant, operational_failure: bool
) -> None:
    entry = make_config_entry()
    entry.add_to_hass(hass)

    async def fetch_feed(branch, age_category, _coverage_end=None):
        if not operational_failure:
            is_limited = age_category == "Young Adult"
            return BranchFeed(
                events=(),
                source_count=10 if is_limited else 1,
                parsed_count=10 if is_limited else 1,
                last_event_date=date(2026, 7, 25 if is_limited else 27),
                ordered=True,
                type_shards_queried=len(OFFICIAL_EVENT_TYPES) if is_limited else 0,
            )
        if branch.code == "SWK" and age_category == "Young Adult":
            raise LibraryApiError(SOURCE_ERROR_REQUEST_FAILED)
        return parsed_feed(_baby_storytime(branch, age_category))

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_feed,
        ),
        patch(
            "homeassistant.util.dt.now",
            return_value=datetime(2026, 7, 18, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        status = hass.states.get("sensor.free_library_events_status")
        response = await _render_digest(hass, {ATTR_FORCE_REFRESH: False})

    metadata = response["metadata"]
    if operational_failure:
        assert "Some library listings couldn’t be read" in response["message"]
        assert "Charles Santore Library — Young Adult" not in response["message"]
        assert "offline" not in response["message"]
        assert metadata["supplemental_age_failures"] == [
            (
                "Charles Santore Library — Young Adult could not be loaded: "
                "library source request failed"
            )
        ]
    else:
        assert status is not None
        assert status.state == "limited"
        assert status.attributes["current_age_coverage_complete"] is True
        assert status.attributes["supplemental_age_coverage_complete"] is False
        assert status.attributes["supplemental_age_failures"] == []
        assert len(status.attributes["supplemental_age_limitations"]) == 4
        assert len(status.attributes["expanded_capped_sources"]) == 4
        assert metadata["supplemental_age_failures"] == []
        assert len(metadata["supplemental_age_limitations"]) == 4
        assert (
            metadata["expanded_capped_sources"]
            == status.attributes["expanded_capped_sources"]
        )
        assert "Some feed requests failed" not in response["message"]


async def test_coordinator_retains_partial_source_success(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    private_detail = "synthetic private source detail"
    success = parsed_feed()

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        if age_category == "Baby":
            return success
        if age_category == "Toddler":
            return object()
        if age_category == "Preschool":
            raise RuntimeError(private_detail)
        raise LibraryApiError(SOURCE_ERROR_REQUEST_FAILED)

    client = types.SimpleNamespace(async_fetch_feed=AsyncMock(side_effect=fetch_feed))
    coordinator = make_coordinator(hass, entry, client)
    data = await coordinator._async_update_data()
    assert data.source_counts == {"SWK": 0}
    assert data.source_errors == {
        "SWK:Toddler": SOURCE_ERROR_UNEXPECTED,
        "SWK:Preschool": SOURCE_ERROR_UNEXPECTED,
        "SWK:School Age": SOURCE_ERROR_REQUEST_FAILED,
        "SWK:Young Adult": SOURCE_ERROR_REQUEST_FAILED,
    }
    assert private_detail not in repr(data)
    assert data.source_statuses == {"SWK:Baby": success}
    assert coordinator.last_attempt is not None
    assert coordinator.last_attempt.requested_source_count == 5
    assert coordinator.last_attempt.successful_source_count == 1
    assert coordinator.last_attempt.failed_source_count == 4
    assert coordinator.last_attempt.retryable_failure_count == 0
    assert coordinator.last_attempt.expedited_retry_scheduled is False
    with pytest.raises(TypeError):
        data.source_counts["SWK"] = 1
    with pytest.raises(TypeError):
        data.source_statuses["SWK:Toddler"] = success
    with pytest.raises(TypeError):
        data.source_errors["SWK:Baby"] = SOURCE_ERROR_REQUEST_FAILED


def test_library_data_detaches_nested_mappings() -> None:
    source_counts = {"SWK": 1}
    source_statuses: dict[str, BranchFeed] = {}
    source_errors = {"SWK:Baby": SOURCE_ERROR_REQUEST_FAILED}
    snapshot = LibraryData(
        events=(),
        source_counts=source_counts,
        source_statuses=source_statuses,
        source_errors=source_errors,
        fetched_at=datetime(2026, 8, 8, tzinfo=ZoneInfo("UTC")),
    )

    source_counts["SWK"] = 2
    source_statuses["SWK:Baby"] = Mock()
    source_errors.clear()

    assert snapshot.source_counts == {"SWK": 1}
    assert snapshot.source_statuses == {}
    assert snapshot.source_errors == {
        "SWK:Baby": SOURCE_ERROR_REQUEST_FAILED,
    }


async def test_diagnostics_categorize_unexpected_coordinator_exception(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    private_detail = "synthetic private coordinator detail"
    entry.runtime_data = types.SimpleNamespace(
        data=None,
        last_update_success=False,
        last_exception=RuntimeError(private_detail),
    )

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["coordinator"]["last_error_category"] == "unexpected"
    assert private_detail not in repr(diagnostics)


async def test_coordinator_retains_complete_failure_evidence_without_retrying_policy_errors(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    client = types.SimpleNamespace(
        async_fetch_feed=AsyncMock(
            side_effect=LibraryApiError(SOURCE_ERROR_REQUEST_FAILED)
        )
    )
    coordinator = make_coordinator(hass, entry, client)
    with pytest.raises(UpdateFailed) as failure:
        await coordinator._async_update_data()

    assert failure.value.translation_domain == DOMAIN
    assert failure.value.translation_key == "library_source_update_failed"
    assert failure.value.retry_after is None
    assert coordinator.last_attempt is not None
    assert coordinator.last_attempt.requested_source_count == 5
    assert coordinator.last_attempt.successful_source_count == 0
    assert coordinator.last_attempt.failed_source_count == 5
    assert coordinator.last_attempt.retryable_failure_count == 0
    assert coordinator.last_attempt.error_category_counts == {
        SOURCE_ERROR_REQUEST_FAILED: 5
    }
    assert coordinator.last_attempt.expedited_retry_scheduled is False
    with pytest.raises(TypeError):
        coordinator.last_attempt.source_errors["SWK:Baby"] = SOURCE_ERROR_UNEXPECTED


async def test_coordinator_bounds_expedited_retry_and_exposes_current_attempt(
    hass: HomeAssistant,
) -> None:
    entry = make_config_entry()
    client = types.SimpleNamespace(
        async_fetch_feed=AsyncMock(
            side_effect=LibraryApiError(
                SOURCE_ERROR_REQUEST_FAILED,
                retryable=True,
            )
        )
    )
    coordinator = make_coordinator(hass, entry, client)

    with pytest.raises(UpdateFailed) as first_failure:
        await coordinator._async_update_data()

    assert first_failure.value.retry_after == 5 * 60
    assert coordinator.last_attempt is not None
    assert coordinator.last_attempt.retryable_failure_count == 5
    assert coordinator.last_attempt.expedited_retry_scheduled is True

    with pytest.raises(UpdateFailed) as second_failure:
        await coordinator._async_update_data()

    assert second_failure.value.retry_after is None
    assert coordinator.last_attempt is not None
    assert coordinator.last_attempt.expedited_retry_scheduled is False

    success = parsed_feed()
    client.async_fetch_feed.side_effect = None
    client.async_fetch_feed.return_value = success
    data = await coordinator._async_update_data()
    coordinator.async_set_updated_data(data)
    assert coordinator.last_attempt is not None
    assert coordinator.last_attempt.successful_source_count == 5

    client.async_fetch_feed.return_value = None
    client.async_fetch_feed.side_effect = LibraryApiError(
        SOURCE_ERROR_REQUEST_FAILED,
        retryable=True,
    )
    with pytest.raises(UpdateFailed) as recovered_streak_failure:
        await coordinator._async_update_data()

    assert recovered_streak_failure.value.retry_after == 5 * 60
    coordinator.async_set_update_error(recovered_streak_failure.value)
    entry.runtime_data = coordinator
    status = LibraryStatusSensor(entry, coordinator)
    status_attributes = status.extra_state_attributes
    assert status.available is True
    assert status.native_value == "error"
    assert status_attributes["cached_events"] == 0
    assert status_attributes["last_attempt_requested_sources"] == 5
    assert status_attributes["last_attempt_successful_sources"] == 0
    assert status_attributes["last_attempt_failed_sources"] == 5
    assert status_attributes["last_attempt_retryable_failures"] == 5
    assert status_attributes["last_attempt_error_categories"] == {
        SOURCE_ERROR_REQUEST_FAILED: 5
    }
    assert status_attributes["expedited_retry_scheduled"] is True
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["cached_event_count"] == 0
    assert {
        name: source["available"] for name, source in diagnostics["sources"].items()
    } == {
        "Charles Santore Library — Baby": True,
        "Charles Santore Library — Toddler": True,
        "Charles Santore Library — Preschool": True,
        "Charles Santore Library — School Age": True,
        "Charles Santore Library — Young Adult": True,
    }
    assert diagnostics["last_attempt"] == {
        "completed_at": coordinator.last_attempt.completed_at.isoformat(),
        "requested_source_count": 5,
        "successful_source_count": 0,
        "failed_source_count": 5,
        "retryable_failure_count": 5,
        "error_category_counts": {SOURCE_ERROR_REQUEST_FAILED: 5},
        "expedited_retry_scheduled": True,
        "sources": {
            f"Charles Santore Library — {category}": {
                "available": False,
                "error_category": SOURCE_ERROR_REQUEST_FAILED,
            }
            for category in (
                "Baby",
                "Toddler",
                "Preschool",
                "School Age",
                "Young Adult",
            )
        },
    }


def _baby_storytime(branch: Branch, age_category: str) -> Event:
    return make_event(
        title="Baby Storytime",
        event_date=date(2026, 7, 22),
        start_time=time(10, 30),
        description="Stories and songs for babies with caregivers.",
        link=f"https://example.test/events/{branch.code.lower()}-1001",
        image_url="",
        branch=branch,
        age_categories=(age_category,),
    )


async def _press_refresh(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.free_library_events_refresh_events"},
        blocking=True,
    )


async def _render_digest(hass: HomeAssistant, data: dict[str, Any]) -> ServiceResponse:
    response = await hass.services.async_call(
        DOMAIN, SERVICE_RENDER_DIGEST, data, blocking=True, return_response=True
    )
    assert response is not None
    return response


async def _open_options_step(
    hass: HomeAssistant, entry: MockConfigEntry, step: str
) -> ConfigFlowResult:
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    return await manager.async_configure(result["flow_id"], {"next_step_id": step})
