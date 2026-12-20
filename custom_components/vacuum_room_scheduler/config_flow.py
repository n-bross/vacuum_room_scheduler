"""Config flow for Vacuum Room Scheduler."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.helpers import selector

from .const import (
    CONF_AREA_ID,
    CONF_MAX_DAYS,
    CONF_MEDIA_PLAYER_ENTITY_ID,
    CONF_MOP_INTERVAL_DAYS,
    CONF_NOTIFY_SERVICE,
    CONF_PROMPT_COOLDOWN_HOURS,
    CONF_PRESENCE_ENTITY_ID,
    CONF_ROOM_NAME,
    CONF_ROOMS,
    CONF_SEGMENT_ID,
    CONF_TTS_ENTITY_ID,
    CONF_TTS_SERVICE,
    CONF_VACUUM_ENTITY_ID,
    CONF_VACUUM_INTERVAL_DAYS,
    CONF_WINDOW_END,
    CONF_WINDOW_START,
    DEFAULT_MAX_DAYS,
    DEFAULT_MOP_INTERVAL_DAYS,
    DEFAULT_PROMPT_COOLDOWN_HOURS,
    DEFAULT_VACUUM_INTERVAL_DAYS,
    DEFAULT_WINDOW_END,
    DEFAULT_WINDOW_START,
    CONF_COMMAND_ROOMS,
    CONF_REPEATS,
    DATA_MANAGERS,
    DOMAIN,
    MAX_REPEATS,
    SUBENTRY_VOICE_COMMAND,
    TTS_SPEAK_SERVICE,
)
from .room_discovery import (
    discover_floor_area_names,
    discover_floor_area_options,
    discover_vacuum_segment_map,
    match_room_to_floor_area,
    filter_rooms_by_allowed_names,
)

_LOGGER = logging.getLogger(__name__)

ACTION_ADD_ROOM = "add_room"
ACTION_REMOVE_ROOM = "remove_room"
ACTION_DISCOVER_ROOMS = "discover_rooms"
ACTION_DONE = "done"
ACTION_FIELD = "action"
ACTION_REMOVE_FIELD = "room_to_remove"

# Room-map choices besides a real area id.
MAP_NO_AREA = ""
MAP_EXCLUDE = "__exclude__"


def _validate_base_input(user_input: dict[str, Any]) -> str | None:
    """Return an error key for invalid base settings, or None."""
    tts_service = user_input.get(CONF_TTS_SERVICE)
    if not _is_valid_tts_service(tts_service):
        return "invalid_tts_service"
    if tts_service == TTS_SPEAK_SERVICE and not user_input.get(CONF_TTS_ENTITY_ID):
        return "tts_entity_required"
    notify_service = str(user_input.get(CONF_NOTIFY_SERVICE) or "").strip()
    if notify_service and not valid_entity_id(notify_service):
        return "invalid_notify_service"
    return None


class _RoomStepsMixin:
    """Room add/remove/discover/map steps shared by config and options flows."""

    hass: HomeAssistant
    _base_data: dict[str, Any]
    _rooms: list[dict[str, Any]]
    _discovery_message: str
    _discovered_rooms: list[dict[str, Any]]
    _floor_area_options: dict[str, str]
    _room_map_index: int

    async def async_step_rooms_menu(self, user_input: dict[str, Any] | None = None):
        raise NotImplementedError

    def _start_room_mapping(self, discovered: list[dict[str, Any]], message: str):
        """Replace the room list with a fresh mapping pass over discovered rooms."""
        self._discovered_rooms = discovered
        self._rooms = []
        self._discovery_message = message
        self._floor_area_options = discover_floor_area_options(
            self.hass, self._base_data[CONF_VACUUM_ENTITY_ID]
        )
        self._room_map_index = 0

    async def async_step_room_add(self, user_input: dict[str, Any] | None = None):
        """Add one room and return to room menu."""
        errors: dict[str, str] = {}

        if user_input is not None:
            room_name = str(user_input.get(CONF_ROOM_NAME, "")).strip()
            segment_id = int(user_input[CONF_SEGMENT_ID])

            duplicate = any(
                room[CONF_ROOM_NAME].casefold() == room_name.casefold()
                for room in self._rooms
            )
            if not room_name:
                errors["base"] = "invalid_room_name"
            elif duplicate:
                errors["base"] = "duplicate_room"
            else:
                self._rooms.append(
                    {
                        CONF_ROOM_NAME: room_name,
                        CONF_SEGMENT_ID: segment_id,
                    }
                )
                return await self.async_step_rooms_menu()

        return self.async_show_form(
            step_id="room_add",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ROOM_NAME): selector.TextSelector(
                        selector.TextSelectorConfig()
                    ),
                    vol.Required(CONF_SEGMENT_ID): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1,
                            max=9999,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_room_remove(self, user_input: dict[str, Any] | None = None):
        """Remove one room and return to room menu."""
        if not self._rooms:
            return await self.async_step_rooms_menu()

        if user_input is not None:
            room_name = user_input[ACTION_REMOVE_FIELD]
            self._rooms = [
                room for room in self._rooms if room[CONF_ROOM_NAME] != room_name
            ]
            return await self.async_step_rooms_menu()

        return self.async_show_form(
            step_id="room_remove",
            data_schema=vol.Schema(
                {
                    vol.Required(ACTION_REMOVE_FIELD): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=room[CONF_ROOM_NAME],
                                    label=_format_room_summary(room),
                                )
                                for room in self._rooms
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_room_discover(self, user_input: dict[str, Any] | None = None):
        """Discover rooms from Home Assistant and map them to areas."""
        discovered, message = _discover_rooms_for_vacuum(
            self.hass, self._base_data[CONF_VACUUM_ENTITY_ID]
        )
        if not discovered:
            # Keep the current rooms (e.g. vacuum temporarily unavailable).
            self._discovery_message = message
            return await self.async_step_rooms_menu()

        self._start_room_mapping(discovered, message)
        return await self.async_step_room_map()

    async def async_step_room_map(self, user_input: dict[str, Any] | None = None):
        """Map discovered vacuum rooms to Home Assistant areas."""
        if self._room_map_index >= len(self._discovered_rooms):
            return await self.async_step_rooms_menu()

        errors: dict[str, str] = {}
        current_room = self._discovered_rooms[self._room_map_index]
        current_room_name = current_room[CONF_ROOM_NAME]

        if user_input is not None:
            selected = user_input.get(CONF_AREA_ID) or MAP_NO_AREA
            duplicate = selected not in (MAP_NO_AREA, MAP_EXCLUDE) and any(
                room.get(CONF_AREA_ID) == selected for room in self._rooms
            )
            if duplicate:
                errors["base"] = "duplicate_area_mapping"
            else:
                if selected != MAP_EXCLUDE:
                    room_entry = {
                        CONF_ROOM_NAME: current_room_name,
                        CONF_SEGMENT_ID: current_room[CONF_SEGMENT_ID],
                    }
                    if selected != MAP_NO_AREA:
                        room_entry[CONF_AREA_ID] = selected
                    self._rooms.append(room_entry)
                self._room_map_index += 1
                return await self.async_step_room_map()

        default_area_id = match_room_to_floor_area(
            self.hass, self._base_data[CONF_VACUUM_ENTITY_ID], current_room_name
        )
        area_options = [
            selector.SelectOptionDict(value=MAP_NO_AREA, label="Keep room without an area"),
            selector.SelectOptionDict(value=MAP_EXCLUDE, label="Exclude this room"),
        ]
        area_options.extend(
            selector.SelectOptionDict(value=area_id, label=label)
            for area_id, label in self._floor_area_options.items()
        )

        return self.async_show_form(
            step_id="room_map",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_AREA_ID, default=default_area_id or MAP_NO_AREA
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=area_options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "discovery_message": self._discovery_message or "",
                "room": f"{current_room_name} (segment {current_room[CONF_SEGMENT_ID]})",
                "room_index": str(self._room_map_index + 1),
                "room_total": str(len(self._discovered_rooms)),
            },
        )

    def _rooms_menu_form(self, done_label: str, errors: dict[str, str]):
        options = [
            selector.SelectOptionDict(value=ACTION_ADD_ROOM, label="Add room"),
            selector.SelectOptionDict(
                value=ACTION_DISCOVER_ROOMS,
                label="Discover rooms from Home Assistant",
            ),
            selector.SelectOptionDict(value=ACTION_DONE, label=done_label),
        ]
        if self._rooms:
            options.insert(
                1,
                selector.SelectOptionDict(value=ACTION_REMOVE_ROOM, label="Remove room"),
            )

        existing_rooms = ", ".join(_format_room_summary(room) for room in self._rooms)

        return self.async_show_form(
            step_id="rooms_menu",
            data_schema=vol.Schema(
                {
                    vol.Required(ACTION_FIELD): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={
                "rooms": existing_rooms or "No rooms configured yet.",
                "discovery_message": self._discovery_message or "",
            },
        )

    async def _async_handle_menu_action(self, action: str):
        """Dispatch add/remove/discover; return None for ACTION_DONE."""
        if action == ACTION_ADD_ROOM:
            return await self.async_step_room_add()
        if action == ACTION_REMOVE_ROOM:
            return await self.async_step_room_remove()
        if action == ACTION_DISCOVER_ROOMS:
            return await self.async_step_room_discover()
        return None


class VacuumRoomSchedulerConfigFlow(
    _RoomStepsMixin, config_entries.ConfigFlow, domain=DOMAIN
):
    """Handle a config flow for Vacuum Room Scheduler."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow."""
        self._base_data: dict[str, Any] = {}
        self._rooms: list[dict[str, Any]] = []
        self._discovery_message: str = ""
        self._discovered_rooms: list[dict[str, Any]] = []
        self._floor_area_options: dict[str, str] = {}
        self._room_map_index: int = 0

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return options flow handler."""
        return VacuumRoomSchedulerOptionsFlow(config_entry)

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: config_entries.ConfigEntry
    ) -> dict[str, type[config_entries.ConfigSubentryFlow]]:
        """Voice commands are added and changed as sub entries."""
        return {SUBENTRY_VOICE_COMMAND: VoiceCommandSubentryFlow}

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            error = _validate_base_input(user_input)
            if error:
                errors["base"] = error
            else:
                self._base_data = user_input
                unique_id = (
                    f"{user_input[CONF_VACUUM_ENTITY_ID]}"
                    f"::{user_input[CONF_PRESENCE_ENTITY_ID]}"
                )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                rooms, message = _discover_rooms_for_vacuum(
                    self.hass, user_input[CONF_VACUUM_ENTITY_ID]
                )
                self._start_room_mapping(rooms, message)
                return await self.async_step_room_map()

        return self.async_show_form(
            step_id="user",
            data_schema=_build_base_schema(self._base_data),
            errors=errors,
        )

    async def async_step_rooms_menu(self, user_input: dict[str, Any] | None = None):
        """Edit room list in a dynamic add/remove loop."""
        errors: dict[str, str] = {}

        if user_input is not None:
            result = await self._async_handle_menu_action(user_input[ACTION_FIELD])
            if result is not None:
                return result
            if self._rooms:
                return self.async_create_entry(
                    title="Vacuum Room Scheduler",
                    data={**self._base_data, CONF_ROOMS: self._rooms},
                )
            errors["base"] = "no_rooms"

        return self._rooms_menu_form("Finish setup", errors)


class VacuumRoomSchedulerOptionsFlow(_RoomStepsMixin, config_entries.OptionsFlow):
    """Handle options flow for Vacuum Room Scheduler."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry
        self._discovery_message: str = ""
        self._discovered_rooms: list[dict[str, Any]] = []
        self._floor_area_options: dict[str, str] = {}
        self._room_map_index: int = 0
        merged_data = {**config_entry.data, **config_entry.options}
        self._base_data = {
            CONF_VACUUM_ENTITY_ID: merged_data.get(CONF_VACUUM_ENTITY_ID, ""),
            CONF_PRESENCE_ENTITY_ID: merged_data.get(CONF_PRESENCE_ENTITY_ID, ""),
            CONF_TTS_SERVICE: merged_data.get(CONF_TTS_SERVICE, ""),
            CONF_TTS_ENTITY_ID: merged_data.get(CONF_TTS_ENTITY_ID, ""),
            CONF_NOTIFY_SERVICE: merged_data.get(CONF_NOTIFY_SERVICE, ""),
            CONF_MEDIA_PLAYER_ENTITY_ID: merged_data.get(CONF_MEDIA_PLAYER_ENTITY_ID, ""),
            CONF_MAX_DAYS: int(merged_data.get(CONF_MAX_DAYS, DEFAULT_MAX_DAYS)),
            CONF_VACUUM_INTERVAL_DAYS: int(
                merged_data.get(
                    CONF_VACUUM_INTERVAL_DAYS,
                    merged_data.get(CONF_MAX_DAYS, DEFAULT_VACUUM_INTERVAL_DAYS),
                )
            ),
            CONF_MOP_INTERVAL_DAYS: int(
                merged_data.get(
                    CONF_MOP_INTERVAL_DAYS,
                    merged_data.get(CONF_MAX_DAYS, DEFAULT_MOP_INTERVAL_DAYS),
                )
            ),
            CONF_PROMPT_COOLDOWN_HOURS: int(
                merged_data.get(
                    CONF_PROMPT_COOLDOWN_HOURS, DEFAULT_PROMPT_COOLDOWN_HOURS
                )
            ),
            CONF_WINDOW_START: merged_data.get(CONF_WINDOW_START, DEFAULT_WINDOW_START),
            CONF_WINDOW_END: merged_data.get(CONF_WINDOW_END, DEFAULT_WINDOW_END),
        }
        self._rooms: list[dict[str, Any]] = _normalize_rooms(merged_data.get(CONF_ROOMS, []))

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Manage the options."""
        return await self.async_step_user(user_input)

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Edit base integration settings."""
        errors: dict[str, str] = {}

        if user_input is not None:
            error = _validate_base_input(user_input)
            if error:
                errors["base"] = error
            else:
                previous_vacuum = self._base_data.get(CONF_VACUUM_ENTITY_ID)
                # A cleared optional field is absent; store it explicitly so it
                # overrides a value from the original entry data.
                self._base_data = {
                    CONF_TTS_ENTITY_ID: "",
                    CONF_NOTIFY_SERVICE: "",
                    **user_input,
                }
                vacuum_changed = (
                    self._base_data[CONF_VACUUM_ENTITY_ID] != previous_vacuum
                )
                if vacuum_changed or not self._rooms:
                    # Segment ids belong to one vacuum's map; rebuild them.
                    rooms, message = _discover_rooms_for_vacuum(
                        self.hass, self._base_data[CONF_VACUUM_ENTITY_ID]
                    )
                    self._start_room_mapping(rooms, message)
                    return await self.async_step_room_map()
                return await self.async_step_rooms_menu()

        return self.async_show_form(
            step_id="user",
            data_schema=_build_base_schema(self._base_data),
            errors=errors,
        )

    async def async_step_rooms_menu(self, user_input: dict[str, Any] | None = None):
        """Edit room list in options flow."""
        errors: dict[str, str] = {}

        if user_input is not None:
            result = await self._async_handle_menu_action(user_input[ACTION_FIELD])
            if result is not None:
                return result
            if self._rooms:
                return self.async_create_entry(
                    title="",
                    data={**self._base_data, CONF_ROOMS: self._rooms},
                )
            errors["base"] = "no_rooms"

        return self._rooms_menu_form("Save options", errors)


