"""Buttons for Vacuum Room Scheduler."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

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
    vacuum_name = _vacuum_name(hass, manager.vacuum_entity_id)
    async_add_entities(
        [
            SyncRoomsButton(manager),
            SendHomeButton(manager, vacuum_name),
            *(RoomCleanButton(manager, room) for room in manager.rooms),
        ]
    )


def _vacuum_name(hass: HomeAssistant, entity_id: str) -> str:
    """Name of the robot, also while its integration is still starting."""
    state = hass.states.get(entity_id)
    if state is not None and state.state != "unavailable":
        if name := state.attributes.get("friendly_name"):
            return str(name)
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None:
        if entry.name or entry.original_name:
            return str(entry.name or entry.original_name)
        if entry.device_id and (device := dr.async_get(hass).async_get(entry.device_id)):
            return str(device.name_by_user or device.name or "Vacuum")
    return "Vacuum"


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


# Buttons meant for HomeKit/Siri carry a plain name of their own (no device
# prefix), so the Home app shows "Küche sauber machen", not the device name.
_NAMES = {
    "de": {"clean": "{room} sauber machen", "home": "{vacuum} nach Hause"},
    "en": {"clean": "Clean {room}", "home": "Send {vacuum} home"},
}


class RoomCleanButton(VacuumRoomSchedulerEntity, ButtonEntity):
    """Clean one room now (also for HomeKit and Siri)."""

    _attr_has_entity_name = False
    _attr_icon = "mdi:robot-vacuum"

    def __init__(self, manager: VacuumRoomSchedulerManager, room: str) -> None:
        """Initialize the button."""
        super().__init__(manager, f"{room}_clean_now")
        self._room = room
        self._attr_name = _NAMES[manager.text_language()]["clean"].format(room=room)

    async def async_press(self) -> None:
        """Start cleaning the room."""
        await self._manager.async_clean_room_now(self._room)


class SendHomeButton(VacuumRoomSchedulerEntity, ButtonEntity):
    """Stop the vacuum and send it to its dock (also for HomeKit and Siri)."""

    _attr_has_entity_name = False
    _attr_icon = "mdi:home-import-outline"

    def __init__(self, manager: VacuumRoomSchedulerManager, vacuum_name: str) -> None:
        """Initialize the button."""
        super().__init__(manager, "send_home")
        self._attr_name = _NAMES[manager.text_language()]["home"].format(vacuum=vacuum_name)

    async def async_press(self) -> None:
        """Send the vacuum home."""
        await self._manager.async_send_home()
