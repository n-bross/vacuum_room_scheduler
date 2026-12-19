"""Per-room interval numbers for Vacuum Room Scheduler."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant

from . import VacuumRoomSchedulerManager
from .const import (
    ASK_AFTER_MAX_DAYS,
    ASK_AFTER_MIN_DAYS,
    DATA_MANAGERS,
    DOMAIN,
    ROOM_INTERVAL_MAX_DAYS,
    ROOM_INTERVAL_MIN_DAYS,
)
from .entity import VacuumRoomSchedulerEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up one interval number per room."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return
    async_add_entities(
        [DefaultNumber(manager, "interval"), DefaultNumber(manager, "ask_after")]
        + [RoomIntervalNumber(manager, room) for room in manager.rooms]
        + [RoomAskAfterDaysNumber(manager, room) for room in manager.rooms]
    )


class RoomIntervalNumber(VacuumRoomSchedulerEntity, NumberEntity):
    """Every how many days a room is cleaned (vacuum and mop together)."""

    _attr_translation_key = "room_interval"
    _attr_icon = "mdi:calendar-sync"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = ROOM_INTERVAL_MIN_DAYS
    _attr_native_max_value = ROOM_INTERVAL_MAX_DAYS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, manager: VacuumRoomSchedulerManager, room: str) -> None:
        """Initialize the number."""
        super().__init__(manager, f"{room}_room_interval")
        self._room = room
        self._attr_translation_placeholders = {"room": room}

    @property
    def native_value(self) -> int:
        """Return the interval in days."""
        return self._manager.get_room_interval_days(self._room)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the interval in force (vacation mode stretches it)."""
        return {
            "effective_vacuum_interval_days": self._manager.get_interval_days(
                self._room, "vacuum"
            ),
            "effective_mop_interval_days": self._manager.get_interval_days(
                self._room, "mop"
            ),
        }

    async def async_set_native_value(self, value: float) -> None:
        """Change the interval."""
        await self._manager.async_set_room_interval_days(self._room, round(value))


class RoomAskAfterDaysNumber(VacuumRoomSchedulerEntity, NumberEntity):
    """Days a due room waits for an empty home before the phone asks."""

    _attr_translation_key = "ask_after_days"
    _attr_icon = "mdi:cellphone-message"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = ASK_AFTER_MIN_DAYS
    _attr_native_max_value = ASK_AFTER_MAX_DAYS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, manager: VacuumRoomSchedulerManager, room: str) -> None:
        """Initialize the number."""
        super().__init__(manager, f"{room}_room_ask_after_days")
        self._room = room
        self._attr_translation_placeholders = {"room": room}

    @property
    def native_value(self) -> int:
        """Return the days."""
        return self._manager.get_room_ask_after_days(self._room)

    async def async_set_native_value(self, value: float) -> None:
        """Change the days."""
        await self._manager.async_set_room_ask_after_days(self._room, round(value))


class DefaultNumber(VacuumRoomSchedulerEntity, NumberEntity):
    """A number setting for all rooms without their own settings."""

    _attr_mode = NumberMode.BOX
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, manager: VacuumRoomSchedulerManager, key: str) -> None:
        """Initialize the number."""
        super().__init__(manager, f"default_{key}")
        self._key = key
        self._attr_translation_key = f"default_{key}"
        if key == "interval":
            self._attr_icon = "mdi:calendar-sync"
            self._attr_native_min_value = ROOM_INTERVAL_MIN_DAYS
            self._attr_native_max_value = ROOM_INTERVAL_MAX_DAYS
        else:
            self._attr_icon = "mdi:cellphone-message"
            self._attr_native_min_value = ASK_AFTER_MIN_DAYS
            self._attr_native_max_value = ASK_AFTER_MAX_DAYS

    @property
    def native_value(self) -> int:
        """Return the setting."""
        return self._manager.get_default(self._key)

    async def async_set_native_value(self, value: float) -> None:
        """Change the setting."""
        await self._manager.async_set_default(self._key, round(value))
