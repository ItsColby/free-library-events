"""UI configuration for Free Library Events."""

from __future__ import annotations

from math import inf
from secrets import token_urlsafe
from typing import Any

import probatio
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_API_KEY
from homeassistant.core import callback
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.selector import (
    BooleanSelector,
    DateSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util.unit_system import UnitSystem

from .config import (
    normalize_branches,
    normalize_options,
    normalize_profile,
    updated_entry_options,
)
from .const import (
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
    MAX_EXTRA_FAVORITES,
    MAX_LONGEST_WALK,
    MAX_SCAN_INTERVAL,
    MAX_WEBCAL_NAME_LENGTH,
    MIN_CALENDAR_DURATION,
    MIN_SCAN_INTERVAL,
    NAME,
)
from .model import BRANCHES, FILTER_MODE_FITS
from .routes import Route, async_branch_routes, route_label
from .webcal import webcal_subscription_urls

_REMOVE_KEY = "remove_key"
_WALK_MINUTES = "walk_minutes"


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
    walking: dict[str, Route],
    driving: dict[str, Route],
    units: UnitSystem,
    selected: list[str],
    limit: int | None,
) -> list[SelectOptionDict]:
    """Sort before rounding. Missing walks follow mapped walks in directory order."""

    choices = []
    for code in sorted(
        BRANCHES, key=lambda code: walking[code].meters if code in walking else inf
    ):
        walk = walking.get(code)
        if (
            limit is not None
            and code not in selected
            and (walk is None or walk.minutes is None or walk.minutes > limit)
        ):
            continue
        branch = BRANCHES[code]
        label = branch.name
        if walking or driving:
            # Native checkbox rows have fixed height even when labels wrap.
            name = branch.short_name or branch.name.removesuffix(" Library")
            label = (
                f"{name} · {route_label(walk, driving.get(code), units, compact=True)}"
            )
        choices.append(SelectOptionDict(value=code, label=label))
    return choices


def _behavior_schema(defaults: dict[str, Any]) -> probatio.Schema:
    """Return the matching, timing and email fields."""

    return probatio.Schema(
        {
            probatio.Required(
                CONF_FILTER_MODE, default=defaults[CONF_FILTER_MODE]
            ): SelectSelector(SelectSelectorConfig(options=list(FILTER_MODE_FITS))),
            probatio.Required(
                CONF_AGE_LEEWAY, default=defaults[CONF_AGE_LEEWAY]
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0, max=MAX_AGE_LEEWAY, step=1, mode=NumberSelectorMode.BOX
                )
            ),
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
            probatio.Required(
                CONF_LONGEST_WALK, default=defaults[CONF_LONGEST_WALK]
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0, max=MAX_LONGEST_WALK, step=1, mode=NumberSelectorMode.BOX
                )
            ),
            # Suggested, not a default, so that removing the last name saves.
            probatio.Optional(
                CONF_EXTRA_FAVORITES,
                description={"suggested_value": defaults[CONF_EXTRA_FAVORITES]},
            ): TextSelector(TextSelectorConfig(multiple=True)),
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


# The calendar view, picker and digest read these directly from the entry.
_LIVE_OPTIONS = frozenset(
    {
        CONF_PUBLISH_WEBCAL,
        CONF_WEBCAL_NAME,
        CONF_WEBCAL_TOKEN,
        CONF_API_KEY,
        CONF_DIGEST_ROUTES,
        CONF_LONGEST_WALK,
        CONF_EXTRA_FAVORITES,
    }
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
    "max_age_leeway": str(MAX_AGE_LEEWAY),
    "max_longest_walk": str(MAX_LONGEST_WALK),
    "max_extra_favorites": str(MAX_EXTRA_FAVORITES),
}