def _build_base_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Build schema for shared base settings."""
    return vol.Schema(
        {
            vol.Required(
                CONF_VACUUM_ENTITY_ID,
                default=defaults.get(CONF_VACUUM_ENTITY_ID, ""),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="vacuum")
            ),
            vol.Required(
                CONF_PRESENCE_ENTITY_ID,
                default=defaults.get(CONF_PRESENCE_ENTITY_ID, ""),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="binary_sensor")
            ),
            vol.Required(
                CONF_TTS_SERVICE,
                default=defaults.get(CONF_TTS_SERVICE, "tts.google_translate_say"),
            ): selector.TextSelector(selector.TextSelectorConfig()),
            vol.Optional(
                CONF_TTS_ENTITY_ID,
                description={"suggested_value": defaults.get(CONF_TTS_ENTITY_ID) or None},
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="tts")),
            vol.Required(
                CONF_MEDIA_PLAYER_ENTITY_ID,
                default=defaults.get(CONF_MEDIA_PLAYER_ENTITY_ID, ""),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="media_player")
            ),
            vol.Optional(
                CONF_NOTIFY_SERVICE,
                description={
                    "suggested_value": defaults.get(CONF_NOTIFY_SERVICE) or None
                },
            ): selector.TextSelector(selector.TextSelectorConfig()),
            vol.Required(
                CONF_VACUUM_INTERVAL_DAYS,
                default=int(
                    defaults.get(
                        CONF_VACUUM_INTERVAL_DAYS,
                        defaults.get(CONF_MAX_DAYS, DEFAULT_VACUUM_INTERVAL_DAYS),
                    )
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1,
                    max=365,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_MOP_INTERVAL_DAYS,
                default=int(
                    defaults.get(
                        CONF_MOP_INTERVAL_DAYS,
                        defaults.get(CONF_MAX_DAYS, DEFAULT_MOP_INTERVAL_DAYS),
                    )
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1,
                    max=365,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_PROMPT_COOLDOWN_HOURS,
                default=int(
                    defaults.get(
                        CONF_PROMPT_COOLDOWN_HOURS, DEFAULT_PROMPT_COOLDOWN_HOURS
                    )
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1,
                    max=168,
                    step=1,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_WINDOW_START,
                default=defaults.get(CONF_WINDOW_START, DEFAULT_WINDOW_START),
            ): selector.TimeSelector(selector.TimeSelectorConfig()),
            vol.Required(
                CONF_WINDOW_END,
                default=defaults.get(CONF_WINDOW_END, DEFAULT_WINDOW_END),
            ): selector.TimeSelector(selector.TimeSelectorConfig()),
        }
    )


def _normalize_rooms(raw_rooms: Any) -> list[dict[str, Any]]:
    """Normalize room config from config/option data."""
    rooms: list[dict[str, Any]] = []
    if not isinstance(raw_rooms, list):
        return rooms

    for room in raw_rooms:
        if not isinstance(room, dict):
            continue
        name = str(room.get(CONF_ROOM_NAME, "")).strip()
        segment = room.get(CONF_SEGMENT_ID)
        if not name:
            continue
        try:
            segment_id = int(segment)
        except (TypeError, ValueError):
            continue
        room_entry: dict[str, Any] = {
            CONF_ROOM_NAME: name,
            CONF_SEGMENT_ID: segment_id,
        }
        area_id = str(room.get(CONF_AREA_ID, "")).strip()
        if area_id:
            room_entry[CONF_AREA_ID] = area_id
        rooms.append(room_entry)

    return rooms


def _format_room_summary(room: dict[str, Any]) -> str:
    """Build a human-readable room summary."""
    room_name = str(room.get(CONF_ROOM_NAME, "")).strip() or "<unknown>"
    segment_id = room.get(CONF_SEGMENT_ID, "?")
    summary = f"{room_name} (segment {segment_id})"
    area_id = str(room.get(CONF_AREA_ID, "")).strip()
    if area_id:
        summary += f" -> area {area_id}"
    return summary


def _is_valid_tts_service(value: Any) -> bool:
    """Validate a full Home Assistant service id such as tts.speak."""
    return isinstance(value, str) and valid_entity_id(value)


def _discover_rooms_for_vacuum(
    hass: HomeAssistant, vacuum_entity_id: str
) -> tuple[list[dict[str, Any]], str]:
    """Discover room mapping from HA and return a human-readable status."""
    discovered_rooms = discover_vacuum_segment_map(hass, vacuum_entity_id)
    allowed_names, anchor_area_name = discover_floor_area_names(hass, vacuum_entity_id)

    _LOGGER.debug(
        "Discovery raw data for %s: segments=%s allowed_names=%s anchor_area=%s",
        vacuum_entity_id,
        discovered_rooms,
        sorted(allowed_names) if allowed_names else [],
        anchor_area_name,
    )

    # Name matches are only suggestions for the area-mapping step; every
    # segment is offered so users can map or exclude it explicitly.
    matched_rooms = (
        filter_rooms_by_allowed_names(discovered_rooms, allowed_names)
        if allowed_names
        else {}
    )

    rooms = [
        {CONF_ROOM_NAME: room_name, CONF_SEGMENT_ID: segment_id}
        for room_name, segment_id in sorted(discovered_rooms.items())
    ]

    if rooms:
        names = ", ".join(room[CONF_ROOM_NAME] for room in rooms)
        status = f"Found {len(rooms)} room(s) on the vacuum: {names}."
        if allowed_names:
            status += (
                f" {len(matched_rooms)} match an area on the same floor as "
                f"{anchor_area_name or 'the vacuum'}."
            )
    elif allowed_names:
        allowed_list = ", ".join(sorted(allowed_names))
        status = (
            "I found areas on the same floor, but the vacuum integration did not "
            f"expose any room segments. Same-floor areas are: {allowed_list}."
        )
    else:
        status = (
            "I could not discover any rooms. Make sure the vacuum entity exposes "
            "segment mappings and that the vacuum is assigned to an area."
        )

    _LOGGER.debug("Discovery status for %s: %s", vacuum_entity_id, status)

    return rooms, status


class VoiceCommandSubentryFlow(config_entries.ConfigSubentryFlow):
    """Add or change a voice command: a button that cleans some rooms (or all).

    The button carries the command's name, so in Apple Home and for Siri it is
    exactly what the user typed ("Küche sauber machen").
    """

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Add a voice command."""
        if user_input is not None:
            title, data = _voice_command(user_input)
            return self.async_create_entry(title=title, data=data)
        return self.async_show_form(step_id="user", data_schema=self._schema({}))

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None):
        """Change a voice command."""
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            title, data = _voice_command(user_input, subentry.data)
            return self.async_update_and_abort(
                self._get_entry(), subentry, title=title, data=data
            )
        defaults = {
            "name": subentry.title,
            CONF_COMMAND_ROOMS: list(subentry.data.get(CONF_COMMAND_ROOMS) or []),
            CONF_REPEATS: subentry.data.get(CONF_REPEATS, 1),
        }
        return self.async_show_form(step_id="reconfigure", data_schema=self._schema(defaults))

    def _schema(self, defaults: dict[str, Any]) -> vol.Schema:
        entry = self._get_entry()
        manager = self.hass.data.get(DOMAIN, {}).get(DATA_MANAGERS, {}).get(entry.entry_id)
        if manager is not None:
            rooms = sorted(manager.rooms)
        else:
            rooms = sorted(
                str(room.get(CONF_ROOM_NAME))
                for room in {**entry.data, **entry.options}.get(CONF_ROOMS, [])
                if isinstance(room, dict) and room.get(CONF_ROOM_NAME)
            )
        return vol.Schema(
            {
                vol.Required("name", default=defaults.get("name", vol.UNDEFINED)): str,
                vol.Optional(
                    CONF_COMMAND_ROOMS, default=defaults.get(CONF_COMMAND_ROOMS, [])
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=rooms, multiple=True)
                ),
                vol.Required(
                    CONF_REPEATS, default=defaults.get(CONF_REPEATS, 1)
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1, max=MAX_REPEATS, step=1, mode=selector.NumberSelectorMode.BOX
                    )
                ),
            }
        )


def _voice_command(
    user_input: dict[str, Any], old: Any = None
) -> tuple[str, dict[str, Any]]:
    """Title and data of a voice command from the form (no rooms = all rooms)."""
    data: dict[str, Any] = {
        CONF_COMMAND_ROOMS: list(user_input.get(CONF_COMMAND_ROOMS) or []),
        CONF_REPEATS: int(user_input.get(CONF_REPEATS) or 1),
    }
    if old and old.get("legacy_id"):
        data["legacy_id"] = old["legacy_id"]
    return str(user_input["name"]).strip(), data
