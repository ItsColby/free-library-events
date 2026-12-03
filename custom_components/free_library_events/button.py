"""Manual refresh button for Free Library Events."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, UpdateFailed

from .const import DOMAIN
from .coordinator import LibraryConfigEntry, LibraryDataCoordinator
from .entity import service_device_info

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LibraryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the manual refresh button."""

    async_add_entities([LibraryRefreshButton(entry.runtime_data)])


class LibraryRefreshButton(CoordinatorEntity[LibraryDataCoordinator], ButtonEntity):
    """Request an immediate refresh of the selected branch feeds."""

    _attr_has_entity_name = True
    _attr_translation_key = "refresh_events"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: LibraryDataCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_refresh"
        self._attr_device_info = service_device_info()

    @property
    def available(self) -> bool:
        """Keep manual recovery available when a refresh fails."""

        return True

    async def async_press(self) -> None:
        """Refresh the selected official feeds now."""

        try:
            await self.coordinator.async_request_refresh_and_wait()
        except UpdateFailed:
            pass
        else:
            if self.coordinator.last_update_success:
                return
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="manual_refresh_failed",
        ) from None
