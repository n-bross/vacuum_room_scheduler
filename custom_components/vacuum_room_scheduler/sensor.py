"""Sensor platform for Vacuum Room Scheduler."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import (
    CLEAN_MODE_MOP,
    CLEAN_MODE_VACUUM,
    STATUS_OPTIONS,
    VacuumRoomSchedulerManager,
)
from .const import DATA_MANAGERS, DOMAIN
from .entity import VacuumRoomSchedulerEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up room status sensors from a config entry."""
    manager = hass.data[DOMAIN][DATA_MANAGERS].get(entry.entry_id)
    if manager is None:
        return

    entities: list[SensorEntity] = [
        VacuumRoomSchedulerStatusSensor(manager),
        VacuumRoomSchedulerNextStepSensor(manager),
    ]
    for room_name in manager.rooms:
        entities.append(VacuumRoomLastCleanedSensor(manager, room_name, CLEAN_MODE_VACUUM))
        entities.append(VacuumRoomLastCleanedSensor(manager, room_name, CLEAN_MODE_MOP))
        entities.append(VacuumRoomNextPlannedSensor(manager, room_name, CLEAN_MODE_VACUUM))
        entities.append(VacuumRoomNextPlannedSensor(manager, room_name, CLEAN_MODE_MOP))

    async_add_entities(entities)


class VacuumRoomLastCleanedSensor(VacuumRoomSchedulerEntity, SensorEntity):
    """Timestamp sensor for a room/mode pair."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _unique_kind = "last_cleaned"

    def __init__(
        self,
        manager: VacuumRoomSchedulerManager,
        room_name: str,
        mode: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(manager, f"{room_name}_{mode}_{self._unique_kind}")
        self._room_name = room_name
        self._mode = mode
        mode_label = "vacuumed" if mode == CLEAN_MODE_VACUUM else "mopped"
        self._attr_name = f"{room_name} last {mode_label}"

    @property
    def native_value(self) -> datetime | None:
        """Return the last cleaned timestamp."""
        return self._manager.get_last_cleaned(self._room_name, self._mode)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose supporting room metadata."""
        last_prompted = self._manager.get_last_prompted(self._room_name, self._mode)
        scheduled = self._manager.get_scheduled(self._room_name, self._mode)

        attrs: dict[str, Any] = {
            "room": self._room_name,
            "mode": self._mode,
            "segment_id": self._manager.get_room_segment_id(self._room_name),
            "area_id": self._manager.get_room_area_id(self._room_name),
            "last_prompted": last_prompted.isoformat() if last_prompted else None,
            "scheduled": scheduled.isoformat() if scheduled else None,
        }

        if self.native_value is not None:
            attrs["last_cleaned_local"] = dt_util.as_local(self.native_value).isoformat()

        return attrs


class VacuumRoomNextPlannedSensor(VacuumRoomSchedulerEntity, SensorEntity):
    """Timestamp sensor for the next planned room/mode cleaning."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _unique_kind = "next_planned"

    def __init__(
        self,
        manager: VacuumRoomSchedulerManager,
        room_name: str,
        mode: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(manager, f"{room_name}_{mode}_{self._unique_kind}")
        self._room_name = room_name
        self._mode = mode
        mode_label = "vacuum" if mode == CLEAN_MODE_VACUUM else "mop"
        self._attr_name = f"{room_name} next {mode_label} due"

    @property
    def native_value(self) -> datetime | None:
        """Return the next planned cleaning timestamp."""
        return self._manager.get_next_planned(self._room_name, self._mode)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose supporting room metadata."""
        scheduled = self._manager.get_scheduled(self._room_name, self._mode)
        last_cleaned = self._manager.get_last_cleaned(self._room_name, self._mode)
        next_due = self._manager.get_next_planned(self._room_name, self._mode)
        interval_days = self._manager.get_interval_days(self._room_name, self._mode)

        attrs: dict[str, Any] = {
            "room": self._room_name,
            "mode": self._mode,
            "segment_id": self._manager.get_room_segment_id(self._room_name),
            "area_id": self._manager.get_room_area_id(self._room_name),
            "scheduled": scheduled.isoformat() if scheduled else None,
            "next_due": next_due.isoformat() if next_due else None,
            "interval_days": interval_days,
            "planning_source": "scheduled" if scheduled else ("due" if last_cleaned else "unknown"),
        }

        if self.native_value is not None:
            attrs["next_planned_local"] = dt_util.as_local(self.native_value).isoformat()

        return attrs


class VacuumRoomSchedulerStatusSensor(VacuumRoomSchedulerEntity, SensorEntity):
    """Explains what the scheduler is doing (or why it is not cleaning)."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUS_OPTIONS
    _attr_translation_key = "status"
    _attr_icon = "mdi:information-outline"

    def __init__(self, manager: VacuumRoomSchedulerManager) -> None:
        """Initialize the sensor."""
        super().__init__(manager, "status")

    @property
    def native_value(self) -> str:
        """Return the current status."""
        return self._manager.get_status()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose controls, due tasks and the last failure."""
        failure = self._manager.get_last_failure() or {}
        return {
            "automation_enabled": self._manager.automation_enabled,
            "vacation_mode": self._manager.vacation_mode,
            "open_questions": [
                f"{room} ({mode})" for room, mode in self._manager.get_open_asks()
            ],
            "due_tasks": [
                f"{room} ({mode})" for room, mode in self._manager.get_due_tasks()
            ],
            "rooms_missing_on_vacuum_map": self._manager.get_rooms_missing_on_map(),
            "plan": _plan_attribute(self._manager),
            "last_failure": failure.get("message"),
            "last_failure_time": failure.get("time"),
        }


def _plan_attribute(manager: VacuumRoomSchedulerManager) -> list[dict[str, Any]]:
    """Return the plan with ISO timestamps, for attributes and dashboards."""
    return [
        {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in item.items()
        }
        for item in manager.get_plan()
    ]


class VacuumRoomSchedulerNextStepSensor(VacuumRoomSchedulerEntity, SensorEntity):
    """When the scheduler next does something (start, ask, or the next due room)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "next_step"
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, manager: VacuumRoomSchedulerManager) -> None:
        """Initialize the sensor."""
        super().__init__(manager, "next_step")

    @property
    def native_value(self) -> datetime | None:
        """Return the time of the first timed step."""
        if not self._manager.automation_enabled:
            return None
        for item in self._manager.get_plan():
            if (when := item["at"] or item.get("ask_at")) is not None:
                return when
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the whole plan."""
        plan = _plan_attribute(self._manager)
        first = next((item for item in plan if item["at"] is not None), None)
        return {
            "plan": plan,
            "rooms": first["room"] if first else None,
            "action": first["action"] if first else None,
            "window_start": self._manager.window_start.strftime("%H:%M"),
            "window_end": self._manager.window_end.strftime("%H:%M"),
            "someone_home": self._manager._is_someone_home(),
        }
