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

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import CalendarEvent
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import (
    REQUEST_REFRESH_DEFAULT_COOLDOWN,
    UpdateFailed,
)
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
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
    entry_options,
    normalize_options,
    normalize_profile,
)
from custom_components.free_library_events.config_flow import (
    FreeLibraryEventsOptionsFlow,
)
from custom_components.free_library_events.const import (
    ATTR_EMBED_IMAGES,
    ATTR_FORCE_REFRESH,
    CONF_BIRTH_DATE,
    CONF_BRANCHES,
    CONF_CALENDAR_DURATION,
    CONF_CHILD_NAME,
    CONF_FILTER_MODE,
    CONF_PUBLISH_WEBCAL,
    CONF_SCAN_INTERVAL,
    CONF_WEBCAL_NAME,
    CONF_WEBCAL_TOKEN,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
    SERVICE_RENDER_DIGEST,
)
from custom_components.free_library_events.coordinator import (
    LibraryData,
    LibraryDataCoordinator,
)
from custom_components.free_library_events.diagnostics import (
    async_get_config_entry_diagnostics,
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
from tests.feed_support import empty_feed

LOCAL_TIME_ZONE = ZoneInfo("America/New_York")
AFTER_REFRESH_COOLDOWN = timedelta(seconds=REQUEST_REFRESH_DEFAULT_COOLDOWN + 1)

USER_INPUT = {
    CONF_CHILD_NAME: "Avery",
    CONF_BIRTH_DATE: "2025-01-15",
    CONF_BRANCHES: list(BRANCHES),
    CONF_FILTER_MODE: "Recommended",
    CONF_CALENDAR_DURATION: 60,
    CONF_SCAN_INTERVAL: 21600,
}

PROFILE_INPUT = {
    CONF_CHILD_NAME: "Avery",
    CONF_BIRTH_DATE: "2025-01-15",
    CONF_BRANCHES: ["SWK", "CEN"],
}

BEHAVIOR_INPUT = {
    CONF_FILTER_MODE: "Recommended",
    CONF_CALENDAR_DURATION: 60,
    CONF_SCAN_INTERVAL: 21600,
}


async def test_user_flow_creates_single_entry(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "custom_components.free_library_events.async_setup_entry",
        new_callable=AsyncMock,
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            PROFILE_INPUT,
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Free Library Events"
    assert result["data"] == PROFILE_INPUT


async def test_reconfigure_flow_updates_profile_data_only(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        title="Free Library Events",
        data={**PROFILE_INPUT, "future_profile": {"enabled": True}},
        options=BEHAVIOR_INPUT,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    updated_profile = PROFILE_INPUT | {
        CONF_CHILD_NAME: "Jordan",
        CONF_BRANCHES: ["IND", "PCI"],
    }
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], updated_profile
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == updated_profile | {"future_profile": {"enabled": True}}
    assert entry.options == BEHAVIOR_INPUT
    schedule_reload.assert_called_once_with(entry.entry_id)


async def test_reconfigure_flow_does_not_reload_unchanged_profile(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options=BEHAVIOR_INPUT,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    with patch.object(hass.config_entries, "async_schedule_reload") as schedule_reload:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], PROFILE_INPUT
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == PROFILE_INPUT
    schedule_reload.assert_not_called()


async def test_user_flow_rejects_duplicate_entry(hass: HomeAssistant) -> None:
    _entry().add_to_hass(hass)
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
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options={**BEHAVIOR_INPUT, **future_option},
    )
    entry.add_to_hass(hass)
    hass.config.external_url = "https://ha.example.test"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"
    assert result["menu_options"] == ["behavior", "webcal"]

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

    entry.runtime_data = Mock(source_result_count=2)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PUBLISH_WEBCAL] is True
    assert entry.options[CONF_WEBCAL_TOKEN] == first_token
    assert entry.options[CONF_WEBCAL_NAME] == "Neighborhood Library Events"
    assert "regenerate_webcal_token" not in entry.options
    assert entry.options["future_behavior"] == future_option["future_behavior"]

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["behavior", "webcal", "regenerate_webcal"]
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
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options=original_options,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "regenerate_webcal"}
    )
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
        async_reload.assert_not_awaited()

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
            async_reload.assert_not_awaited()
        elif outcome == "disable":
            assert result["type"] is FlowResultType.CREATE_ENTRY
            assert entry.options[CONF_PUBLISH_WEBCAL] is False
            assert CONF_WEBCAL_TOKEN not in entry.options
            async_reload.assert_not_awaited()
        else:
            assert result["step_id"] == "webcal_url"
            assert new_token in result["description_placeholders"]["webcal_url"]
            assert old_token not in result["description_placeholders"]["webcal_url"]
            assert entry.options == original_options
            async_reload.assert_not_awaited()
            if outcome == "cancel":
                hass.config_entries.options.async_abort(result["flow_id"])
                assert entry.options == original_options
                async_reload.assert_not_awaited()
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


async def test_webcal_preview_rejects_competing_options_update(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options=BEHAVIOR_INPUT,
    )
    entry.add_to_hass(hass)
    hass.config.external_url = "https://ha.example.test"

    webcal_result = await hass.config_entries.options.async_init(entry.entry_id)
    webcal_result = await hass.config_entries.options.async_configure(
        webcal_result["flow_id"], {"next_step_id": "webcal"}
    )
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

    behavior_result = await hass.config_entries.options.async_init(entry.entry_id)
    behavior_result = await hass.config_entries.options.async_configure(
        behavior_result["flow_id"], {"next_step_id": "behavior"}
    )
    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as async_reload:
        behavior_result = await hass.config_entries.options.async_configure(
            behavior_result["flow_id"], {CONF_FILTER_MODE: "Strict"}
        )
        webcal_result = await hass.config_entries.options.async_configure(
            webcal_result["flow_id"], {}
        )

    assert behavior_result["type"] is FlowResultType.CREATE_ENTRY
    assert webcal_result["type"] is FlowResultType.ABORT
    assert webcal_result["reason"] == "options_changed"
    assert entry.options[CONF_FILTER_MODE] == "Strict"
    assert CONF_WEBCAL_TOKEN not in entry.options
    assert async_reload.await_count == 1


