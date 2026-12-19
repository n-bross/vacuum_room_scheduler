"""Per-room selects for Vacuum Room Scheduler."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import VacuumRoomSchedulerManager
from .const import DATA_MANAGERS, DOMAIN, ROOM_MODE_OPTIONS, WHEN_HOME_OPTIONS
from .entity import VacuumRoomSchedulerEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the per-room cleaning-mode and when-home selects."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return
    entities: list[SelectEntity] = []
    for room in manager.rooms:
        entities.append(RoomModeSelect(manager, room))
        entities.append(RoomWhenHomeSelect(manager, room))
    async_add_entities(entities)


class RoomModeSelect(VacuumRoomSchedulerEntity, SelectEntity):
    """What is cleaned in one room: vacuum and mop, only one, or nothing."""

    _attr_options = ROOM_MODE_OPTIONS
    _attr_translation_key = "room_mode"
    _attr_icon = "mdi:robot-vacuum-variant"

    def __init__(self, manager: VacuumRoomSchedulerManager, room: str) -> None:
        """Initialize the select."""
        super().__init__(manager, f"{room}_room_mode")
        self._room = room
        self._attr_translation_placeholders = {"room": room}

    @property
    def current_option(self) -> str:
        """Return the selected mode."""
        return self._manager.get_room_mode(self._room)

    async def async_select_option(self, option: str) -> None:
        """Change the mode."""
        await self._manager.async_set_room_mode(self._room, option)


class RoomWhenHomeSelect(VacuumRoomSchedulerEntity, SelectEntity):
    """What to do with a due room while someone is home."""

    _attr_options = WHEN_HOME_OPTIONS
    _attr_translation_key = "when_home"
    _attr_icon = "mdi:home-account"

    def __init__(self, manager: VacuumRoomSchedulerManager, room: str) -> None:
        """Initialize the select."""
        super().__init__(manager, f"{room}_when_home")
        self._room = room
        self._attr_translation_placeholders = {"room": room}

    @property
    def current_option(self) -> str:
        """Return the selected behavior."""
        return self._manager.get_room_when_home_option(self._room)

    async def async_select_option(self, option: str) -> None:
        """Change the behavior."""
        await self._manager.async_set_room_when_home_option(self._room, option)
