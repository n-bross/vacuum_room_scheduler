"""Buttons for Vacuum Room Scheduler."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import VacuumRoomSchedulerManager
from .const import (
    CONF_COMMAND_ROOMS,
    CONF_REPEATS,
    DATA_MANAGERS,
    DOMAIN,
    SUBENTRY_VOICE_COMMAND,
)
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
    async_add_entities([SyncRoomsButton(manager), SendHomeButton(manager, vacuum_name)])
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_VOICE_COMMAND:
            async_add_entities(
                [VoiceCommandButton(manager, subentry)],
                config_subentry_id=subentry.subentry_id,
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


# The send-home button carries a plain name of its own (no device prefix), so
# the Home app shows "Stauberling nach Hause", not the device name.
_NAMES = {"de": "{vacuum} nach Hause", "en": "Send {vacuum} home"}


class VoiceCommandButton(VacuumRoomSchedulerEntity, ButtonEntity):
    """A voice command the user set up: clean some rooms (or all) now.

    It has no device, so Home Assistant and HomeKit show exactly its name
    ("Küche sauber machen") and Siri can press it.
    """

    _attr_has_entity_name = False
    _attr_icon = "mdi:robot-vacuum"

    def __init__(self, manager: VacuumRoomSchedulerManager, subentry: ConfigSubentry) -> None:
        """Initialize the button."""
        data = subentry.data
        super().__init__(manager, data.get("legacy_id") or f"voice_{subentry.subentry_id}")
        self._attr_device_info = None
        self._attr_name = subentry.title
        self._rooms: list[str] = list(data.get(CONF_COMMAND_ROOMS) or [])
        self._repeats = int(data.get(CONF_REPEATS) or 1)
        self._attr_extra_state_attributes = {
            "rooms": self._rooms or "all",
            "repeats": self._repeats,
        }

    async def async_press(self) -> None:
        """Start cleaning."""
        await self._manager.async_clean_rooms_now(self._rooms, self._repeats)


class SendHomeButton(VacuumRoomSchedulerEntity, ButtonEntity):
    """Stop the vacuum and send it to its dock (also for HomeKit and Siri)."""

    _attr_has_entity_name = False
    _attr_icon = "mdi:home-import-outline"

    def __init__(self, manager: VacuumRoomSchedulerManager, vacuum_name: str) -> None:
        """Initialize the button."""
        super().__init__(manager, "send_home")
        self._attr_name = _NAMES[manager.text_language()].format(vacuum=vacuum_name)

    async def async_press(self) -> None:
        """Send the vacuum home."""
        await self._manager.async_send_home()