async def test_webcal_preview_rejects_external_profile_update(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options=BEHAVIOR_INPUT,
    )
    entry.add_to_hass(hass)
    hass.config.external_url = "https://ha.example.test"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "webcal"}
    )
    with patch(
        "custom_components.free_library_events.config_flow.token_urlsafe",
        return_value="pending-synthetic-subscription-token",
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_PUBLISH_WEBCAL: True,
                CONF_WEBCAL_NAME: "Pending Library Events",
            },
        )
    updated_data = {**entry.data, CONF_CHILD_NAME: "Jordan"}
    hass.config_entries.async_update_entry(entry, data=updated_data)

    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as async_reload:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "options_changed"
    assert entry.data == updated_data
    assert entry.options == BEHAVIOR_INPUT
    async_reload.assert_not_awaited()


async def test_options_flow_disables_webcal_and_removes_token(
    hass: HomeAssistant,
) -> None:
    old_token = "disabled-synthetic-subscription-token"
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options={
            **BEHAVIOR_INPUT,
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: old_token,
            CONF_WEBCAL_NAME: "Free Library Events",
            "future_behavior": {"enabled": True},
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "webcal"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_PUBLISH_WEBCAL: False,
            CONF_WEBCAL_NAME: "Free Library Events",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PUBLISH_WEBCAL] is False
    assert CONF_WEBCAL_TOKEN not in entry.options
    assert entry.options["future_behavior"] == {"enabled": True}


async def test_options_flow_does_not_save_webcal_without_a_home_assistant_url(
    hass: HomeAssistant,
) -> None:
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options=BEHAVIOR_INPUT,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "webcal"}
    )
    with patch(
        "custom_components.free_library_events.webcal.get_url",
        side_effect=NoURLAvailableError,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_PUBLISH_WEBCAL: True,
                CONF_WEBCAL_NAME: "Neighborhood Library Events",
            },
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "webcal"
    assert result["errors"] == {"base": "webcal_url_unavailable"}
    assert CONF_WEBCAL_TOKEN not in entry.options


