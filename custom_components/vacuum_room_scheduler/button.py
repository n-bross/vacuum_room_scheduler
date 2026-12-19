"""Buttons for Vacuum Room Scheduler."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import VacuumRoomSchedulerManager
from .const import DATA_MANAGERS, DOMAIN
from .entity import VacuumRoomSchedulerEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the buttons."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return
    async_add_entities([SyncRoomsButton(manager)])


class SyncRoomsButton(VacuumRoomSchedulerEntity, ButtonEntity):
    """Take over new rooms from the vacuum's map."""

    _attr_translation_key = "sync_rooms"
    _attr_icon = "mdi:map-plus"

    def __init__(self, manager: VacuumRoomSchedulerManager) -> None:
        """Initialize the button."""
        super().__init__(manager, "sync_rooms")

    async def async_press(self) -> None:
        """Synchronize the rooms."""
        await self._manager.async_sync_rooms()
