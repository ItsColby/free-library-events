"""UI configuration for Free Library Events."""

from __future__ import annotations

from math import inf, isfinite
from secrets import token_urlsafe
from typing import Any

import probatio
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    UnitOfLength,
)
from homeassistant.core import callback
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.selector import (
    BooleanSelector,
    DateSelector,
    LocationSelector,
    LocationSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.util.unit_system import UnitSystem

from .config import (
    branch_distances,
    normalize_branches,
    normalize_options,
    normalize_profile,
    updated_entry_options,
)
from .const import (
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
    MAX_CALENDAR_DURATION,
    MAX_SCAN_INTERVAL,
    MAX_WEBCAL_NAME_LENGTH,
    MIN_CALENDAR_DURATION,
    MIN_SCAN_INTERVAL,
    NAME,
)
from .model import BRANCHES, FILTER_MODE_FITS
from .webcal import webcal_subscription_urls

_OTHER_BRANCHES = "other_branches"
_DEFAULT_RADIUS_METERS = 5000


def _profile_fields(defaults: dict[str, Any]) -> dict[Any, Any]:
    """Share the person fields between setup and reconfiguration."""

    return {
        probatio.Required(
            CONF_CHILD_NAME,
            default=defaults.get(CONF_CHILD_NAME, probatio.UNDEFINED),
        ): TextSelector(),
        probatio.Required(
            CONF_BIRTH_DATE,
            default=defaults.get(CONF_BIRTH_DATE, probatio.UNDEFINED),
        ): DateSelector(),
    }


def _branch_picker(
    choices: list[SelectOptionDict],
    mode: SelectSelectorMode = SelectSelectorMode.DROPDOWN,
) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(options=choices, multiple=True, mode=mode)
    )


def _branch_choices(
    location: dict[str, float], units: UnitSystem
) -> dict[str, list[SelectOptionDict]]:
    """Group by the unrounded radius and keep every branch selectable."""

    distances = branch_distances(
        BRANCHES.values(), location[CONF_LATITUDE], location[CONF_LONGITUDE]
    )
    groups: dict[str, list[SelectOptionDict]] = {CONF_BRANCHES: [], _OTHER_BRANCHES: []}
    for code in sorted(BRANCHES, key=lambda code: distances.get(code, inf)):
        label = BRANCHES[code].name
        meters = distances.get(code)
        group = _OTHER_BRANCHES
        if meters is not None:
            length = units.length(meters, UnitOfLength.METERS)
            label = f"{label} · {length:.1f} {units.length_unit}"
            if meters <= location[CONF_RADIUS]:
                group = CONF_BRANCHES
        groups[group].append(SelectOptionDict(value=code, label=label))
    return groups


def _behavior_schema(defaults: dict[str, Any]) -> probatio.Schema:
    """Return matching and timing behavior fields."""

    return probatio.Schema(
        {
            probatio.Required(
                CONF_FILTER_MODE, default=defaults[CONF_FILTER_MODE]
            ): SelectSelector(SelectSelectorConfig(options=list(FILTER_MODE_FITS))),
            probatio.Required(
                CONF_CALENDAR_DURATION,
                default=defaults[CONF_CALENDAR_DURATION],
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_CALENDAR_DURATION,
                    max=MAX_CALENDAR_DURATION,
                    step=15,
                    mode=NumberSelectorMode.BOX,
                )
            ),
            probatio.Required(
                CONF_SCAN_INTERVAL,
                default=defaults[CONF_SCAN_INTERVAL],
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_SCAN_INTERVAL,
                    max=MAX_SCAN_INTERVAL,
                    step=900,
                    mode=NumberSelectorMode.BOX,
                )
            ),
        }
    )


def _webcal_schema(defaults: dict[str, Any]) -> probatio.Schema:
    """Return WebCal publication fields without exposing the token."""

    return probatio.Schema(
        {
            probatio.Required(
                CONF_PUBLISH_WEBCAL,
                default=bool(defaults[CONF_PUBLISH_WEBCAL]),
            ): BooleanSelector(),
            probatio.Required(
                CONF_WEBCAL_NAME,
                default=defaults[CONF_WEBCAL_NAME],
            ): TextSelector(),
        }
    )


class FreeLibraryEventsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle setup from Home Assistant's integration UI."""

    VERSION = 1
    MINOR_VERSION = CONFIG_ENTRY_MINOR_VERSION

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return FreeLibraryEventsOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the single integration entry."""

        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                data = normalize_profile(user_input)
                branches = normalize_branches(user_input)
            except (TypeError, ValueError) as err:
                errors["base"] = str(err) or "invalid_config"
            else:
                await self.async_set_unique_id(DOMAIN)
                return self.async_create_entry(
                    title=NAME,
                    data=data,
                    options={CONF_BRANCHES: branches},
                )

        defaults = user_input or {}
        fields = _profile_fields(defaults)
        fields[
            probatio.Required(CONF_BRANCHES, default=defaults.get(CONF_BRANCHES, []))
        ] = _branch_picker(
            [
                SelectOptionDict(value=code, label=branch.name)
                for code, branch in BRANCHES.items()
            ]
        )
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(fields),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update the person without changing the selected branches."""

        entry = self._get_reconfigure_entry()
        current = normalize_profile(entry.data)
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                profile = normalize_profile(user_input)
            except (TypeError, ValueError) as err:
                errors["base"] = str(err) or "invalid_config"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, **profile},
                    reason="reconfigure_successful",
                    reload_even_if_entry_is_unchanged=False,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=probatio.Schema(
                _profile_fields({**current, **(user_input or {})})
            ),
            errors=errors,
        )


# The calendar view reads these from the entry on every request, so changing only
# them needs no reload.
WEBCAL_ONLY_OPTIONS = frozenset(
    {CONF_PUBLISH_WEBCAL, CONF_WEBCAL_NAME, CONF_WEBCAL_TOKEN}
)
_WEBCAL_URL_UNAVAILABLE = (
    "On, but no Home Assistant address is available to build the subscription URL."
)
_MISSING = object()

type _EntryOwner = tuple[dict[str, Any], dict[str, Any]]


# The option error texts in translations/en.json name these limits.
_LIMIT_PLACEHOLDERS = {
    "min_calendar_duration": str(MIN_CALENDAR_DURATION),
    "max_calendar_duration": str(MAX_CALENDAR_DURATION),
    "min_scan_interval": str(MIN_SCAN_INTERVAL),
    "max_scan_interval": str(MAX_SCAN_INTERVAL),
    "max_webcal_name": str(MAX_WEBCAL_NAME_LENGTH),
}