async def test_options_flow_updates_behavior_without_profile_data(
    hass: HomeAssistant,
) -> None:
    future_option = {"future_behavior": {"enabled": True}}
    entry = _entry(
        title="Free Library Events",
        data=PROFILE_INPUT,
        options={**BEHAVIOR_INPUT, **future_option},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "behavior"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_FILTER_MODE: "Strict"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data == PROFILE_INPUT
    assert entry.options[CONF_FILTER_MODE] == "Strict"
    assert entry.options[CONF_CALENDAR_DURATION] == 60
    assert entry.options[CONF_SCAN_INTERVAL] == 21600
    assert entry.options["future_behavior"] == future_option["future_behavior"]


def test_entry_config_enforces_non_ui_bounds() -> None:
    with pytest.raises(ValueError, match="invalid_calendar_duration"):
        entry_config(USER_INPUT | {CONF_CALENDAR_DURATION: 5}, {})
    with pytest.raises(ValueError, match="invalid_scan_interval"):
        entry_config(USER_INPUT | {CONF_SCAN_INTERVAL: 30}, {})


@pytest.mark.parametrize(
    ("key", "expected_error"),
    (
        (CONF_CALENDAR_DURATION, "invalid_calendar_duration"),
        (CONF_SCAN_INTERVAL, "invalid_scan_interval"),
    ),
)
@pytest.mark.parametrize("value", (None, True, float("inf"), float("nan")))
def test_behavior_rejects_non_integral_values(
    key: str, expected_error: str, value: object
) -> None:
    with pytest.raises(ValueError, match=expected_error):
        normalize_options(BEHAVIOR_INPUT | {key: value})


@pytest.mark.parametrize(
    ("key", "value", "expected_error"),
    (
        (CONF_CALENDAR_DURATION, 60.5, "invalid_calendar_duration"),
        (CONF_SCAN_INTERVAL, 900.5, "invalid_scan_interval"),
    ),
)
def test_behavior_rejects_in_range_fractional_values(
    key: str, value: float, expected_error: str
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
        normalize_profile(PROFILE_INPUT | {CONF_BRANCHES: ["SWK", "UNKNOWN"]})
    with pytest.raises(ValueError, match="branch_required"):
        normalize_profile(PROFILE_INPUT | {CONF_BRANCHES: []})
    with pytest.raises(ValueError, match="invalid_webcal_name"):
        normalize_options(BEHAVIOR_INPUT | {CONF_WEBCAL_NAME: " \n "})
    with pytest.raises(TypeError, match="invalid_webcal_name"):
        normalize_options(BEHAVIOR_INPUT | {CONF_WEBCAL_NAME: None})

    private_detail = "synthetic-private-birth-date"
    with pytest.raises(ValueError, match="invalid_birth_date") as invalid_birth_date:
        normalize_profile(PROFILE_INPUT | {CONF_BIRTH_DATE: private_detail})
    assert invalid_birth_date.value.__cause__ is None
    assert private_detail not in repr(invalid_birth_date.value)


def test_entry_config_rejects_non_string_child_name() -> None:
    with pytest.raises(TypeError, match="invalid_child_name"):
        entry_config(USER_INPUT | {CONF_CHILD_NAME: None}, {})


async def test_older_minor_version_entry_is_rejected(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=PROFILE_INPUT,
        version=1,
        minor_version=CONFIG_ENTRY_MINOR_VERSION - 1,
    )
    entry.add_to_hass(hass)

    assert not await async_migrate_entry(hass, entry)
    assert entry.minor_version == CONFIG_ENTRY_MINOR_VERSION - 1
    assert entry.data == PROFILE_INPUT


async def test_newer_minor_version_entry_is_rejected(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=PROFILE_INPUT,
        version=1,
        minor_version=CONFIG_ENTRY_MINOR_VERSION + 1,
    )
    entry.add_to_hass(hass)

    assert not await async_migrate_entry(hass, entry)
    assert entry.data == PROFILE_INPUT


def test_status_projection_deadline_uses_local_monday_across_dst() -> None:
    spring_now = datetime(2026, 3, 2, tzinfo=LOCAL_TIME_ZONE)
    spring_deadline = _next_projection_deadline(spring_now, LOCAL_TIME_ZONE)
    assert spring_deadline == datetime(2026, 3, 9, tzinfo=LOCAL_TIME_ZONE)
    assert spring_deadline.astimezone(ZoneInfo("UTC")) - spring_now.astimezone(
        ZoneInfo("UTC")
    ) == timedelta(hours=167)

    fall_now = datetime(2026, 10, 26, tzinfo=LOCAL_TIME_ZONE)
    fall_deadline = _next_projection_deadline(fall_now, LOCAL_TIME_ZONE)
    assert fall_deadline == datetime(2026, 11, 2, tzinfo=LOCAL_TIME_ZONE)
    assert fall_deadline.astimezone(ZoneInfo("UTC")) - fall_now.astimezone(
        ZoneInfo("UTC")
    ) == timedelta(hours=169)

    for local_now in (
        datetime(2026, 7, 22, 15, tzinfo=LOCAL_TIME_ZONE),
        datetime(2026, 7, 26, 23, 59, tzinfo=LOCAL_TIME_ZONE),
    ):
        assert _next_projection_deadline(local_now, LOCAL_TIME_ZONE) == datetime(
            2026, 7, 27, tzinfo=LOCAL_TIME_ZONE
        )


@pytest.mark.parametrize("birth_day", range(20, 26))
async def test_setup_status_for_current_week_newborn(
    hass: HomeAssistant, birth_day: int
) -> None:
    await hass.config.async_set_time_zone("America/New_York")
    birth_date = date(2026, 10, birth_day)
    entry = _entry(data=USER_INPUT | {CONF_BIRTH_DATE: birth_date.isoformat()})
    entry.add_to_hass(hass)

    async def fetch_feed(branch, age_category, _coverage_end=None):
        events = tuple(
            Event(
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
        return BranchFeed(
            events=events,
            age_category=age_category,
            source_count=2,
            parsed_count=2,
            last_event_date=birth_date,
            ordered=True,
        )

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


async def test_status_projection_checks_current_week_and_advances_at_monday(
    hass: HomeAssistant,
) -> None:
    await hass.config.async_set_time_zone("America/New_York")
    entry = _entry()
    entry.add_to_hass(hass)
    event = Event(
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
            age_category=age_category,
            source_count=10,
            parsed_count=10,
            last_event_date=event.event_date,
            ordered=True,
            type_shards_queried=len(OFFICIAL_EVENT_TYPES),
            expanded_through=date(2026, 7, 26),
        )

    fetch_mock = AsyncMock(side_effect=fetch_feed)
    tuesday = datetime(2026, 7, 21, tzinfo=LOCAL_TIME_ZONE)
    scheduled: list[tuple[Callable[[datetime], None], datetime, Mock]] = []

    def track_projection(
        _hass: HomeAssistant,
        action: Callable[[datetime], None],
        deadline: datetime,
    ) -> Mock:
        cancel = Mock()
        scheduled.append((action, deadline, cancel))
        return cancel

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            new=fetch_mock,
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            side_effect=track_projection,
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
) -> None:
    await hass.config.async_set_time_zone("America/New_York")
    entry = _entry()
    entry.add_to_hass(hass)
    fetch_mock = AsyncMock(
        side_effect=lambda _branch, age_category, _coverage_end=None: empty_feed(
            age_category
        )
    )
    monday = datetime(2026, 7, 20, 23, 59, tzinfo=LOCAL_TIME_ZONE)
    scheduled: list[tuple[Callable[[datetime], None], datetime, Mock]] = []

    def track_projection(
        _hass: HomeAssistant,
        action: Callable[[datetime], None],
        deadline: datetime,
    ) -> Mock:
        cancel = Mock()
        scheduled.append((action, deadline, cancel))
        return cancel

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            new=fetch_mock,
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            side_effect=track_projection,
        ),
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
) -> None:
    await hass.config.async_set_time_zone("America/New_York")
    entry = _entry()
    entry.add_to_hass(hass)
    fetch_mock = AsyncMock(
        side_effect=lambda _branch, age_category, _coverage_end=None: empty_feed(
            age_category
        )
    )
    scheduled: list[tuple[object, datetime, Mock]] = []

    def track_projection(_hass, action, deadline):
        cancel = Mock()
        scheduled.append((action, deadline, cancel))
        return cancel

    utc_now = datetime(2026, 7, 20, 16, tzinfo=ZoneInfo("UTC"))

    def local_now(time_zone=None):
        return utc_now.astimezone(time_zone) if time_zone is not None else utc_now

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            new=fetch_mock,
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            side_effect=track_projection,
        ),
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
) -> None:
    await hass.config.async_set_time_zone("America/New_York")
    entry = _entry()
    entry.add_to_hass(hass)
    fetch_mock = AsyncMock(
        side_effect=lambda _branch, age_category, _coverage_end=None: empty_feed(
            age_category
        )
    )
    scheduled: list[tuple[object, datetime, Mock]] = []

    def track_projection(_hass, action, deadline):
        cancel = Mock()
        scheduled.append((action, deadline, cancel))
        return cancel

    monday = datetime(2026, 7, 20, 12, tzinfo=LOCAL_TIME_ZONE)
    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            new=fetch_mock,
        ),
        patch(
            "custom_components.free_library_events.sensor.async_track_point_in_time",
            side_effect=track_projection,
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
            await hass.services.async_call(
                "button",
                "press",
                {"entity_id": "button.free_library_events_refresh_events"},
                blocking=True,
            )
        assert failure.value.translation_domain == DOMAIN
        assert failure.value.translation_key == "manual_refresh_failed"
        assert failure.value.__cause__ is None
        assert coordinator.async_request_refresh_and_wait.await_count == 1
        failed_button = hass.states.get("button.free_library_events_refresh_events")
        assert failed_button is not None
        assert failed_button.state != STATE_UNAVAILABLE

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
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.free_library_events_refresh_events"},
            blocking=True,
        )
        assert coordinator.async_request_refresh_and_wait.await_count == 2
        recovered_button = hass.states.get("button.free_library_events_refresh_events")
        assert recovered_button is not None
        assert recovered_button.state != STATE_UNAVAILABLE
        coordinator.async_request_refresh_and_wait.side_effect = UpdateFailed(
            "synthetic private refresh detail",
            translation_domain=DOMAIN,
            translation_key="library_refresh_failed",
        )
        with pytest.raises(HomeAssistantError) as timeout_failure:
            await hass.services.async_call(
                "button",
                "press",
                {"entity_id": "button.free_library_events_refresh_events"},
                blocking=True,
            )
        assert timeout_failure.value.translation_domain == DOMAIN
        assert timeout_failure.value.translation_key == "manual_refresh_failed"
        assert timeout_failure.value.__cause__ is None
        assert timeout_failure.value.__suppress_context__ is True
        assert "synthetic private" not in repr(timeout_failure.value)
        assert coordinator.async_request_refresh_and_wait.await_count == 3
        timed_out_button = hass.states.get("button.free_library_events_refresh_events")
        assert timed_out_button is not None
        assert timed_out_button.state != STATE_UNAVAILABLE
        assert len(scheduled) == 3
        scheduled[1][2].assert_called_once_with()
        assert scheduled[2][1] == datetime(2026, 7, 27, tzinfo=LOCAL_TIME_ZONE)
        assert await hass.config_entries.async_unload(entry.entry_id)

    scheduled[2][2].assert_called_once_with()


