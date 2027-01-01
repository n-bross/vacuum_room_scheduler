"""Per-room selects for Vacuum Room Scheduler."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event

from . import VacuumRoomSchedulerManager
from .const import (
    DATA_MANAGERS,
    DOMAIN,
    DOOR_NONE,
    ROOM_MODE_OPTIONS,
    SEGMENT_UNASSIGNED,
    WHEN_HOME_OPTIONS,
)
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
    entities: list[SelectEntity] = [
        DefaultSelect(manager, "mode", ROOM_MODE_OPTIONS, "mdi:robot-vacuum-variant"),
        DefaultSelect(manager, "when_home", WHEN_HOME_OPTIONS, "mdi:home-account"),
    ]
    for room in manager.rooms:
        entities.append(RoomModeSelect(manager, room))
        entities.append(RoomWhenHomeSelect(manager, room))
        entities.append(RoomDoorSelect(manager, room))
    async_add_entities(entities)

    # One "which room is this" select per room on the vacuum's map. Rooms that
    # appear later (new map, vacuum loaded after us) get theirs when they show up.
    known_segments: set[int] = set()

    @callback
    def _add_segment_selects(_event: Event | None = None) -> None:
        new = {
            segment_id: name
            for segment_id, name in manager.get_vacuum_segments().items()
            if segment_id not in known_segments
        }
        if not new:
            return
        known_segments.update(new)
        async_add_entities(
            SegmentAreaSelect(manager, segment_id, name)
            for segment_id, name in sorted(new.items())
        )

    _add_segment_selects()
    entry.async_on_unload(
        async_track_state_change_event(
            hass, [manager.vacuum_entity_id], _add_segment_selects
        )
    )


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


class RoomDoorSelect(VacuumRoomSchedulerEntity, SelectEntity):
    """The door a room is reached through; closed means the room is skipped."""

    _attr_translation_key = "room_door"
    _attr_icon = "mdi:door"

    def __init__(self, manager: VacuumRoomSchedulerManager, room: str) -> None:
        """Initialize the select."""
        super().__init__(manager, f"{room}_door")
        self._room = room
        self._attr_translation_placeholders = {"room": room}

    def _labels(self) -> dict[str, str]:
        """Return option label -> door sensor entity id."""
        labels: dict[str, str] = {}
        for entity_id, name in sorted(self._manager.get_door_sensors().items()):
            labels[name if name not in labels else f"{name} ({entity_id})"] = entity_id
        return labels

    @property
    def options(self) -> list[str]:
        """Return "none" and the door sensors."""
        options = [DOOR_NONE, *self._labels()]
        if self.current_option not in options:
            options.append(self.current_option)
        return options

    @property
    def current_option(self) -> str:
        """Return the selected door."""
        door = self._manager.get_room_door(self._room)
        if door is None:
            return DOOR_NONE
        return next((label for label, entity_id in self._labels().items() if entity_id == door), door)

    async def async_select_option(self, option: str) -> None:
        """Change the door."""
        if option == DOOR_NONE:
            await self._manager.async_set_room_door(self._room, None)
            return
        door = self._labels().get(option) or (
            option if option in self._manager.get_door_sensors() else None
        )
        if door is None:
            raise ValueError(f"Unknown door {option}")
        await self._manager.async_set_room_door(self._room, door)


class SegmentAreaSelect(VacuumRoomSchedulerEntity, SelectEntity):
    """Which smart-home room a room of the vacuum's map is."""

    _attr_translation_key = "segment_area"
    _attr_icon = "mdi:floor-plan"

    def __init__(
        self, manager: VacuumRoomSchedulerManager, segment_id: int, vacuum_name: str
    ) -> None:
        """Initialize the select."""
        super().__init__(manager, f"segment_{segment_id}_area")
        self._segment_id = segment_id
        self._attr_translation_placeholders = {
            "segment": f"{vacuum_name} ({segment_id})"
        }

    @property
    def available(self) -> bool:
        """Only while the room is on the vacuum's map."""
        return self._segment_id in self._manager.get_vacuum_segments()

    def _labels(self) -> dict[str, str]:
        """Return option label -> area id of the assignable areas."""
        return {name: area_id for area_id, name in self._manager.get_assignable_areas().items()}

    @property
    def options(self) -> list[str]:
        """Return "unassigned" and the area names."""
        options = [SEGMENT_UNASSIGNED, *self._labels()]
        current = self.current_option
        if current not in options:
            options.append(current)
        return options

    @property
    def current_option(self) -> str:
        """Return the area (or room) this segment is assigned to."""
        room = self._manager.get_segment_room(self._segment_id)
        if room is None:
            return SEGMENT_UNASSIGNED
        area_id = self._manager.get_room_area_id(room)
        return self._manager.get_assignable_areas().get(area_id or "", room)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose the segment id."""
        return {"segment_id": self._segment_id}

    async def async_select_option(self, option: str) -> None:
        """Assign the segment to an area, or unassign it."""
        if option == self.current_option:
            return
        area_id = None if option == SEGMENT_UNASSIGNED else self._labels().get(option)
        if option != SEGMENT_UNASSIGNED and area_id is None:
            raise ValueError(f"Unknown room {option}")
        await self._manager.async_assign_segment(self._segment_id, area_id)


class DefaultSelect(VacuumRoomSchedulerEntity, SelectEntity):
    """A choice for all rooms without their own settings."""

    def __init__(
        self,
        manager: VacuumRoomSchedulerManager,
        key: str,
        options: list[str],
        icon: str,
    ) -> None:
        """Initialize the select."""
        super().__init__(manager, f"default_{key}")
        self._key = key
        self._attr_options = options
        self._attr_icon = icon
        self._attr_translation_key = f"default_{key}"

    @property
    def current_option(self) -> str:
        """Return the setting."""
        return self._manager.get_default(self._key)

    async def async_select_option(self, option: str) -> None:
        """Change the setting."""
        await self._manager.async_set_default(self._key, option)