class FreeLibraryEventsOptionsFlow(config_entries.OptionsFlowWithReload):
    """Manage optional behavior and calendar publication."""

    _pending: tuple[_EntryOwner, dict[str, Any]] | None = None
    _choices: dict[str, list[SelectOptionDict]]

    def _save_options(self, normalized_options: dict[str, Any]) -> ConfigFlowResult:
        """Save options, reloading unless only live-read webcal keys changed."""

        entry = self.config_entry
        options = updated_entry_options(entry.options, normalized_options)
        # Stored options may omit defaults that setup already applied.
        current = {
            **entry.options,
            **normalize_options(entry.options),
        }
        changed = {
            key
            for key in current.keys() | options.keys()
            if current.get(key, _MISSING) != options.get(key, _MISSING)
        }
        self.automatic_reload = not changed <= WEBCAL_ONLY_OPTIONS
        return self.async_create_entry(data=options)

    def _entry_owner(self) -> _EntryOwner:
        """Return the complete mutable config-entry owner."""

        return dict(self.config_entry.data), dict(self.config_entry.options)

    def _stage_options(self, normalized_options: dict[str, Any]) -> None:
        """Retain the entry snapshot and proposed normalized values until confirmation."""

        self._pending = (self._entry_owner(), normalized_options)

    def _webcal_placeholders(self, options: dict[str, Any]) -> dict[str, str]:
        """Describe the subscription state from normalized options."""

        if (token := options.get(CONF_WEBCAL_TOKEN)) is None:
            return {"webcal_status": "Off"}
        try:
            urls = webcal_subscription_urls(self.hass, token)
        except NoURLAvailableError:
            return {"webcal_status": _WEBCAL_URL_UNAVAILABLE}
        scope = (
            "external or cloud Home Assistant address"
            if urls.external_url_configured
            else "internal Home Assistant address"
        )
        return {"webcal_status": f"On — using an {scope}: {urls.webcal_url}"}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        del user_input
        current = normalize_options(self.config_entry.options)
        menu_options = ["branches", "behavior", "webcal"]
        if CONF_WEBCAL_TOKEN in current:
            menu_options.append("regenerate_webcal")
        return self.async_show_menu(
            step_id="init",
            menu_options=menu_options,
            description_placeholders=self._webcal_placeholders(current),
        )

    async def async_step_branches(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use the map only to prepare the branch list for review."""

        location = {
            CONF_LATITUDE: self.hass.config.latitude,
            CONF_LONGITUDE: self.hass.config.longitude,
            CONF_RADIUS: _DEFAULT_RADIUS_METERS,
        }
        errors: dict[str, str] = {}
        if user_input is not None:
            location = user_input[CONF_LOCATION]
            radius = location.get(CONF_RADIUS, 0)
            if isfinite(radius) and radius > 0:
                self._choices = _branch_choices(location, self.hass.config.units)
                self._stage_options(normalize_options(self.config_entry.options))
                return await self.async_step_review_branches()
            errors["base"] = "invalid_radius"
            location = {**location, CONF_RADIUS: _DEFAULT_RADIUS_METERS}

        return self.async_show_form(
            step_id="branches",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LOCATION, default=location
                    ): LocationSelector(LocationSelectorConfig(radius=True))
                }
            ),
            errors=errors,
            last_step=False,
        )

    async def async_step_review_branches(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save only the explicit selections, including those outside the circle."""

        assert self._pending is not None
        owner, current = self._pending
        if owner != self._entry_owner():
            return self.async_abort(reason="options_changed")
        selected = current[CONF_BRANCHES]
        errors: dict[str, str] = {}
        if user_input is not None:
            selected = user_input.get(CONF_BRANCHES, []) + user_input.get(
                _OTHER_BRANCHES, []
            )
            try:
                current[CONF_BRANCHES] = normalize_branches({CONF_BRANCHES: selected})
            except ValueError as err:
                errors["base"] = str(err)
            else:
                return self._save_options(current)

        fields = {}
        for key, choices in self._choices.items():
            if not choices:
                continue
            checked = [item["value"] for item in choices if item["value"] in selected]
            mode = (
                SelectSelectorMode.LIST
                if key == CONF_BRANCHES
                else SelectSelectorMode.DROPDOWN
            )
            fields[probatio.Optional(key, default=checked)] = _branch_picker(
                choices, mode
            )
        return self.async_show_form(
            step_id="review_branches",
            data_schema=probatio.Schema(fields),
            description_placeholders={
                "count": str(len(self._choices[CONF_BRANCHES])),
                "total": str(len(BRANCHES)),
            },
            errors=errors,
            last_step=True,
        )

    async def async_step_behavior(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit filtering and timing controls."""

        current = normalize_options(self.config_entry.options)
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                options = normalize_options({**current, **user_input})
            except (TypeError, ValueError) as err:
                errors["base"] = str(err) or "invalid_config"
            else:
                return self._save_options(options)

        return self.async_show_form(
            step_id="behavior",
            data_schema=_behavior_schema({**current, **(user_input or {})}),
            errors=errors,
            description_placeholders=_LIMIT_PLACEHOLDERS,
        )

    async def async_step_webcal(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enable, disable, or rename the private calendar feed."""

        if self._pending is not None:
            owner, current = self._pending
            if owner != self._entry_owner():
                self._pending = None
                return self.async_abort(reason="options_changed")
        else:
            current = normalize_options(self.config_entry.options)
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                options = normalize_options({**current, **user_input})
            except (TypeError, ValueError) as err:
                errors["base"] = str(err) or "invalid_config"
            else:
                if not options[CONF_PUBLISH_WEBCAL]:
                    return self._save_options(options)
                if CONF_WEBCAL_TOKEN not in options:
                    options[CONF_WEBCAL_TOKEN] = token_urlsafe(32)
                self._stage_options(options)
                return await self.async_step_webcal_url()

        return self.async_show_form(
            step_id="webcal",
            data_schema=_webcal_schema({**current, **(user_input or {})}),
            errors=errors,
            description_placeholders={
                **self._webcal_placeholders(current),
                **_LIMIT_PLACEHOLDERS,
            },
        )

    async def async_step_regenerate_webcal(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm invalidation and replace the private feed token."""

        current = normalize_options(self.config_entry.options)
        if CONF_WEBCAL_TOKEN not in current:
            return await self.async_step_webcal()
        if user_input is not None:
            current[CONF_WEBCAL_TOKEN] = token_urlsafe(32)
            self._stage_options(current)
            return await self.async_step_webcal_url()
        return self.async_show_form(
            step_id="regenerate_webcal",
            data_schema=probatio.Schema({}),
        )

    async def async_step_webcal_url(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Display both subscription URL schemes before saving."""

        assert self._pending is not None
        owner, pending_options = self._pending
        if user_input is not None:
            owner_changed = owner != self._entry_owner()
            self._pending = None
            if owner_changed:
                return self.async_abort(reason="options_changed")
            return self._save_options(pending_options)
        token = pending_options[CONF_WEBCAL_TOKEN]
        try:
            urls = webcal_subscription_urls(self.hass, token)
        except NoURLAvailableError:
            return self.async_show_form(
                step_id="webcal",
                data_schema=_webcal_schema(pending_options),
                errors={"base": "webcal_url_unavailable"},
                description_placeholders={
                    "webcal_status": _WEBCAL_URL_UNAVAILABLE,
                    **_LIMIT_PLACEHOLDERS,
                },
            )
        return self.async_show_form(
            step_id="webcal_url",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "http_url": urls.http_url,
                "webcal_url": urls.webcal_url,
                "url_scope": (
                    "This URL uses an external or cloud Home Assistant address. Your calendar service must be able to reach that address; the URL has not been tested from outside your network."
                    if urls.external_url_configured
                    else "This URL uses an internal Home Assistant address. The subscribing device or service needs access to that network; an online calendar service may be unable to reach it."
                ),
            },
        )