async def test_status_publishes_each_consecutive_failure_attempt(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    fetch_mock = AsyncMock(
        side_effect=lambda _branch, age_category, _coverage_end=None: empty_feed(
            age_category
        )
    )

    with patch(
        "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
        new=fetch_mock,
    ):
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

        failed_button = hass.states.get("button.free_library_events_refresh_events")
        assert failed_button is not None
        assert failed_button.state != STATE_UNAVAILABLE
        with pytest.raises(HomeAssistantError) as failure:
            await hass.services.async_call(
                "button",
                "press",
                {"entity_id": "button.free_library_events_refresh_events"},
                blocking=True,
            )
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

        fetch_mock.side_effect = lambda _branch, age_category, _coverage_end=None: (
            empty_feed(age_category)
        )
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
    ("stage", "rollback_error"),
    (
        ("first_refresh", None),
        ("platforms", None),
        ("platforms", RuntimeError("rollback failed")),
        ("platforms", asyncio.CancelledError("rollback cancelled")),
    ),
)
async def test_cancelled_setup_releases_runtime_and_platforms_before_retry(
    hass: HomeAssistant, stage: str, rollback_error: BaseException | None
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    setup_started = asyncio.Event()
    release_setup = asyncio.Event()
    forward_platforms = hass.config_entries.async_forward_entry_setups
    unload_platforms = hass.config_entries.async_unload_platforms
    forwarding_errors: list[asyncio.CancelledError] = []
    setup_errors: list[BaseException] = []

    async def fetch_feed(_branch, age_category):
        if stage == "first_refresh":
            setup_started.set()
            await release_setup.wait()
        return empty_feed(age_category)

    async def forward_then_wait(config_entry, platforms):
        await forward_platforms(config_entry, platforms)
        if stage == "platforms":
            # Shared Core components have finished loading. Cancel this entry's
            # acquired platforms, not Core's cached global component setup.
            setup_started.set()
            try:
                await release_setup.wait()
            except asyncio.CancelledError as err:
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
                side_effect=forward_then_wait,
            ),
            patch.object(
                hass.config_entries, "async_unload_platforms", unload_then_fail
            ),
            patch(
                "custom_components.free_library_events.async_setup_entry",
                record_setup_failure,
            ),
        ):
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
                if not setup_task.done():
                    setup_task.cancel()
                await asyncio.gather(setup_task, return_exceptions=True)

        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert len(setup_errors) == 1
        assert setup_errors[0] is not rollback_error
        if stage == "platforms":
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


