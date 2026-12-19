"""Per-room interval selects for Vacuum Room Scheduler."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import CLEAN_MODE_MOP, CLEAN_MODE_VACUUM, VacuumRoomSchedulerManager
from .const import DATA_MANAGERS, DOMAIN, INTERVAL_OPTIONS, WHEN_HOME_OPTIONS
from .entity import VacuumRoomSchedulerEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the per-room interval and when-home selects."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return
    entities: list[SelectEntity] = []
    for room in manager.rooms:
        entities.append(RoomIntervalSelect(manager, room, CLEAN_MODE_VACUUM))
        entities.append(RoomIntervalSelect(manager, room, CLEAN_MODE_MOP))
        entities.append(RoomWhenHomeSelect(manager, room))
    async_add_entities(entities)


class RoomIntervalSelect(VacuumRoomSchedulerEntity, SelectEntity):
    """How often one room is vacuumed or mopped."""

    _attr_options = INTERVAL_OPTIONS

    def __init__(
        self, manager: VacuumRoomSchedulerManager, room: str, mode: str
    ) -> None:
        """Initialize the select."""
        super().__init__(manager, f"{room}_{mode}_interval")
        self._room = room
        self._mode = mode
        self._attr_translation_key = f"{mode}_interval"
        self._attr_translation_placeholders = {"room": room}
        self._attr_icon = (
            "mdi:calendar-sync" if mode == CLEAN_MODE_VACUUM else "mdi:water"
        )

    @property
    def current_option(self) -> str:
        """Return the selected interval."""
        return self._manager.get_room_interval_option(self._room, self._mode)

    @property
    def extra_state_attributes(self) -> dict[str, int | None]:
        """Expose the interval in force (includes default and vacation mode)."""
        return {
            "effective_interval_days": self._manager.get_interval_days(
                self._room, self._mode
            )
        }

    async def async_select_option(self, option: str) -> None:
        """Change the interval."""
        await self._manager.async_set_room_interval_option(
            self._room, self._mode, option
        )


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
