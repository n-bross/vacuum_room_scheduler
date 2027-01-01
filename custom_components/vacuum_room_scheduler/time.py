"""Time entities: when automatic cleaning may start."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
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
    """Set up the start and end of the cleaning time window."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return
    async_add_entities(
        [
            *(WindowTime(manager, key) for key in ("start", "end")),
            *(QuietTime(manager, key) for key in ("start", "end")),
        ]
    )


class WindowTime(VacuumRoomSchedulerEntity, TimeEntity):
    """Earliest or latest time of day for automatic cleaning."""

    def __init__(self, manager: VacuumRoomSchedulerManager, key: str) -> None:
        """Initialize the time entity."""
        super().__init__(manager, f"window_{key}")
        self._key = key
        self._attr_translation_key = f"window_{key}"
        self._attr_icon = "mdi:clock-start" if key == "start" else "mdi:clock-end"

    @property
    def native_value(self) -> time:
        """Return the configured time."""
        return self._manager.window_start if self._key == "start" else self._manager.window_end

    async def async_set_value(self, value: time) -> None:
        """Change the time."""
        await self._manager.async_set_window(self._key, value)


class QuietTime(VacuumRoomSchedulerEntity, TimeEntity):
    """Start or end of the quiet hours, when nothing may run."""

    def __init__(self, manager: VacuumRoomSchedulerManager, key: str) -> None:
        """Initialize the time entity."""
        super().__init__(manager, f"quiet_{key}")
        self._key = key
        self._attr_translation_key = f"quiet_{key}"
        self._attr_icon = "mdi:sleep" if key == "start" else "mdi:sleep-off"

    @property
    def native_value(self) -> time:
        """Return the configured time."""
        return self._manager.quiet_start if self._key == "start" else self._manager.quiet_end

    async def async_set_value(self, value: time) -> None:
        """Change the time."""
        await self._manager.async_set_quiet_hours(self._key, value)