@pytest.mark.parametrize(
    "rollback_error",
    (
        None,
        RuntimeError("rollback failed"),
        asyncio.CancelledError("rollback cancelled"),
    ),
)
async def test_failed_platform_forwarding_releases_entities_before_retry(
    hass: HomeAssistant,
    rollback_error: BaseException | None,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
    forward_platforms = hass.config_entries.async_forward_entry_setups
    unload_platforms = hass.config_entries.async_unload_platforms
    forwarding_error = RuntimeError("platform forwarding failed")
    setup_errors: list[BaseException] = []

    async def forward_then_fail(config_entry, platforms):
        await forward_platforms(config_entry, platforms)
        raise forwarding_error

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
        side_effect=lambda _branch, age_category: empty_feed(age_category),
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
            assert not await hass.config_entries.async_setup(entry.entry_id)
        coordinator = entry.runtime_data
        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert len(setup_errors) == 1
        assert setup_errors[0] is forwarding_error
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
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    async def fetch_filtered(branch, age_category, _coverage_end=None):
        event = Event(
            title="Baby Storytime",
            event_date=date(2026, 7, 22),
            start_time=time(10, 30),
            description="Stories and songs for babies with caregivers.",
            link=f"https://example.test/events/{branch.code.lower()}-1001",
            image_url="https://libwww.freelibrary.org/images/storytime.png",
            branch=branch,
            age_categories=(age_category,) if age_category else (),
            end_at=datetime(2026, 7, 22, 12, 0, tzinfo=LOCAL_TIME_ZONE),
            description_links=(
                DescriptionLink("Early literacy", "https://example.test/literacy"),
            ),
            room="Storyhour Room",
        )
        return BranchFeed(
            events=(event,),
            age_category=age_category,
            source_count=1,
            parsed_count=1,
            last_event_date=event.event_date,
            ordered=True,
        )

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
    assert "matched_events" not in status_state.attributes
    assert "source_counts" not in status_state.attributes
    assert "coverage_complete" not in status_state.attributes
    assert hass.services.has_service(DOMAIN, SERVICE_RENDER_DIGEST)

    with patch(
        "custom_components.free_library_events.dt_util.now",
        return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
    ):
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: False},
            blocking=True,
            return_response=True,
        )
    assert response["metadata"]["included_count"] == 4
    assert response["metadata"]["expanded_capped_sources"] == {}
    assert response["metadata"]["fetched_at"] == status_state.attributes["last_refresh"]
    assert "Avery" in response["subject"]
    json.dumps(response)

    image_url = "https://libwww.freelibrary.org/images/storytime.png"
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
        requested_count=2,
        failure_count=0,
        failure_examples=(),
    )
    stored_bundle = StoredImageBundle(
        {
            image_url: "cid:event-01.png",
            unused_image_url: "cid:event-02.png",
        },
        (str(image_path), str(unused_image_path)),
        image_path.parent,
        {image_url: "hero", unused_image_url: "side"},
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
            patch("custom_components.free_library_events.purge_stale_image_runs"),
            patch("custom_components.free_library_events.async_call_later"),
            patch(
                "custom_components.free_library_events.dt_util.now",
                return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
            ),
        ):
            stable_snapshot = await hass.services.async_call(
                DOMAIN,
                SERVICE_RENDER_DIGEST,
                {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True},
                blocking=True,
                return_response=True,
            )
    finally:
        entry.runtime_data.async_set_updated_data(original_data)
    assert stable_snapshot["metadata"]["included_count"] == 4
    assert stable_snapshot["metadata"]["fetched_at"] == (
        original_data.fetched_at.isoformat()
    )
    json.dumps(stable_snapshot)
    with (
        patch(
            "custom_components.free_library_events.async_download_event_images",
            new_callable=AsyncMock,
            return_value=download_batch,
        ),
        patch(
            "custom_components.free_library_events.store_downloaded_images",
            return_value=stored_bundle,
        ),
        patch("custom_components.free_library_events.purge_stale_image_runs"),
        patch("custom_components.free_library_events.async_call_later") as schedule,
        patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        embedded = await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True},
            blocking=True,
            return_response=True,
        )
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
    assert embedded["metadata"]["image_download_count"] == 2
    assert embedded["metadata"]["image_download_failure_count"] == 0
    assert 'src="cid:event-01.png"' in embedded["html"]
    assert "cid:event-02.png" not in embedded["html"]
    json.dumps(embedded)
    assert 'class="event-hero-image-cell"' in embedded["html"]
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
        patch("custom_components.free_library_events.purge_stale_image_runs"),
        patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        remote_fallback = await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: False, ATTR_EMBED_IMAGES: True},
            blocking=True,
            return_response=True,
        )
    assert remote_fallback["images"] == []
    assert remote_fallback["attachments"] == []
    assert remote_fallback["metadata"]["smtp_attachment_count"] == 0
    assert remote_fallback["metadata"]["image_download_failure_count"] == 2
    assert remote_fallback["metadata"]["image_download_failure_examples"] == [
        "Home Assistant could not store digest images"
    ]
    assert "storage unavailable" not in repr(remote_fallback)
    assert f'src="{image_url}"' in remote_fallback["html"]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert "Avery" not in repr(diagnostics)
    assert "2025-01-15" not in repr(diagnostics)
    assert list(diagnostics["sources"]) == [
        f"{branch.name} — {category}"
        for branch in BRANCHES.values()
        for category in ("Baby", "Toddler", "Preschool", "School Age", "Young Adult")
    ]
    assert diagnostics["last_attempt"]["requested_source_count"] == 20
    assert diagnostics["last_attempt"]["successful_source_count"] == 20
    assert diagnostics["last_attempt"]["failed_source_count"] == 0
    assert diagnostics["last_attempt"]["sources"] == {
        f"{branch.name} — {category}": {
            "available": True,
            "error_category": None,
        }
        for branch in BRANCHES.values()
        for category in ("Baby", "Toddler", "Preschool", "School Age", "Young Adult")
    }


