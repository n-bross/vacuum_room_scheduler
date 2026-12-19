"""Switches to control the Vacuum Room Scheduler at runtime."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import VacuumRoomSchedulerManager
from .const import DATA_MANAGERS, DOMAIN
from .entity import VacuumRoomSchedulerEntity


@dataclass(frozen=True)
class _SwitchSpec:
    key: str
    icon: str
    is_on: Callable[[VacuumRoomSchedulerManager], bool]
    set_on: Callable[[VacuumRoomSchedulerManager, bool], Awaitable[None]]


SWITCHES = (
    _SwitchSpec(
        key="automation",
        icon="mdi:robot-vacuum",
        is_on=lambda manager: manager.automation_enabled,
        set_on=lambda manager, on: manager.async_set_automation_enabled(on),
    ),
    _SwitchSpec(
        key="vacation_mode",
        icon="mdi:palm-tree",
        is_on=lambda manager: manager.vacation_mode,
        set_on=lambda manager, on: manager.async_set_vacation_mode(on),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the control switches."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return
    async_add_entities(VacuumRoomSchedulerSwitch(manager, spec) for spec in SWITCHES)


class VacuumRoomSchedulerSwitch(VacuumRoomSchedulerEntity, SwitchEntity):
    """One on/off control of the scheduler."""

    def __init__(self, manager: VacuumRoomSchedulerManager, spec: _SwitchSpec) -> None:
        """Initialize the switch."""
        super().__init__(manager, spec.key)
        self._spec = spec
        self._attr_translation_key = spec.key
        self._attr_icon = spec.icon

    @property
    def is_on(self) -> bool:
        """Return whether the control is on."""
        return self._spec.is_on(self._manager)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the control on."""
        await self._spec.set_on(self._manager, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the control off."""
        await self._spec.set_on(self._manager, False)
