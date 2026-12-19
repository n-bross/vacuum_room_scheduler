"""Shared base entity for Vacuum Room Scheduler."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.entity import DeviceInfo, Entity

from .const import DOMAIN

if TYPE_CHECKING:
    from . import VacuumRoomSchedulerManager


class VacuumRoomSchedulerEntity(Entity):
    """Entity attached to one manager that refreshes when it changes."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: VacuumRoomSchedulerManager, unique_suffix: str) -> None:
        """Initialize the entity."""
        self._manager = manager
        self._unsub_manager: Callable[[], None] | None = None
        self._attr_unique_id = f"{manager.entry.entry_id}_{unique_suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, manager.entry.entry_id)},
            name="Vacuum Room Scheduler",
            manufacturer="nbross",
            model="room scheduler",
        )

    async def async_added_to_hass(self) -> None:
        """Register for manager updates."""
        self._unsub_manager = self._manager.register_state_listener(self._handle_update)
        self.async_on_remove(self._remove_manager_listener)
        self.async_write_ha_state()

    @callback
    def _handle_update(self) -> None:
        """Update the entity when the manager changes."""
        self.async_write_ha_state()

    @callback
    def _remove_manager_listener(self) -> None:
        """Remove the manager listener if present."""
        if self._unsub_manager is not None:
            self._unsub_manager()
            self._unsub_manager = None