async def test_cancelled_image_storage_retains_its_expiry_cleanup(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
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
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=lambda _branch, age_category: empty_feed(age_category),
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
    entry = _entry()
    entry.add_to_hass(hass)

    async def fetch_empty(_branch, age_category):
        return empty_feed(age_category)

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_empty,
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
        await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: True},
            blocking=True,
            return_response=True,
        )

    assert failure.value.translation_domain == DOMAIN
    assert failure.value.translation_key == "settings_changed_during_render"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_digest_and_button_wait_for_an_inflight_refresh(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)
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
                Event(
                    title="Newly refreshed storytime",
                    event_date=date(2026, 7, 22),
                    start_time=time(10, 30),
                    description="Stories and songs for babies with caregivers.",
                    link=f"https://example.test/events/{branch.code}-refreshed",
                    image_url="",
                    branch=branch,
                    age_categories=(age_category,),
                ),
            )
        return BranchFeed(
            events=events,
            age_category=age_category,
            source_count=len(events),
            parsed_count=len(events),
            last_event_date=events[0].event_date if events else None,
            ordered=True,
        )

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
            return_value=datetime(2026, 7, 17, 12, tzinfo=LOCAL_TIME_ZONE),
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
                    hass.services.async_call(
                        DOMAIN,
                        SERVICE_RENDER_DIGEST,
                        {ATTR_FORCE_REFRESH: True},
                        blocking=True,
                        return_response=True,
                    )
                )
                button_task = asyncio.create_task(
                    hass.services.async_call(
                        "button",
                        "press",
                        {"entity_id": "button.free_library_events_refresh_events"},
                        blocking=True,
                    )
                )
                pending_tasks.extend((digest_task, button_task))
                await callers_started.wait()
                assert not digest_task.done()
                assert not button_task.done()
                release_source.set()
                await asyncio.gather(*pending_tasks)
            response = digest_task.result()
            assert response is not None
            assert response["metadata"]["included_count"] == 4
            assert "Newly refreshed storytime" in response["html"]
            assert coordinator.data is not prior_data
            freezer.tick(AFTER_REFRESH_COOLDOWN)
            async_fire_time_changed(hass)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert coordinator.last_attempt is not None
            assert fetch.await_count == coordinator.last_attempt.requested_source_count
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
    entry = _entry(
        data={
            **USER_INPUT,
            CONF_BIRTH_DATE: "1980-01-15",
            CONF_BRANCHES: [branch.code, other_branch.code],
        },
        options={CONF_PUBLISH_WEBCAL: True, CONF_WEBCAL_TOKEN: token},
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

    async def press_refresh() -> None:
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.free_library_events_refresh_events"},
            blocking=True,
        )

    async def digest(*, force_refresh: bool = False) -> ServiceResponse:
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: force_refresh},
            blocking=True,
            return_response=True,
        )
        assert response is not None
        return response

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
        await press_refresh()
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
            await press_refresh()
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
        assert (await digest())["metadata"]["included_count"] == 1
        assert fetch.await_count == calls_before_read
        payloads[other_url] = b""
        freezer.tick(AFTER_REFRESH_COOLDOWN)
        async_fire_time_changed(hass)
        with pytest.raises(HomeAssistantError) as failure:
            await digest(force_refresh=True)
        assert failure.value.translation_key == "library_refresh_failed"
        failed_again = hass.states.get(status_id)
        assert (
            failed_again.attributes["last_attempt"] > failed.attributes["last_attempt"]
        )
        assert failed_again.attributes["last_attempt_error_categories"] == {
            SOURCE_ERROR_INVALID_FEED: 1,
            SOURCE_ERROR_PARSE_FAILED: 1,
        }

        # A genuinely empty source is complete. Repeated rows collapse, while
        # the next Monday remains outside this Monday's digest and status week.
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
            await press_refresh()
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
        response = await digest()
        assert response["metadata"]["included_count"] == 1
        assert "Recovered Sunday event" in response["html"]
        assert "Next Monday event" not in response["html"]
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
def selection_calendar() -> LibraryCalendar:
    """Three real source events, including one with a fallback duration."""

    events = tuple(
        Event(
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
    calendar = LibraryCalendar.__new__(LibraryCalendar)
    calendar._entry = types.SimpleNamespace(
        data=USER_INPUT | {CONF_BIRTH_DATE: "2025-11-15"}, options={}
    )
    calendar.coordinator = types.SimpleNamespace(
        data=types.SimpleNamespace(events=events)
    )
    return calendar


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
    selection_calendar.coordinator.data.events = (event,)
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
        build_calendar_items((event,), selection_calendar._entry.data),
        fetched_at=datetime(2026, 11, 1, tzinfo=UTC),
        refresh_seconds=3600,
    )
    assert "DTSTART:20261101T053000Z\r\nDTEND:20261101T063000Z\r\n" in webcal


def test_calendar_classifies_each_snapshot_once(
    selection_calendar: LibraryCalendar,
) -> None:
    events = selection_calendar.coordinator.data.events
    with patch(
        "custom_components.free_library_events.calendar_data.classify_event",
        wraps=classify_event,
    ) as classify:
        first = selection_calendar._calendar_items()
        assert selection_calendar._calendar_items() is first
        assert classify.call_count == len(events)

        selection_calendar._entry.data = selection_calendar._entry.data | {
            CONF_CALENDAR_DURATION: 45
        }
        assert selection_calendar._calendar_items() is not first
        assert classify.call_count == 2 * len(events)

        selection_calendar.coordinator.data = types.SimpleNamespace(events=events[:2])
        assert len(selection_calendar._calendar_items()) == 2


async def test_calendar_handles_missing_snapshot(
    hass: HomeAssistant, selection_calendar: LibraryCalendar
) -> None:
    selection_calendar.coordinator.data = None
    with patch(
        "custom_components.free_library_events.calendar.CalendarEvent",
        wraps=CalendarEvent,
    ) as construct:
        assert selection_calendar.event is None
        assert (
            await selection_calendar.async_get_events(
                hass, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
            )
            == []
        )
    construct.assert_not_called()


async def test_calendar_keeps_recurring_series_occurrences_distinct(
    hass: HomeAssistant,
) -> None:
    first = Event(
        title="Weekly Storytime",
        event_date=date(2026, 7, 20),
        start_time=time(10, 30),
        description="Stories and songs.",
        link="https://example.test/events/weekly-series",
        image_url="",
        branch=BRANCHES["IND"],
        age_categories=("Baby",),
    )
    second = Event(
        title=first.title,
        event_date=date(2026, 7, 27),
        start_time=first.start_time,
        description=first.description,
        link=first.link,
        image_url="",
        branch=first.branch,
        age_categories=first.age_categories,
    )
    entry = types.SimpleNamespace(
        data=USER_INPUT | {CONF_BIRTH_DATE: "2025-11-15"}, options={}
    )
    coordinator = types.SimpleNamespace(
        data=types.SimpleNamespace(events=(first, second))
    )
    calendar = LibraryCalendar.__new__(LibraryCalendar)
    calendar._entry = entry
    calendar.coordinator = coordinator

    rendered = await calendar.async_get_events(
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
    event = Event(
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
    profile = USER_INPUT | {CONF_BIRTH_DATE: "2025-11-15"}
    items = build_calendar_items((event,), profile)
    calendar = LibraryCalendar.__new__(LibraryCalendar)
    calendar._entry = types.SimpleNamespace(data=profile, options={})
    calendar.coordinator = types.SimpleNamespace(
        data=types.SimpleNamespace(events=(event,))
    )
    ha_items = await calendar.async_get_events(
        hass, datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 8, 1, tzinfo=UTC)
    )
    rendered = render_icalendar(
        items,
        fetched_at=datetime(2026, 7, 19, 16, 15, tzinfo=UTC),
        refresh_seconds=21600,
    )
    unfolded = rendered.replace("\r\n ", "")

    expected_description = "\n\n".join(
        part
        for part in (
            event.description,
            expected_context,
            "Official details: https://example.test/events/family-storytime",
        )
        if part
    )
    assert len(items) == len(ha_items) == 1
    assert ha_items[0].description == expected_description
    assert items[0].description == expected_description
    assert ha_items[0].location == items[0].location == expected_location
    assert (
        ha_items[0].uid
        == items[0].uid
        == ("https://example.test/events/family-storytime:IND:2026-07-22:10:30:00")
    )
    assert (
        "DESCRIPTION:" + expected_description.replace("\n", "\\n") + "\r\n"
    ) in unfolded
    assert ("LOCATION:" + expected_location.replace(",", "\\,") + "\r\n") in unfolded
    assert (
        "UID:https://example.test/events/family-storytime:IND:2026-07-22:10:30:00"
        "@free-library-events.home-assistant\r\n"
    ) in unfolded
    assert profile[CONF_CHILD_NAME] not in unfolded
    assert profile[CONF_BIRTH_DATE] not in unfolded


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
    # Published event 174699: both alternatives must survive calendar projection.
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
    event = Event(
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
    profile = USER_INPUT | {CONF_BIRTH_DATE: "2025-11-15", CONF_BRANCHES: ["CEN"]}
    token = "synthetic-conditional-location-token"
    entry = _entry(
        title="Free Library Events",
        data=profile,
        options={CONF_PUBLISH_WEBCAL: True, CONF_WEBCAL_TOKEN: token},
    )
    entry.add_to_hass(hass)

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        if age_category not in {"Baby", "Toddler"}:
            return empty_feed(age_category)
        return BranchFeed(
            events=(replace(event, age_categories=(age_category,)),),
            age_category=age_category,
            source_count=1,
            parsed_count=1,
            last_event_date=event.event_date,
            ordered=True,
        )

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
    item = build_calendar_items((event,), profile)[0]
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


@pytest.mark.parametrize("mode", ("Strict", "Recommended", "Broad"))
@pytest.mark.parametrize(
    "prefix",
    (
        "Snacks valued at $20 and under.",
        "Limited to 10 and under tables.",
        "Bring 5 and under items to swap.",
    ),
)
@pytest.mark.parametrize(
    ("age", "category", "included"),
    ((2, "Preschool", False), (5, "School Age", True)),
)
def test_calendar_age_limits_survive_preceding_quantities(
    mode: str, prefix: str, age: int, category: str, included: bool
) -> None:
    event = Event(
        title="Library program",
        event_date=date(2026, 7, 20),
        start_time=time(10),
        description=f"{prefix} For ages {age} and under.",
        link="https://example.test/age-evidence",
        image_url="",
        branch=BRANCHES["CEN"],
        age_categories=(category,),
    )
    items = build_calendar_items(
        (event,),
        USER_INPUT | {CONF_BIRTH_DATE: "2022-09-15", CONF_FILTER_MODE: mode},
    )

    assert [item.uid for item in items] == ([event_identity(event)] if included else [])


def test_webcal_serializes_current_filtered_events_as_rfc5545() -> None:
    event = Event(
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
        USER_INPUT | {CONF_BIRTH_DATE: "2025-11-15"},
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
    entry = _entry(
        title="Free Library Events",
        data=USER_INPUT,
        options={
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
            CONF_WEBCAL_NAME: "Neighborhood Library Events",
        },
    )
    entry.add_to_hass(hass)

    async def fetch_filtered(branch, age_category, _coverage_end=None):
        event = Event(
            title=f"{branch.name} Storytime",
            event_date=date(2026, 7, 22),
            start_time=time(10, 30),
            description="Stories and songs for babies with caregivers.",
            link=f"https://example.test/events/{branch.code.lower()}-1001",
            image_url="",
            branch=branch,
            age_categories=(age_category,) if age_category else (),
        )
        return BranchFeed(
            events=(event,),
            age_category=age_category,
            source_count=1,
            parsed_count=1,
            last_event_date=event.event_date,
            ordered=True,
        )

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

    response = await client.head(
        WEBCAL_PATH.format(token=token), headers={"If-None-Match": first_etag}
    )
    assert response.status == 304
    assert response.headers["ETag"] == first_etag
    assert await response.read() == b""

    response = await client.get(
        WEBCAL_PATH.format(token=token), headers={"If-None-Match": first_etag}
    )
    assert response.status == 304
    assert response.headers["ETag"] == first_etag
    assert await response.read() == b""

    response = await client.get(
        WEBCAL_PATH.format(token=token), headers={"If-None-Match": "*"}
    )
    assert response.status == 304
    assert await response.read() == b""

    response = await client.get(
        WEBCAL_PATH.format(token=token),
        headers={"If-Modified-Since": first_last_modified},
    )
    assert response.status == 304
    assert response.headers["Last-Modified"] == first_last_modified
    assert await response.read() == b""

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

    added_event = Event(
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
            CONF_PUBLISH_WEBCAL: False,
            CONF_WEBCAL_TOKEN: token,
        },
    )
    response = await client.get(WEBCAL_PATH.format(token=token))
    assert response.status == 404
    hass.config_entries.async_update_entry(
        entry,
        options={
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
    entry = _entry(
        title="Free Library Events",
        data=USER_INPUT,
        options={
            **BEHAVIOR_INPUT,
            CONF_PUBLISH_WEBCAL: True,
            CONF_WEBCAL_TOKEN: token,
            CONF_WEBCAL_NAME: "Original Library Events",
        },
    )
    entry.add_to_hass(hass)

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        return empty_feed(age_category)

    with patch(
        "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
        side_effect=fetch_feed,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data
    client = await hass_client_no_auth()
    hass.config.external_url = "https://ha.example.test"

    async def edit_webcal(user_input: dict[str, Any]) -> None:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "webcal"}
        )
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
    # Sparse entries stored only the webcal keys; setup applied the defaults.
    options = webcal_options if sparse else {**BEHAVIOR_INPUT, **webcal_options}
    entry = _entry(title="Free Library Events", data=PROFILE_INPUT, options=options)
    entry.add_to_hass(hass)
    flow = FreeLibraryEventsOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id

    flow._save_options(
        {**entry_options(entry.data, entry.options), **webcal_options, **changes}
    )

    assert flow.automatic_reload is reloads


async def test_coordinator_recomputes_age_feeds_as_time_advances(
    hass: HomeAssistant,
) -> None:
    """The same config entry advances to new official feeds without hard-coding."""

    entry = _entry()

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        return empty_feed(age_category)

    client = types.SimpleNamespace(async_fetch_feed=AsyncMock(side_effect=fetch_feed))
    coordinator = LibraryDataCoordinator(
        hass,
        entry,
        client,
        (BRANCHES["CEN"],),
        date(2008, 8, 15),
        timedelta(hours=6),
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


async def test_status_separates_a_healthy_supplemental_limit_from_partial_failure(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        is_limited = age_category == "Young Adult"
        return BranchFeed(
            events=(),
            age_category=age_category,
            source_count=10 if is_limited else 1,
            parsed_count=10 if is_limited else 1,
            last_event_date=date(2026, 7, 25 if is_limited else 27),
            ordered=True,
            type_shards_queried=len(OFFICIAL_EVENT_TYPES) if is_limited else 0,
        )

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_feed,
        ),
        patch(
            "custom_components.free_library_events.sensor.dt_util.now",
            return_value=datetime(2026, 7, 18, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    status = hass.states.get("sensor.free_library_events_status")
    assert status is not None
    assert status.state == "limited"
    assert status.attributes["current_age_coverage_complete"] is True
    assert status.attributes["supplemental_age_coverage_complete"] is False
    assert status.attributes["supplemental_age_failures"] == []
    assert len(status.attributes["supplemental_age_limitations"]) == 4
    assert len(status.attributes["expanded_capped_sources"]) == 4

    with patch(
        "custom_components.free_library_events.dt_util.now",
        return_value=datetime(2026, 7, 18, tzinfo=LOCAL_TIME_ZONE),
    ):
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: False},
            blocking=True,
            return_response=True,
        )
    assert response["metadata"]["supplemental_age_failures"] == []
    assert len(response["metadata"]["supplemental_age_limitations"]) == 4
    assert len(response["metadata"]["expanded_capped_sources"]) == 4
    assert (
        response["metadata"]["expanded_capped_sources"]
        == status.attributes["expanded_capped_sources"]
    )
    # The message carries only the shared source note, never warning text, so a
    # healthy limit counted as a failure would surface as this note.
    assert "Some feed requests failed" not in response["message"]


async def test_digest_discloses_an_operational_supplemental_failure(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
    entry.add_to_hass(hass)

    async def fetch_feed(branch, age_category, _coverage_end=None):
        if branch.code == "SWK" and age_category == "Young Adult":
            raise LibraryApiError(SOURCE_ERROR_REQUEST_FAILED)
        event = Event(
            title="Baby Storytime",
            event_date=date(2026, 7, 22),
            start_time=time(10, 30),
            description="Stories and songs for babies with caregivers.",
            link=f"https://example.test/events/{branch.code.lower()}-1001",
            image_url="",
            branch=branch,
            age_categories=(age_category,),
        )
        return BranchFeed(
            events=(event,),
            age_category=age_category,
            source_count=1,
            parsed_count=1,
            last_event_date=event.event_date,
            ordered=True,
        )

    with (
        patch(
            "custom_components.free_library_events.api.LibraryClient.async_fetch_feed",
            side_effect=fetch_feed,
        ),
        patch(
            "custom_components.free_library_events.dt_util.now",
            return_value=datetime(2026, 7, 17, tzinfo=LOCAL_TIME_ZONE),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_RENDER_DIGEST,
            {ATTR_FORCE_REFRESH: False},
            blocking=True,
            return_response=True,
        )

    assert (
        "Some feed requests failed or have unresolved coverage limits"
        in response["message"]
    )
    assert "Charles Santore Library — Young Adult" not in response["message"]
    assert "offline" not in response["message"]
    assert response["metadata"]["supplemental_age_failures"] == [
        (
            "Charles Santore Library — Young Adult could not be loaded: "
            "library source request failed"
        )
    ]


async def test_coordinator_retains_partial_source_success(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
    success = BranchFeed(
        events=(),
        age_category="Baby",
        source_count=3,
        parsed_count=0,
        last_event_date=None,
        ordered=True,
    )

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        if age_category == "Baby":
            return success
        raise LibraryApiError(SOURCE_ERROR_REQUEST_FAILED)

    client = types.SimpleNamespace(async_fetch_feed=AsyncMock(side_effect=fetch_feed))
    coordinator = LibraryDataCoordinator(
        hass,
        entry,
        client,
        (BRANCHES["SWK"],),
        date(2025, 1, 15),
        timedelta(hours=6),
    )
    data = await coordinator._async_update_data()
    assert data.source_counts == {"SWK": 0}
    assert data.source_errors == {
        "SWK:Toddler": SOURCE_ERROR_REQUEST_FAILED,
        "SWK:Preschool": SOURCE_ERROR_REQUEST_FAILED,
        "SWK:School Age": SOURCE_ERROR_REQUEST_FAILED,
        "SWK:Young Adult": SOURCE_ERROR_REQUEST_FAILED,
    }
    assert list(data.source_statuses) == ["SWK:Baby"]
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


async def test_coordinator_does_not_retain_unexpected_exception_text(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
    private_detail = "synthetic private source detail"
    success = BranchFeed(
        events=(),
        age_category="Baby",
        source_count=0,
        parsed_count=0,
        last_event_date=None,
        ordered=True,
    )

    async def fetch_feed(_branch, age_category, _coverage_end=None):
        if age_category == "Baby":
            return success
        if age_category == "Toddler":
            return object()
        raise RuntimeError(private_detail)

    coordinator = LibraryDataCoordinator(
        hass,
        entry,
        types.SimpleNamespace(async_fetch_feed=AsyncMock(side_effect=fetch_feed)),
        (BRANCHES["SWK"],),
        date(2025, 1, 15),
        timedelta(hours=6),
    )

    data = await coordinator._async_update_data()

    assert set(data.source_errors.values()) == {SOURCE_ERROR_UNEXPECTED}
    assert private_detail not in repr(data)


async def test_diagnostics_categorize_unexpected_coordinator_exception(
    hass: HomeAssistant,
) -> None:
    entry = _entry()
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
    entry = _entry()
    client = types.SimpleNamespace(
        async_fetch_feed=AsyncMock(
            side_effect=LibraryApiError(SOURCE_ERROR_REQUEST_FAILED)
        )
    )
    coordinator = LibraryDataCoordinator(
        hass,
        entry,
        client,
        (BRANCHES["SWK"],),
        date(2025, 1, 15),
        timedelta(hours=6),
    )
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
    entry = _entry()
    client = types.SimpleNamespace(
        async_fetch_feed=AsyncMock(
            side_effect=LibraryApiError(
                SOURCE_ERROR_REQUEST_FAILED,
                retryable=True,
            )
        )
    )
    coordinator = LibraryDataCoordinator(
        hass,
        entry,
        client,
        (BRANCHES["SWK"],),
        date(2025, 1, 15),
        timedelta(hours=6),
    )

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

    success = BranchFeed(
        events=(),
        age_category="Baby",
        source_count=0,
        parsed_count=0,
        last_event_date=None,
        ordered=True,
    )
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


def _entry(
    *,
    title: str = "Free Library Events",
    data: dict[str, Any] = USER_INPUT,
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=title,
        unique_id=DOMAIN,
        data=data,
        options=options,
        version=1,
        minor_version=CONFIG_ENTRY_MINOR_VERSION,
    )
