"""Native Home Assistant integration for Free Library events."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast

import probatio
from homeassistant.components import media_source
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .api import LibraryClient
from .config import (
    branch_distances,
    entry_config,
    normalize_branches,
    selected_branches,
)
from .const import (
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
    CONF_SCAN_INTERVAL,
    CONFIG_ENTRY_MINOR_VERSION,
    DOMAIN,
    SERVICE_RENDER_DIGEST,
)
from .coordinator import (
    LibraryConfigEntry,
    LibraryDataCoordinator,
    coverage_warnings,
    listing_is_healthy,
    source_expansion_details,
    source_keys_for_window,
    source_label,
    supplemental_coverage,
)
from .digest import (
    EmailFacts,
    EmailSettings,
    at_library,
    build_digest,
    image_candidates,
    select_digest_events,
    suits_child,
)
from .email_images import (
    EMAIL_IMAGE_DIRECTORY,
    IMAGE_CACHE_TTL_SECONDS,
    SUBTYPE_EXTENSIONS,
    ImageDownloadBatch,
    StoredImageBundle,
    async_download_event_images,
    purge_stored_image_runs,
    remove_stored_image_run,
    store_downloaded_images,
)
from .email_memory import EmailMemory
from .email_render import DEFAULT_PHOTO_RATIO, EmailPhoto
from .household import DayOffRule
from .household_read import async_read_household
from .model import BRANCHES, Event, digest_week_bounds
from .programs import ProgramCard
from .routes import async_branch_routes
from .webcal import async_register_webcal_view

_LOGGER = logging.getLogger(__name__)

_SMTP_IMAGE_CONTENT_TYPES = {
    extension: f"image/{subtype}" for subtype, extension in SUBTYPE_EXTENSIONS.items()
}

PLATFORMS: tuple[Platform, ...] = (
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.SENSOR,
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_DAY_OFF_SCHEMA = probatio.Schema(
    {
        probatio.Required("match"): probatio.All(
            cv.is_regex, lambda pattern: pattern.pattern
        ),
        probatio.Optional("person", default=""): cv.string,
        probatio.Optional("label", default=""): cv.string,
        probatio.Optional("all_day", default=False): cv.boolean,
    }
)
_PROGRAM_SCHEMA = probatio.Schema(
    {
        probatio.Required("title"): cv.string,
        probatio.Optional("text", default=""): cv.string,
        probatio.Optional("needs", default=[]): probatio.All(
            cv.ensure_list, [cv.string]
        ),
        probatio.Optional("photo", default=""): cv.string,
        probatio.Optional("ends"): cv.time,
        probatio.Optional("park", default=""): cv.string,
        probatio.Optional("park_from"): probatio.Coerce(float),
        probatio.Optional("visits", default=[]): probatio.All(
            cv.ensure_list, [cv.date]
        ),
    }
)
RENDER_DIGEST_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_FORCE_REFRESH, default=True): cv.boolean,
        probatio.Optional(ATTR_EMBED_IMAGES, default=False): cv.boolean,
        probatio.Optional(ATTR_CALENDAR): cv.entity_domain("calendar"),
        probatio.Optional(ATTR_WEATHER): cv.entity_domain("weather"),
        probatio.Optional(ATTR_DAYS_OFF): [_DAY_OFF_SCHEMA],
        probatio.Optional(ATTR_PROGRAMS): [_PROGRAM_SCHEMA],
    }
)


def _email_image_storage(hass: HomeAssistant) -> tuple[Path, str | None]:
    """Return a Local Media-backed image root and its source directory ID."""

    if hass.config.media_dirs:
        source_directory_id = (
            "local"
            if "local" in hass.config.media_dirs
            else min(hass.config.media_dirs)
        )
        return (
            Path(hass.config.media_dirs[source_directory_id]) / EMAIL_IMAGE_DIRECTORY,
            source_directory_id,
        )
    return Path(hass.config.path("www", EMAIL_IMAGE_DIRECTORY)), None


def _smtp_attachments(
    image_paths: tuple[str, ...],
    *,
    image_root: Path,
    source_directory_id: str | None,
) -> list[dict[str, object]]:
    """Build smtp.send_message attachment objects for referenced CID images."""

    if source_directory_id is None:
        return []
    attachments: list[dict[str, object]] = []
    for image_path in image_paths:
        path = Path(image_path)
        relative_path = Path(EMAIL_IMAGE_DIRECTORY) / path.relative_to(image_root)
        attachments.append(
            {
                "media_source": {
                    "media_content_id": media_source.generate_media_source_id(
                        media_source.DOMAIN,
                        f"{source_directory_id}/{relative_path.as_posix()}",
                    ),
                    "media_content_type": (_SMTP_IMAGE_CONTENT_TYPES[path.suffix]),
                },
                "filename": path.name,
                "content_id": path.name,
            }
        )
    return attachments


async def _async_store_images_with_expiry(
    hass: HomeAssistant, image_root: Path, download_batch: ImageDownloadBatch
) -> tuple[StoredImageBundle | None, str | None]:
    """Own the storage result and its expiry even if the render caller leaves."""

    try:
        stored_images = await hass.async_add_executor_job(
            store_downloaded_images, image_root, download_batch
        )
    except OSError:
        return None, None
    if (run_directory := stored_images.run_directory) is None:
        return stored_images, None

    async def _async_remove_images(_now: datetime) -> None:
        await hass.async_add_executor_job(remove_stored_image_run, run_directory)

    async_call_later(hass, IMAGE_CACHE_TTL_SECONDS, _async_remove_images)
    expires_at = (
        datetime.now(UTC) + timedelta(seconds=IMAGE_CACHE_TTL_SECONDS)
    ).isoformat()
    return stored_images, expires_at


async def async_setup(hass: HomeAssistant, config: dict[str, object]) -> bool:
    """Register the native response-returning digest action."""

    del config
    async_register_webcal_view(hass)
    image_root, _source_directory_id = _email_image_storage(hass)
    await hass.async_add_executor_job(purge_stored_image_runs, image_root)
    hass.services.async_register(
        DOMAIN,
        SERVICE_RENDER_DIGEST,
        _async_render_digest,
        schema=RENDER_DIGEST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: LibraryConfigEntry) -> bool:
    """Move branch selection to options without changing the selected feeds."""

    if entry.version != 1:
        return False
    if entry.minor_version == 3:
        try:
            branches = normalize_branches(entry.data)
        except ValueError:
            return False
        data = dict(entry.data)
        del data[CONF_BRANCHES]
        hass.config_entries.async_update_entry(
            entry,
            data=data,
            options={**entry.options, CONF_BRANCHES: branches},
            minor_version=CONFIG_ENTRY_MINOR_VERSION,
        )
    return entry.minor_version == CONFIG_ENTRY_MINOR_VERSION


async def async_setup_entry(hass: HomeAssistant, entry: LibraryConfigEntry) -> bool:
    config = entry_config(entry.data, entry.options)
    client = LibraryClient(async_get_clientsession(hass))
    email_memory = EmailMemory(hass)
    await email_memory.async_load()
    coordinator = LibraryDataCoordinator(
        hass,
        entry,
        client,
        selected_branches(config),
        date.fromisoformat(config[CONF_BIRTH_DATE]),
        timedelta(seconds=config[CONF_SCAN_INTERVAL]),
        email_memory,
    )
    entry.runtime_data = coordinator
    await coordinator.async_config_entry_first_refresh()
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # Core closes coordinator callbacks on setup failure, but already loaded
        # platforms own entity listeners and projection timers separately.
        try:
            await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        except Exception, asyncio.CancelledError:  # noqa: BLE001
            _LOGGER.error("Error unloading platforms after setup failure")
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LibraryConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: LibraryConfigEntry) -> None:
    """Delete what the email remembered about this entry's programs."""

    del entry
    await EmailMemory(hass).async_remove()