class FreeLibraryEventsOptionsFlow(config_entries.OptionsFlowWithReload):
    """Manage optional behavior and calendar publication."""

    _pending: tuple[_EntryOwner, dict[str, Any]] | None = None
    _choices: list[SelectOptionDict]
    _route_note: str

    def _save_options(self, normalized_options: dict[str, Any]) -> ConfigFlowResult:
        """Save options, reloading only for runtime changes."""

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
        self.automatic_reload = not changed <= _LIVE_OPTIONS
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
        menu_options = ["branches", "routes", "behavior", "webcal"]
        if self.config_entry.options.get(CONF_API_KEY):
            menu_options.insert(1, "walking")
        if CONF_WEBCAL_TOKEN in current:
            menu_options.append("regenerate_webcal")
        return self.async_show_menu(
            step_id="init",
            menu_options=menu_options,
            description_placeholders=self._webcal_placeholders(current),
        )

    async def async_step_routes(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Preview a new key in the picker before replacing any saved key."""

        if self._pending is None:
            self._stage_options(normalize_options(self.config_entry.options))
        assert self._pending is not None
        owner, current = self._pending
        if owner != self._entry_owner():
            return self.async_abort(reason="options_changed")
        enabled = bool(self.config_entry.options.get(CONF_API_KEY))
        errors: dict[str, str] = {}
        if user_input is not None:
            if enabled and user_input.get(_REMOVE_KEY):
                options = dict(self.config_entry.options)
                options.pop(CONF_API_KEY)
                options.pop(CONF_DIGEST_ROUTES, None)
                self.automatic_reload = False
                return self.async_create_entry(data=options)
            current[CONF_DIGEST_ROUTES] = user_input[CONF_DIGEST_ROUTES]
            key = user_input.get(CONF_API_KEY, "").strip()
            if enabled and not key:
                return self._save_options(current)
            if key and key.isascii() and key.isprintable():
                walking, driving = await async_branch_routes(self.hass, key)
                if owner != self._entry_owner():
                    return self.async_abort(reason="options_changed")
                if walking or driving:
                    current[CONF_API_KEY] = key
                    return self._show_branches(walking, driving)
                errors["base"] = "routes_unavailable"
            else:
                errors[CONF_API_KEY] = "invalid_key"

        fields: dict[Any, Any] = {
            probatio.Optional(probatio.Secret(CONF_API_KEY)): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
            probatio.Required(
                CONF_DIGEST_ROUTES,
                default=current.get(
                    CONF_DIGEST_ROUTES, owner[1].get(CONF_DIGEST_ROUTES, not enabled)
                ),
            ): BooleanSelector(),
        }
        if enabled:
            fields[probatio.Optional(_REMOVE_KEY, default=False)] = BooleanSelector()
        return self.async_show_form(
            step_id="routes",
            data_schema=probatio.Schema(fields),
            description_placeholders={"account_url": "https://account.heigit.org/"},
            errors=errors,
        )

    async def async_step_walking(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Limit this visit to nearby and previously selected branches."""

        if user_input is None:
            self._stage_options(normalize_options(self.config_entry.options))
            return self.async_show_form(
                step_id="walking",
                data_schema=probatio.Schema(
                    {
                        probatio.Required(_WALK_MINUTES, default=20): NumberSelector(
                            NumberSelectorConfig(
                                min=1, step=1, mode=NumberSelectorMode.BOX
                            )
                        )
                    }
                ),
                last_step=False,
            )
        return await self._open_picker(int(user_input[_WALK_MINUTES]))

    async def _open_picker(self, limit: int | None = None) -> ConfigFlowResult:
        assert self._pending is not None
        owner, _ = self._pending
        if owner != self._entry_owner():
            return self.async_abort(reason="options_changed")
        key = owner[1].get(CONF_API_KEY)
        walking, driving = (
            await async_branch_routes(self.hass, key) if key else ({}, {})
        )
        if owner != self._entry_owner():
            return self.async_abort(reason="options_changed")
        return self._show_branches(walking, driving, limit)

    def _show_branches(
        self,
        walking: dict[str, Route],
        driving: dict[str, Route],
        limit: int | None = None,
    ) -> ConfigFlowResult:
        """Keep the same distances and selection on a validation retry."""

        assert self._pending is not None
        owner, current = self._pending
        prefix = ""
        if limit is not None:
            if any(route.minutes is not None for route in walking.values()):
                prefix = f"Walks up to {limit} min plus your selected branches. Open Library branches to see all.\n\n"
            else:
                limit = None
                prefix = "Walking times unavailable. Showing all branches.\n\n"
        self._choices = _branch_choices(
            walking, driving, self.hass.config.units, current[CONF_BRANCHES], limit
        )
        if walking or driving:
            self._route_note = (
                "Estimates from home, shortest walk first. Driving times exclude live traffic.\n\n"
                "© [openrouteservice.org](https://openrouteservice.org/) by HeiGIT | "
                "Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)"
            )
            if len(walking) < len(BRANCHES) or len(driving) < len(BRANCHES):
                self._route_note = (
                    "A dash means the route is unavailable. " + self._route_note
                )
        elif owner[1].get(CONF_API_KEY):
            self._route_note = (
                "Routes unavailable. Reopen Library branches to retry "
                "or check your key under Route distances."
            )
        else:
            self._route_note = (
                "For walking and driving estimates from home, set up Route distances."
            )
        self._route_note = prefix + self._route_note
        return self._branch_form(current[CONF_BRANCHES], {})

    def _branch_form(
        self, selected: list[str], errors: dict[str, str]
    ) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="branches",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_BRANCHES, default=selected): _branch_picker(
                        self._choices, SelectSelectorMode.LIST
                    )
                }
            ),
            description_placeholders={"routes": self._route_note},
            errors=errors,
            last_step=True,
        )

    async def async_step_branches(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all branches, even if the routing service is unavailable."""

        if user_input is None:
            self._stage_options(normalize_options(self.config_entry.options))
            return await self._open_picker()

        assert self._pending is not None
        owner, current = self._pending
        if owner != self._entry_owner():
            return self.async_abort(reason="options_changed")
        try:
            current[CONF_BRANCHES] = normalize_branches(user_input)
        except ValueError as err:
            return self._branch_form(
                user_input.get(CONF_BRANCHES, []), {"base": str(err)}
            )
        return self._save_options(current)

    async def async_step_behavior(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit matching, timing and email controls."""

        current = normalize_options(self.config_entry.options)
        errors: dict[str, str] = {}
        if user_input is not None:
            # The form leaves out an emptied list.
            user_input = {CONF_EXTRA_FAVORITES: [], **user_input}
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