async def _async_travel(
    hass: HomeAssistant, options: Mapping[str, Any], events: Sequence[Event]
) -> dict[str, tuple[int | None, int | None]]:
    """Return each branch's walk and drive in minutes, when the entry allows it."""

    if (
        not options.get(CONF_DIGEST_ROUTES)
        or not (key := options.get(CONF_API_KEY))
        or not any(at_library(event) for event in events)
    ):
        return {}
    walking, driving = await async_branch_routes(hass, key)
    return {
        code: (
            walk.minutes if (walk := walking.get(code)) else None,
            drive.minutes if (drive := driving.get(code)) else None,
        )
        for code in walking.keys() | driving.keys()
    }


def _program_cards(programs: Sequence[Mapping[str, Any]]) -> tuple[ProgramCard, ...]:
    return tuple(
        ProgramCard(
            **{
                **program,
                "needs": tuple(program["needs"]),
                "visits": tuple(program["visits"]),
            }
        )
        for program in programs
    )


async def _async_render_digest(call: ServiceCall) -> ServiceResponse:
    """Refresh source data and return an email payload with coverage metadata."""

    hass = call.hass
    loaded_entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    ]
    if len(loaded_entries) != 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="single_loaded_entry_required",
        )

    entry = loaded_entries[0]
    coordinator = entry.runtime_data
    accepted_owner = (dict(entry.data), dict(entry.options))
    config = entry_config(*accepted_owner)

    def check_owner() -> None:
        if (
            entry.state is not ConfigEntryState.LOADED
            or getattr(entry, "runtime_data", None) is not coordinator
            or accepted_owner != (dict(entry.data), dict(entry.options))
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="settings_changed_during_render",
            )

    if call.data[ATTR_FORCE_REFRESH]:
        await coordinator.async_request_refresh_and_wait()
        if not coordinator.last_update_success:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="library_refresh_failed",
            )
        check_owner()
    data = coordinator.data

    reference_date = dt_util.now().date()
    branches = selected_branches(config)
    source_counts = {
        BRANCHES[code].name: count for code, count in data.source_counts.items()
    }
    week_start, week_end = digest_week_bounds(reference_date)
    birth_date = date.fromisoformat(config[CONF_BIRTH_DATE])
    settings = EmailSettings(
        child_name=config[CONF_CHILD_NAME],
        birth_date=birth_date,
        filter_mode=config[CONF_FILTER_MODE],
        leeway_months=config[CONF_AGE_LEEWAY],
        duration_minutes=config[CONF_CALENDAR_DURATION],
        longest_walk=config[CONF_LONGEST_WALK],
        extra_favorites=tuple(config[CONF_EXTRA_FAVORITES]),
    )
    relevant_error_keys = source_keys_for_window(
        data.source_errors, birth_date, week_start, week_end
    )
    source_errors = [source_label(key) for key in relevant_error_keys]
    source_warnings = coverage_warnings(data, birth_date, week_start, week_end)
    supplemental_failures, supplemental_limitations = supplemental_coverage(
        data, birth_date, week_start, week_end
    )
    source_warnings.extend(supplemental_failures)
    distance_by_branch_code = branch_distances(
        branches, hass.config.latitude, hass.config.longitude
    )
    selection = select_digest_events(
        data.events,
        birth_date=birth_date,
        filter_mode=settings.filter_mode,
        leeway_months=settings.leeway_months,
        week_start=week_start,
        week_end=week_end,
    )
    travel = await _async_travel(hass, accepted_owner[1], selection.included)
    household = await async_read_household(
        hass,
        call.context,
        calendar=call.data.get(ATTR_CALENDAR),
        weather=call.data.get(ATTR_WEATHER),
        rules=tuple(DayOffRule(**rule) for rule in call.data.get(ATTR_DAYS_OFF, ())),
        today=reference_date,
        week_end=week_end,
    )
    check_owner()
    memory = coordinator.email_memory
    embed_images = call.data[ATTR_EMBED_IMAGES]
    photo_sources = {
        event.image_url: event.image_url
        for event in selection.included
        if event.image_url
    }
    if embed_images:
        image_root, source_directory_id = _email_image_storage(hass)
        preparation = coordinator.image_preparation
        if preparation and preparation.week_start != week_start:
            preparation = None
        preparation_summary = preparation.summary() if preparation else None
        download_batch = await async_download_event_images(
            async_get_clientsession(hass),
            image_candidates(selection, distance_by_branch_code),
            preparation.images if preparation else None,
        )
        image_download_failure_count = download_batch.failure_count
        image_download_failure_examples = download_batch.failure_examples
        await hass.async_add_executor_job(
            purge_stored_image_runs,
            image_root,
            datetime.now(UTC).timestamp() - IMAGE_CACHE_TTL_SECONDS,
        )
        stored_images, image_expires_at = await asyncio.shield(
            hass.async_create_task(
                _async_store_images_with_expiry(hass, image_root, download_batch),
                f"{DOMAIN} store digest images",
            )
        )
        photo_sources = {url: url for url in download_batch.fallback_urls}
        embedded_image_paths: tuple[str, ...] = ()
        if stored_images is None:
            image_download_failure_count = download_batch.requested_count
            image_download_failure_examples = (
                "Home Assistant could not store digest images",
            )
            photo_sources.update(
                (image.source_url, image.source_url) for image in download_batch.images
            )
        else:
            photo_sources.update(stored_images.source_url_to_cid)
            embedded_image_paths = stored_images.paths
    cards = _program_cards(call.data.get(ATTR_PROGRAMS, ()))
    # The entry may have been removed while photos loaded, and its store with it.
    check_owner()
    unsaved = embed_images and memory.remember_photos(
        download_batch.ratios, data.events
    )
    # Missing or older listings would make their programs look stopped.
    if (
        ATTR_PROGRAMS in call.data
        and coordinator.last_update_success
        and not source_warnings
        and listing_is_healthy(data)
    ):
        unsaved = True
        memory.review(
            data.events,
            cards,
            reference_date,
            lambda event: suits_child(event, settings, reference_date),
        )
        coordinator.async_update_listeners()
    if unsaved:
        await memory.async_save()
    response = await hass.async_add_executor_job(
        partial(
            build_digest,
            settings=settings,
            facts=EmailFacts(
                household=household,
                cards=cards,
                photos={
                    url: EmailPhoto(
                        source, memory.photo_ratios.get(url, DEFAULT_PHOTO_RATIO)
                    )
                    for url, source in photo_sources.items()
                },
                travel=travel,
            ),
            events=data.events,
            selection=selection,
            reference_date=reference_date,
            source_counts=source_counts,
            source_errors=source_errors,
            source_warnings=source_warnings,
            supplemental_age_failures=supplemental_failures,
            supplemental_age_limitations=supplemental_limitations,
        )
    )
    check_owner()
    metadata = cast(dict[str, Any], response["metadata"])
    metadata["expanded_capped_sources"] = source_expansion_details(data.source_statuses)
    metadata["fetched_at"] = data.fetched_at.isoformat()
    if embed_images:
        rendered_html = cast(str, response["html"])
        embedded_image_paths = tuple(
            path
            for path in embedded_image_paths
            if f'src="cid:{Path(path).name}"' in rendered_html
        )
        response["images"] = list(embedded_image_paths)
        attachments = _smtp_attachments(
            embedded_image_paths,
            image_root=image_root,
            source_directory_id=source_directory_id,
        )
        response["attachments"] = attachments
        metadata["embedded_image_count"] = len(embedded_image_paths)
        metadata["smtp_attachment_count"] = len(attachments)
        metadata["image_download_count"] = download_batch.requested_count
        metadata["image_preparation"] = preparation_summary
        metadata["prepared_image_count"] = sum(
            image.fresh_until > 0 for image in download_batch.images
        )
        metadata["image_download_failure_count"] = image_download_failure_count
        metadata["image_download_failure_examples"] = list(
            image_download_failure_examples
        )
        metadata["image_expires_at"] = image_expires_at
    return cast(ServiceResponse, response)
