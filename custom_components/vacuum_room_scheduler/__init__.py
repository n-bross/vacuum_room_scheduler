"""Vacuum Room Scheduler custom integration."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, time
import logging
import re
import secrets
from types import MappingProxyType
from typing import Any

from homeassistant.components import persistent_notification, vacuum
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_HOME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    Event,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
    valid_entity_id,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_time,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    ACTION_ALLOW_PREFIX,
    ACTION_DENY_PREFIX,
    ACTION_LATER_PREFIX,
    ACTION_TIME_PREFIX,
    ASK_LATER_HOURS,
    ASK_REPEAT_HOURS,
    DEFAULT_QUIET_END,
    DEFAULT_QUIET_START,
    DOOR_ASK_COOLDOWN_HOURS,
    DOOR_DEVICE_CLASSES,
    DOOR_WAIT_SECONDS,
    ATTR_ENTRY_ID,
    ATTR_MODE,
    ATTR_RESPONSE,
    ATTR_REPEATS,
    CONF_COMMAND_ROOMS,
    CONF_REPEATS,
    OPTION_VOICE_SEEDED,
    SUBENTRY_VOICE_COMMAND,
    ATTR_ROOM,
    MAX_REPEATS,
    CHECK_INTERVAL_MINUTES,
    CONF_AREA_ID,
    CONF_MEDIA_PLAYER_ENTITY_ID,
    CONF_MOP_INTERVAL_DAYS,
    CONF_NOTIFY_SERVICE,
    CONF_PROMPT_COOLDOWN_HOURS,
    CONF_PRESENCE_ENTITY_ID,
    CONF_ROOM_NAME,
    CONF_ROOMS,
    DEFAULT_ASK_AFTER_DAYS,
    CONF_SEGMENT_ID,
    CONF_TTS_ENTITY_ID,
    CONF_TTS_SERVICE,
    CONF_VACUUM_ENTITY_ID,
    CONF_VACUUM_INTERVAL_DAYS,
    CONF_WINDOW_END,
    CONF_WINDOW_START,
    DATA_MANAGERS,
    DATA_SERVICES_REGISTERED,
    DEFAULT_MOP_INTERVAL_DAYS,
    DEFAULT_PROMPT_COOLDOWN_HOURS,
    DEFAULT_VACUUM_INTERVAL_DAYS,
    DEFAULT_WINDOW_END,
    DEFAULT_WINDOW_START,
    DOMAIN,
    EVENT_NOTIFICATION_ACTION,
    EVENT_RESPONSE,
    FAILURE_NOTIFY_COOLDOWN_HOURS,
    MAX_RESPONSE_DELAY_DAYS,
    MAX_RESPONSE_DELAY_HOURS,
    PLATFORMS,
    ROBOT_CLEANING_MODE,
    ROOM_INTERVAL_MAX_DAYS,
    ROOM_INTERVAL_MIN_DAYS,
    ROOM_MODE_BOTH,
    ROOM_MODE_MOP,
    ROOM_MODE_OFF,
    ROOM_MODE_OPTIONS,
    REMINDER_MINUTES,
    SERVICE_CLEAN_ROOM,
    SERVICE_HANDLE_RESPONSE,
    START_CONFIRM_TIMEOUT_MINUTES,
    STORAGE_VERSION,
    TTS_SPEAK_SERVICE,
    VACATION_INTERVAL_FACTOR,
    VACATION_MIN_INTERVAL_DAYS,
    VACUUM_ACTIVITY_POLL_MINUTES,
    WHEN_HOME_ASK,
    WHEN_HOME_CLEAN,
    WHEN_HOME_OPTIONS,
)
from .room_discovery import (
    discover_floor_area_names,
    discover_floor_area_ids,
    discover_rooms_on_same_floor,
    discover_assignable_areas,
    discover_vacuum_segment_map,
    suggest_room_for_segment,
)

_LOGGER = logging.getLogger(__name__)

NOW_WORDS = {"jetzt", "now", "sofort", "immediately"}
HOURS_RE = re.compile(r"\bin\s*(\d+)\s*(stunden?|hours?|h)\b", re.IGNORECASE)
DAYS_RE = re.compile(r"\bin\s*(\d+)\s*(tagen?|tage?|days?|d)\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"\w+")
CLOCK_RE = re.compile(r"^\D*?(\d{1,2})(?:[:.](\d{2}))?\s*(?:uhr|h)?\s*$", re.IGNORECASE)

EVENT_RESPONSE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_RESPONSE): vol.Any(None, cv.string),
        vol.Optional(ATTR_ROOM): vol.Any(None, str),
        vol.Optional(ATTR_MODE): vol.Any(None, str),
    },
    extra=vol.ALLOW_EXTRA,
)

CLEAN_MODE_VACUUM = "vacuum"
CLEAN_MODE_MOP = "mop"
CLEAN_MODES = (CLEAN_MODE_VACUUM, CLEAN_MODE_MOP)

MODE_ALIASES = {
    CLEAN_MODE_VACUUM: CLEAN_MODE_VACUUM,
    "saugen": CLEAN_MODE_VACUUM,
    "saug": CLEAN_MODE_VACUUM,
    "vacuuming": CLEAN_MODE_VACUUM,
    CLEAN_MODE_MOP: CLEAN_MODE_MOP,
    "wischen": CLEAN_MODE_MOP,
    "wisch": CLEAN_MODE_MOP,
    "mopping": CLEAN_MODE_MOP,
}

MODE_SPEECH_LABELS = {
    CLEAN_MODE_VACUUM: "vacuuming",
    CLEAN_MODE_MOP: "mopping",
}

MODE_PAST_PARTICIPLES = {
    CLEAN_MODE_VACUUM: "vacuumed",
    CLEAN_MODE_MOP: "mopped",
}

# Results of a start attempt.
START_OK = "started"
START_BLOCKED_PRESENCE = "presence"
START_BLOCKED_WINDOW = "window"
DREAME_DOMAIN = "dreame_vacuum"
DREAME_CLEAN_SEGMENT = "vacuum_clean_segment"
START_BUSY = "busy"
START_FAILED = "failed"
START_BLOCKED_QUIET = "quiet"
START_BLOCKED_DOOR = "door"

VACUUM_STATE_ERROR = "error"

# Values of the status sensor.
STATUS_OFF = "off"
STATUS_CLEANING = "cleaning"
STATUS_IDLE = "idle"
STATUS_WAITING_PRESENCE = "waiting_presence"
STATUS_WAITING_WINDOW = "waiting_window"
STATUS_DUE = "due"
STATUS_WAITING_ANSWER = "waiting_answer"
STATUS_WILL_ASK = "will_ask"
STATUS_OPTIONS = [
    STATUS_WAITING_ANSWER,
    STATUS_WILL_ASK,
    STATUS_OFF,
    STATUS_CLEANING,
    STATUS_IDLE,
    STATUS_WAITING_PRESENCE,
    STATUS_WAITING_WINDOW,
    STATUS_DUE,
]

# Notification texts, picked by Home Assistant's configured language.
FAILURE_START = "start_failed"
FAILURE_NO_START = "did_not_start"
FAILURE_ERROR = "run_error"
FAILURE_WRONG_MODE = "wrong_mode"

MESSAGES = {
    "de": {
        "title": "Saugroboter: Reinigung hat nicht geklappt",
        "modes": {CLEAN_MODE_VACUUM: "Saugen", CLEAN_MODE_MOP: "Wischen"},
        FAILURE_START: "{room} ({mode}) konnte nicht gestartet werden: "
        "Der Saugroboter hat den Befehl nicht angenommen.",
        FAILURE_NO_START: "Der Saugroboter hat {room} ({mode}) nicht innerhalb "
        "von {minutes} Minuten angefangen.",
        FAILURE_ERROR: "Der Saugroboter hat die Reinigung von {room} ({mode}) "
        "mit einem Fehler beendet.",
        FAILURE_WRONG_MODE: "{room}: {mode} war angefordert, der Saugroboter hat "
        "aber {actual} gemacht. Nicht als erledigt gezählt.",
        "ask_title": "Saugroboter",
        "ask_message": "Fällig: {rooms}. Darf ich jetzt loslegen?",
        "ask_allow": "Ja, jetzt",
        "ask_later": "In {hours} Std.",
        "ask_time": "Andere Uhrzeit …",
        "ask_time_button": "Planen",
        "ask_time_placeholder": "z. B. 16:30",
        "ask_deny": "Nein",
        "ask_scheduled": "Okay, ich starte {rooms} um {time} Uhr.",
        "ask_bad_time": "„{text}“ verstehe ich nicht als Uhrzeit. Ich frage gleich nochmal.",
        "ask_blocked": "Ich kann {room} gerade nicht starten: {reason}.",
        "reasons": {
            START_BLOCKED_WINDOW: "außerhalb des Zeitfensters",
            START_BUSY: "der Saugroboter ist beschäftigt",
            START_BLOCKED_QUIET: "es ist Ruhezeit",
            START_BLOCKED_DOOR: "die Tür ist zu",
            START_BLOCKED_PRESENCE: "weil jemand zu Hause ist",
            START_FAILED: "der Saugroboter hat den Befehl nicht angenommen",
        },
        "door_ask": "Der Saugroboter möchte gleich putzen. Bitte öffne die Tür für {rooms}.",
        "done": {CLEAN_MODE_VACUUM: "gesaugt", CLEAN_MODE_MOP: "gewischt"},
        "say_not_understood": "Ich habe „{response}“ nicht verstanden. "
        "Sag „jetzt“, „in 2 Stunden“ oder „in 3 Tagen“.",
        "say_retry": "Okay, ich versuche es um {time} Uhr nochmal mit {room}.",
        "say_scheduled": "Okay, {room} ist für {time} Uhr geplant.",
        "say_prompt": "{room} wurde seit {days} Tagen nicht {done}. "
        "Sag „jetzt“, „in 2 Stunden“ oder „in 3 Tagen“.",
        "say_start_failed": "Ich konnte {rooms} nicht starten, {reason}. "
        "Ich versuche es um {time} Uhr nochmal.",
        "say_reminder": "Erinnerung: Um {time} Uhr putze ich {rooms}. Bitte räum den Weg frei.",
        "sync_title": "Saugroboter: Räume synchronisiert",
        "sync_map": "Karte des Saugroboters: {rooms}.",
        "sync_added": "Neu hinzugefügt: {rooms}.",
        "sync_nothing": "Keine neuen Räume gefunden.",
        "sync_missing": "Nicht in der Karte des Saugroboters, werden übersprungen: "
        "{rooms}. Lege sie in der App des Saugroboters an und synchronisiere "
        "nochmal, oder entferne sie in den Einstellungen.",
        "sync_no_map": "Der Saugroboter meldet keine Räume. Ist eine Karte gespeichert?",
    },
    "en": {
        "title": "Vacuum: cleaning did not work",
        "modes": {CLEAN_MODE_VACUUM: "vacuuming", CLEAN_MODE_MOP: "mopping"},
        FAILURE_START: "Could not start {room} ({mode}): "
        "the vacuum did not accept the command.",
        FAILURE_NO_START: "The vacuum did not start {room} ({mode}) within "
        "{minutes} minutes.",
        FAILURE_ERROR: "The vacuum ended the {room} ({mode}) run with an error.",
        FAILURE_WRONG_MODE: "{room}: {mode} was requested, but the vacuum did "
        "{actual}. Not counted as done.",
        "ask_title": "Vacuum",
        "ask_message": "Due: {rooms}. May I start now?",
        "ask_allow": "Yes, now",
        "ask_later": "In {hours} h",
        "ask_time": "Other time …",
        "ask_time_button": "Schedule",
        "ask_time_placeholder": "e.g. 16:30",
        "ask_deny": "No",
        "ask_scheduled": "Okay, I will start {rooms} at {time}.",
        "ask_bad_time": "I cannot read \"{text}\" as a time. I will ask again.",
        "ask_blocked": "I cannot start {room} right now: {reason}.",
        "reasons": {
            START_BLOCKED_WINDOW: "outside the cleaning time window",
            START_BUSY: "the vacuum is busy",
            START_BLOCKED_QUIET: "it is quiet time",
            START_BLOCKED_DOOR: "the door is closed",
            START_BLOCKED_PRESENCE: "someone is home",
            START_FAILED: "the vacuum did not accept the command",
        },
        "door_ask": "The vacuum wants to clean soon. Please open the door for {rooms}.",
        "done": {CLEAN_MODE_VACUUM: "vacuumed", CLEAN_MODE_MOP: "mopped"},
        "say_not_understood": "I could not understand '{response}'. "
        "Please say 'jetzt', 'in 2 Stunden', or 'in 3 Tagen'.",
        "say_retry": "Okay, I will retry {room} at {time}.",
        "say_scheduled": "Okay, I scheduled {room} for {time}.",
        "say_prompt": "Room {room} has not been {done} for {days} days. "
        "Say 'jetzt' for now, 'in 2 Stunden', or 'in 3 Tagen'.",
        "say_start_failed": "I could not start {rooms}: {reason}. I will retry at {time}.",
        "say_reminder": "Reminder: {rooms} is scheduled for cleaning at {time}. "
        "Please clear the path.",
        "sync_title": "Vacuum: rooms synchronized",
        "sync_map": "Vacuum map: {rooms}.",
        "sync_added": "Added: {rooms}.",
        "sync_nothing": "No new rooms found.",
        "sync_missing": "Not on the vacuum map, skipped: {rooms}. Create them in "
        "the vacuum app and synchronize again, or remove them in the settings.",
        "sync_no_map": "The vacuum reports no rooms. Is a map saved?",
    },
}


@dataclass(frozen=True)
class PendingStart:
    """A start request the vacuum accepted but has not finished yet."""

    room: str
    mode: str
    requested_at: datetime
    # Further rooms cleaned in the same run (voice commands with several rooms).
    others: tuple[str, ...] = ()


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Vacuum Room Scheduler integration."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(DATA_MANAGERS, {})

    if not hass.data[DOMAIN].get(DATA_SERVICES_REGISTERED):
        _register_services(hass)
        _register_clean_room_service(hass)
        hass.data[DOMAIN][DATA_SERVICES_REGISTERED] = True

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Vacuum Room Scheduler from a config entry."""
    _remove_retired_entities(hass, entry)
    manager = VacuumRoomSchedulerManager(hass, entry)
    await manager.async_start()

    hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id] = manager
    _seed_voice_commands(hass, entry, manager)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


_SEED_NAMES = {
    "de": ("{room} sauber machen", "Alles sauber machen"),
    "en": ("Clean {room}", "Clean everything"),
}


def _seed_voice_commands(
    hass: HomeAssistant, entry: ConfigEntry, manager: VacuumRoomSchedulerManager
) -> None:
    """Once: one voice command per room plus one for every room.

    Takes over the room buttons of earlier versions (same entity, same name).
    """
    if entry.options.get(OPTION_VOICE_SEEDED):
        return
    registry = er.async_get(hass)
    language = _text_language(hass)
    commands: list[tuple[str, list[str], str | None]] = []
    for room in manager.rooms:
        legacy_id = f"{room}_clean_now"
        name = _SEED_NAMES[language][0].format(room=room)
        entity_id = registry.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_{legacy_id}")
        if entity_id and (old := registry.async_get(entity_id)):
            name = old.name or old.original_name or name
            if name.endswith(" sauber machen"):
                language = "de"
            # The name now lives in the command; no device prefix any more.
            registry.async_update_entity(entity_id, name=None, device_id=None)
        commands.append((name, [room], legacy_id))
    commands.append((_SEED_NAMES[language][1], [], None))
    for name, rooms, legacy_id in commands:
        data: dict[str, Any] = {CONF_COMMAND_ROOMS: rooms, CONF_REPEATS: 1}
        if legacy_id:
            data["legacy_id"] = legacy_id
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType(data),
                subentry_type=SUBENTRY_VOICE_COMMAND,
                title=name,
                unique_id=None,
            ),
        )
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, OPTION_VOICE_SEEDED: True}
    )


def _remove_retired_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop entities of earlier versions (per-mode interval selects)."""
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.unique_id.endswith(("_vacuum_interval", "_mop_interval")) or (
            entity.unique_id == f"{entry.entry_id}_ask_after_days"
        ):
            registry.async_remove(entity.entity_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False

    manager: VacuumRoomSchedulerManager | None = hass.data[DOMAIN][DATA_MANAGERS].pop(
        entry.entry_id, None
    )
    if manager is not None:
        await manager.async_stop()

    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry after updates."""
    await hass.config_entries.async_reload(entry.entry_id)


def _register_services(hass: HomeAssistant) -> None:
    """Register domain services."""

    async def _async_handle_response(call: ServiceCall) -> None:
        response = call.data[ATTR_RESPONSE]
        room = call.data.get(ATTR_ROOM)
        mode = call.data.get(ATTR_MODE)
        entry_id = call.data.get(ATTR_ENTRY_ID)

        managers = _select_managers(hass, entry_id)
        if not managers:
            raise HomeAssistantError("No matching Vacuum Room Scheduler entry found")

        for manager in managers:
            await manager.async_handle_response(response=response, room=room, mode=mode)

    hass.services.async_register(
        DOMAIN,
        SERVICE_HANDLE_RESPONSE,
        _async_handle_response,
        schema=vol.Schema(
            {
                vol.Required(ATTR_RESPONSE): cv.string,
                vol.Optional(ATTR_ROOM): cv.string,
                vol.Optional(ATTR_MODE): cv.string,
                vol.Optional(ATTR_ENTRY_ID): cv.string,
            }
        ),
    )


def _register_clean_room_service(hass: HomeAssistant) -> None:
    """Register clean_room: clean one room now (for voice assistants, buttons)."""

    async def _async_clean_room(call: ServiceCall) -> None:
        room = call.data[ATTR_ROOM]
        managers = [
            manager
            for manager in _select_managers(hass, call.data.get(ATTR_ENTRY_ID))
            if manager._resolve_room_name(room) is not None
        ]
        if not managers:
            raise HomeAssistantError(f"Unknown room {room}")
        await managers[0].async_clean_room_now(room, call.data[ATTR_REPEATS])

    hass.services.async_register(
        DOMAIN,
        SERVICE_CLEAN_ROOM,
        _async_clean_room,
        schema=vol.Schema(
            {
                vol.Required(ATTR_ROOM): cv.string,
                vol.Optional(ATTR_REPEATS, default=1): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=MAX_REPEATS)
                ),
                vol.Optional(ATTR_ENTRY_ID): cv.string,
            }
        ),
    )


def _select_managers(
    hass: HomeAssistant, entry_id: str | None
) -> list["VacuumRoomSchedulerManager"]:
    managers: dict[str, VacuumRoomSchedulerManager] = hass.data[DOMAIN][DATA_MANAGERS]

    if entry_id:
        manager = managers.get(entry_id)
        return [manager] if manager is not None else []

    return list(managers.values())


class VacuumRoomSchedulerManager:
    """Runtime manager for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize runtime state."""
        self.hass = hass
        self.entry = entry
        self.config = {**entry.data, **entry.options}

        self.vacuum_entity_id: str = self.config[CONF_VACUUM_ENTITY_ID]
        self.presence_entity_id: str = self.config[CONF_PRESENCE_ENTITY_ID]
        self.tts_service: str = self.config[CONF_TTS_SERVICE]
        self.media_player_entity_id: str = self.config[CONF_MEDIA_PLAYER_ENTITY_ID]
        self.tts_entity_id: str = str(self.config.get(CONF_TTS_ENTITY_ID) or "").strip()
        self.notify_service: str = str(self.config.get(CONF_NOTIFY_SERVICE) or "").strip()
        self.vacuum_interval_days: int = int(
            self.config.get(
                CONF_VACUUM_INTERVAL_DAYS,
                DEFAULT_VACUUM_INTERVAL_DAYS,
            )
        )
        self.mop_interval_days: int = int(
            self.config.get(
                CONF_MOP_INTERVAL_DAYS,
                DEFAULT_MOP_INTERVAL_DAYS,
            )
        )
        self.prompt_cooldown_hours: int = int(
            self.config.get(
                CONF_PROMPT_COOLDOWN_HOURS, DEFAULT_PROMPT_COOLDOWN_HOURS
            )
        )

        self.window_start: time = _parse_time(
            self.config.get(CONF_WINDOW_START), DEFAULT_WINDOW_START
        )
        self.window_end: time = _parse_time(
            self.config.get(CONF_WINDOW_END), DEFAULT_WINDOW_END
        )
        self.quiet_start: time = _parse_time(None, DEFAULT_QUIET_START)
        self.quiet_end: time = _parse_time(None, DEFAULT_QUIET_END)

        self._configured_rooms: dict[str, int] = _normalize_rooms(
            self.config.get(CONF_ROOMS, [])
        )
        self._configured_room_area_ids: dict[str, str] = _normalize_room_area_ids(
            self.config.get(CONF_ROOMS, [])
        )
        self.rooms: dict[str, int] = {}

        self.store = Store[dict[str, Any]](
            hass,
            STORAGE_VERSION,
            f"{DOMAIN}_{entry.entry_id}",
        )

        self._last_cleaned: dict[str, str] = {}
        self._last_prompted: dict[str, str] = {}
        self._last_attempted: dict[str, str] = {}
        self._scheduled: dict[str, str] = {}
        # Runtime controls, changed from the switch/select entities.
        self.automation_enabled: bool = True
        self.vacation_mode: bool = False
        # Days a due "ask" room waits for an empty home before the phone asks:
        # per room, else the default (the old global setting, if any).
        self.ask_after_days: int = DEFAULT_ASK_AFTER_DAYS
        self._room_ask_after_days: dict[str, int] = {}
        # Settings for every room; a room in _room_custom uses its own values.
        self._defaults: dict[str, Any] = {
            "interval": _clamp_interval(self.vacuum_interval_days),
            "mode": ROOM_MODE_BOTH,
            "when_home": WHEN_HOME_ASK,
            "ask_after": DEFAULT_ASK_AFTER_DAYS,
        }
        self._room_custom: set[str] = set()
        # Weekdays (0 = Monday) without automatic cleaning.
        self.quiet_days: set[int] = set()
        # task key -> when a never-cleaned task was first seen due.
        self._due_since: dict[str, str] = {}
        # room -> one of WHEN_HOME_OPTIONS (absent means WHEN_HOME_ASK).
        self._room_when_home: dict[str, str] = {}
        # room -> door sensor; a closed door makes the room unreachable.
        self._room_doors: dict[str, str] = {}
        # room -> when the speaker last asked to open its door.
        self._door_asked: dict[str, datetime] = {}
        # A start waits for doors to open (reserves the vacuum meanwhile).
        self._door_waiting: bool = False
        self._door_unsubs: list[Callable[[], None]] = []
        # Rooms of a run cut short by the quiet hours that must not count.
        self._aborted_rooms: set[str] | None = None
        self._unsub_quiet: Callable[[], None] | None = None
        # Open phone questions: token -> {"tasks": [task keys], "at": asked iso}.
        self._asks: dict[str, dict[str, Any]] = {}
        # room -> interval in days (absent: global interval from the options).
        self._room_interval_days: dict[str, int] = {}
        # room -> one of ROOM_MODE_OPTIONS (absent means ROOM_MODE_BOTH).
        self._room_modes: dict[str, str] = {}
        self._last_failure: dict[str, str] | None = None
        self._failure_notified: dict[str, datetime] = {}
        self._state_listeners: list[Callable[[], None]] = []

        self._scheduled_unsubs: dict[str, list[Callable[[], None]]] = {}
        self._unsub_listeners: list[Callable[[], None]] = []
        # Room/mode pairs and modes observed during the current vacuum run.
        self._vacuum_active_room_modes: set[tuple[str, str]] = set()
        self._vacuum_run_modes: set[str] = set()
        self._vacuum_was_active: bool = False
        self._vacuum_last_seen_signature: (
            tuple[bool, tuple[int, ...], tuple[str, ...]] | None
        ) = None
        # Start request in flight (service call awaiting) or accepted but unfinished.
        self._start_in_flight: bool = False
        self._pending_start: PendingStart | None = None
        # Manual room groups waiting for the current run to end; the robot's
        # cleaning mode is set per run, so rooms of different modes run apart.
        self._manual_queue: list[tuple[tuple[str, ...], str, int]] = []
        self._unsub_pending_timeout: Callable[[], None] | None = None

    async def async_start(self) -> None:
        """Load state and start runtime listeners."""
        self._refresh_rooms()
        await self._async_load_state()

        for task_key, when_str in list(self._scheduled.items()):
            target = _target_from_task_key(task_key, self.rooms)
            when = _parse_datetime(when_str)
            if target is None or when is None:
                self._scheduled.pop(task_key, None)
                continue

            room, mode = target
            if when <= dt_util.now():
                self.hass.async_create_task(
                    self._async_handle_scheduled_start(room, mode, when_str)
                )
                continue

            self._set_scheduled_callbacks(room, mode, when)

        self._unsub_listeners.append(
            async_track_time_interval(
                self.hass,
                self._async_periodic_check,
                timedelta(minutes=CHECK_INTERVAL_MINUTES),
            )
        )

        self._unsub_listeners.append(
            self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._async_state_changed_listener)
        )
        self._unsub_listeners.append(
            async_track_time_interval(
                self.hass,
                self._async_poll_vacuum_activity,
                timedelta(minutes=VACUUM_ACTIVITY_POLL_MINUTES),
            )
        )
        self._unsub_listeners.append(
            self.hass.bus.async_listen(EVENT_RESPONSE, self._async_custom_response_listener)
        )
        self._unsub_listeners.append(
            self.hass.bus.async_listen(
                EVENT_NOTIFICATION_ACTION, self._async_notification_action_listener
            )
        )

        await self._async_save_state()

        self._track_quiet_start()

        @callback
        def _async_first_check(_hass: HomeAssistant) -> None:
            self.hass.async_create_task(self._async_sync_robot_dnd())
            self.hass.async_create_task(self._async_periodic_check())

        # Wait for Home Assistant to finish starting: notify services such as
        # mobile_app are registered late, and the vacuum may not report yet.
        self._unsub_listeners.append(async_at_started(self.hass, _async_first_check))

        _LOGGER.debug("Started Vacuum Room Scheduler for entry %s", self.entry.entry_id)

    def _refresh_rooms(self) -> None:
        """Build effective room set from config or HA discovery, filtered by floor."""
        floor_room_names, anchor_area_name = discover_floor_area_names(
            self.hass, self.vacuum_entity_id
        )
        floor_area_ids, _ = discover_floor_area_ids(self.hass, self.vacuum_entity_id)

        if self._configured_rooms:
            if floor_room_names or floor_area_ids:
                self.rooms = {
                    room_name: segment_id
                    for room_name, segment_id in self._configured_rooms.items()
                    if _room_is_on_vacuum_floor(
                        room_name,
                        self._configured_room_area_ids.get(room_name),
                        floor_room_names,
                        floor_area_ids,
                    )
                }
            else:
                self.rooms = dict(self._configured_rooms)

            if not self.rooms:
                _LOGGER.warning(
                    "No configured rooms matched the vacuum floor for entry %s "
                    "(vacuum area: %s).",
                    self.entry.entry_id,
                    anchor_area_name or "unknown",
                )
            return

        discovered_rooms, _ = discover_rooms_on_same_floor(
            self.hass, self.vacuum_entity_id
        )
        self.rooms = discovered_rooms

        if self.rooms:
            _LOGGER.info(
                "Auto-discovered %s rooms for entry %s: %s",
                len(self.rooms),
                self.entry.entry_id,
                ", ".join(sorted(self.rooms)),
            )
        else:
            _LOGGER.warning(
                "No rooms discovered from Home Assistant/vacuum for entry %s",
                self.entry.entry_id,
            )

    async def async_stop(self) -> None:
        """Stop runtime listeners and scheduled callbacks."""
        for unsub in self._unsub_listeners:
            unsub()
        self._unsub_listeners.clear()

        for unsubs in self._scheduled_unsubs.values():
            for unsub in unsubs:
                unsub()
        self._scheduled_unsubs.clear()
        self._cancel_pending_timeout()
        if self._unsub_quiet is not None:
            self._unsub_quiet()
            self._unsub_quiet = None
        self._cancel_door_wait()

        await self._async_save_state()

        _LOGGER.debug("Stopped Vacuum Room Scheduler for entry %s", self.entry.entry_id)

    async def async_handle_response(
        self,
        response: str,
        room: str | None = None,
        mode: str | None = None,
    ) -> None:
        """Handle response text from service call, input_select, or intent event."""
        explicit_mode = _normalize_clean_mode(mode) if mode is not None else None
        if mode is not None and explicit_mode is None:
            _LOGGER.warning("Unsupported mode '%s' in response handler", mode)
            return

        requested_mode = explicit_mode or _parse_mode_from_text(response)
        target = self._resolve_target(room=room, mode=requested_mode)
        if target is None:
            _LOGGER.warning(
                "No target resolved for response '%s' in entry %s",
                response,
                self.entry.entry_id,
            )
            return

        target_room, target_mode = target
        decision = _parse_response_text(response)
        if decision is None:
            _LOGGER.warning("Could not parse response '%s'", response)
            await self._async_say("say_not_understood", response=response)
            return

        if decision == "now":
            _LOGGER.info(
                "Response for room %s (%s): clean now", target_room, target_mode
            )
            result = await self._async_start_room_clean(
                room=target_room,
                mode=target_mode,
                reason="voice_now",
            )
            if result == START_FAILED:
                await self._async_report_failure(FAILURE_START, target_room, target_mode)
            if result != START_OK:
                # Keep intent intact by scheduling a near-term retry.
                retry_at = dt_util.now() + timedelta(minutes=10)
                await self._async_schedule_room(target_room, target_mode, retry_at)
                await self._async_say(
                    "say_retry", room=target_room, time=self.get_scheduled(target_room, target_mode)
                )
            return

        schedule_at = dt_util.now() + decision
        await self._async_schedule_room(target_room, target_mode, schedule_at)
        await self._async_say(
            "say_scheduled", room=target_room, time=self.get_scheduled(target_room, target_mode)
        )

    async def _async_load_state(self) -> None:
        """Load persistent scheduler state."""
        data = await self.store.async_load() or {}

        self._last_cleaned = _normalize_task_state(
            data.get("last_cleaned_by_mode", {}), self.rooms
        )
        legacy_last_cleaned = data.get("last_cleaned", {})
        if isinstance(legacy_last_cleaned, dict):
            for room, value in legacy_last_cleaned.items():
                if room not in self.rooms or not isinstance(value, str):
                    continue
                for mode in CLEAN_MODES:
                    self._last_cleaned.setdefault(_task_key(room, mode), value)

        self._last_prompted = _normalize_task_state(
            data.get("last_prompted_by_mode", {}), self.rooms
        )
        legacy_last_prompted = data.get("last_prompted", {})
        if isinstance(legacy_last_prompted, dict):
            for room, value in legacy_last_prompted.items():
                if room not in self.rooms or not isinstance(value, str):
                    continue
                self._last_prompted.setdefault(
                    _task_key(room, CLEAN_MODE_VACUUM), value
                )

        self._last_attempted = _normalize_task_state(
            data.get("last_attempted_by_mode", {}), self.rooms
        )

        self._scheduled = _normalize_task_state(
            data.get("scheduled_by_mode", {}), self.rooms
        )
        raw_days = data.get("room_interval_days", {})
        if isinstance(raw_days, dict):
            for room, days in raw_days.items():
                if room in self.rooms and isinstance(days, int):
                    self._room_interval_days[room] = _clamp_interval(days)
        raw_modes = data.get("room_modes", {})
        if isinstance(raw_modes, dict):
            self._room_modes = {
                room: mode
                for room, mode in raw_modes.items()
                if room in self.rooms and mode in ROOM_MODE_OPTIONS
            }
        if "room_interval_days" not in data:
            self._migrate_room_intervals(data.get("room_intervals", {}))
        self.automation_enabled = bool(data.get("automation_enabled", True))
        self.vacation_mode = bool(data.get("vacation_mode", False))
        try:
            self.ask_after_days = int(data.get("ask_after_days", DEFAULT_ASK_AFTER_DAYS))
        except (TypeError, ValueError):
            self.ask_after_days = DEFAULT_ASK_AFTER_DAYS
        raw_room_ask = data.get("room_ask_after_days", {})
        if isinstance(raw_room_ask, dict):
            for room, days in raw_room_ask.items():
                try:
                    self._room_ask_after_days[str(room)] = max(0, int(days))
                except (TypeError, ValueError):
                    continue
        raw_due_since = data.get("due_since", {})
        if isinstance(raw_due_since, dict):
            self._due_since = {str(k): str(v) for k, v in raw_due_since.items()}
        raw_when_home = data.get("room_when_home", {})
        if isinstance(raw_when_home, dict):
            self._room_when_home = {
                room: option
                for room, option in raw_when_home.items()
                if room in self.rooms
                and option in WHEN_HOME_OPTIONS
            }
        raw_quiet = data.get("quiet_days", [])
        if isinstance(raw_quiet, list):
            self.quiet_days = {day for day in raw_quiet if day in range(7)}
        if isinstance(data.get("defaults"), dict):
            self._load_defaults(data["defaults"], data.get("room_custom", []))
        else:
            self._migrate_to_defaults()
        raw_doors = data.get("room_doors", {})
        if isinstance(raw_doors, dict):
            self._room_doors = {
                str(room): str(door) for room, door in raw_doors.items() if door
            }
        raw_quiet_hours = data.get("quiet_hours")
        if isinstance(raw_quiet_hours, list) and len(raw_quiet_hours) == 2:
            self.quiet_start = _parse_time(raw_quiet_hours[0], DEFAULT_QUIET_START)
            self.quiet_end = _parse_time(raw_quiet_hours[1], DEFAULT_QUIET_END)
        raw_asks = data.get("asks", {})
        if isinstance(raw_asks, dict):
            for token, ask in raw_asks.items():
                # Older versions stored one task key per question and no time:
                # such a question counts as expired and is asked again.
                if not isinstance(ask, dict):
                    ask = {"tasks": [ask], "at": None}
                tasks = [
                    key
                    for key in ask.get("tasks") or []
                    if _target_from_task_key(key, self.rooms) is not None
                ]
                if isinstance(token, str) and tasks:
                    self._asks[token] = {"tasks": tasks, "at": ask.get("at")}
        last_failure = data.get("last_failure")
        if isinstance(last_failure, dict):
            self._last_failure = {
                key: str(value)
                for key, value in last_failure.items()
                if key in ("message", "time")
            }
        legacy_scheduled = data.get("scheduled", {})
        if isinstance(legacy_scheduled, dict):
            for room, value in legacy_scheduled.items():
                if room not in self.rooms or not isinstance(value, str):
                    continue
                self._scheduled.setdefault(_task_key(room, CLEAN_MODE_VACUUM), value)

    async def _async_save_state(self) -> None:
        """Persist scheduler state."""
        await self.store.async_save(
            {
                "last_cleaned_by_mode": self._last_cleaned,
                "last_prompted_by_mode": self._last_prompted,
                "last_attempted_by_mode": self._last_attempted,
                "scheduled_by_mode": self._scheduled,
                "room_interval_days": self._room_interval_days,
                "room_modes": self._room_modes,
                "automation_enabled": self.automation_enabled,
                "vacation_mode": self.vacation_mode,
                "ask_after_days": self.ask_after_days,
                "room_ask_after_days": self._room_ask_after_days,
                "defaults": self._defaults,
                "room_custom": sorted(self._room_custom),
                "quiet_days": sorted(self.quiet_days),
                "due_since": self._due_since,
                "room_when_home": self._room_when_home,
                "asks": self._asks,
                "room_doors": self._room_doors,
                "quiet_hours": [self.quiet_start.isoformat(), self.quiet_end.isoformat()],
                "last_failure": self._last_failure,
            }
        )
        self._notify_state_listeners()

    def register_state_listener(self, callback_fn: Callable[[], None]) -> Callable[[], None]:
        """Register a callback for sensor updates."""
        self._state_listeners.append(callback_fn)

        def _remove() -> None:
            if callback_fn in self._state_listeners:
                self._state_listeners.remove(callback_fn)

        return _remove

    def get_last_cleaned(self, room: str, mode: str) -> datetime | None:
        """Return the last cleaned timestamp for a room/mode pair."""
        return _parse_datetime(self._last_cleaned.get(_task_key(room, mode)))

    def get_last_prompted(self, room: str, mode: str) -> datetime | None:
        """Return the last prompted timestamp for a room/mode pair."""
        return _parse_datetime(self._last_prompted.get(_task_key(room, mode)))

    def get_scheduled(self, room: str, mode: str) -> datetime | None:
        """Return the scheduled timestamp for a room/mode pair."""
        return _parse_datetime(self._scheduled.get(_task_key(room, mode)))

    def get_room_segment_id(self, room: str) -> int | None:
        """Return configured segment id for a room."""
        return self.rooms.get(room)

    def get_room_area_id(self, room: str) -> str | None:
        """Return configured area id for a room."""
        return self._configured_room_area_ids.get(room)

    def get_interval_days(self, room: str, mode: str) -> int | None:
        """Return the effective interval in days, or None if never cleaned."""
        return self._effective_interval_days(room, mode)

    def _own(self, room: str, values: dict[str, Any], key: str) -> Any:
        """Return a room's own value if it has its own settings, else the default."""
        if room in self._room_custom and room in values:
            return values[room]
        return self._defaults[key]

    def room_has_own_settings(self, room: str) -> bool:
        """Return True if the room does not follow the settings for all rooms."""
        return room in self._room_custom

    async def async_set_room_own_settings(self, room: str, enabled: bool) -> None:
        """Let a room use its own settings (starting from the current ones) or the defaults."""
        if enabled:
            self._make_room_custom(room)
        else:
            self._room_custom.discard(room)
        await self._async_save_state()

    def _make_room_custom(self, room: str) -> None:
        """Give a room its own settings, starting from what is in force now."""
        if room in self._room_custom:
            return
        self._room_interval_days[room] = self.get_room_interval_days(room)
        self._room_modes[room] = self.get_room_mode(room)
        self._room_when_home[room] = self.get_room_when_home_option(room)
        self._room_ask_after_days[room] = self.get_room_ask_after_days(room)
        self._room_custom.add(room)

    def get_default(self, key: str) -> Any:
        """Return a setting for all rooms (interval, mode, when_home, ask_after)."""
        return self._defaults[key]

    async def async_set_default(self, key: str, value: Any) -> None:
        """Change a setting for all rooms that have no own settings."""
        if key == "interval":
            value = _clamp_interval(int(value))
        elif key == "ask_after":
            value = max(0, int(value))
        elif key == "mode" and value not in ROOM_MODE_OPTIONS:
            raise HomeAssistantError(f"Unsupported option: {value}")
        elif key == "when_home" and value not in WHEN_HOME_OPTIONS:
            raise HomeAssistantError(f"Unsupported option: {value}")
        self._defaults[key] = value
        await self._async_save_state()
        self.hass.async_create_task(self._async_periodic_check())

    async def async_set_window(self, key: str, value: time) -> None:
        """Change when automatic cleaning may start (key: start or end)."""
        option = CONF_WINDOW_START if key == "start" else CONF_WINDOW_END
        # Stored in the options (also editable in the setup dialog); reloads.
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                option: value.replace(second=0, microsecond=0).isoformat(),
            },
        )

    async def async_set_quiet_hours(self, key: str, value: time) -> None:
        """Change when the quiet hours begin or end (key: start or end)."""
        value = value.replace(second=0, microsecond=0)
        if key == "start":
            self.quiet_start = value
        else:
            self.quiet_end = value
        self._track_quiet_start()
        await self._async_save_state()
        await self._async_sync_robot_dnd()

    def _is_quiet_time(self, when: datetime) -> bool:
        """Return True during the quiet hours (nothing may run)."""
        now_time = dt_util.as_local(when).time().replace(second=0, microsecond=0)
        start, end = self.quiet_start, self.quiet_end
        if start == end:
            return False
        if start < end:
            return start <= now_time < end
        return now_time >= start or now_time < end

    def _after_quiet(self, when: datetime) -> datetime:
        """Return when, or the end of the quiet hours it falls into."""
        if not self._is_quiet_time(when):
            return when
        local = dt_util.as_local(when)
        end = local.replace(
            hour=self.quiet_end.hour, minute=self.quiet_end.minute, second=0, microsecond=0
        )
        return end if end > local else end + timedelta(days=1)

    def _track_quiet_start(self) -> None:
        """(Re)arrange the callback at the start of the quiet hours."""
        if self._unsub_quiet is not None:
            self._unsub_quiet()
        self._unsub_quiet = async_track_time_change(
            self.hass,
            self._async_quiet_started,
            hour=self.quiet_start.hour,
            minute=self.quiet_start.minute,
            second=0,
        )

    @callback
    def _async_quiet_started(self, _now: datetime) -> None:
        """Send a run that is still going home when the quiet hours begin."""
        self._manual_queue = []
        state = self.hass.states.get(self.vacuum_entity_id)
        if not _is_vacuum_active_state(state) or str(state.state).casefold() in {
            "returning",
            "docked",
            "drying",
            "washing",
        }:
            return
        # The room it is in now was not finished: it does not count as done.
        self._aborted_rooms = {room for room, _mode in self._active_room_modes_from_state(state)}
        _LOGGER.info("Quiet hours begin: sending the vacuum home")
        self.hass.async_create_task(self.async_send_home())

    async def _async_sync_robot_dnd(self) -> None:
        """Set the robot's own do-not-disturb (if it has one) to the quiet hours.

        On Dreame robots this keeps the base from emptying the dust bin at
        night; drying the mop goes on.
        """
        object_id = self.vacuum_entity_id.split(".", 1)[1]
        switch_id = f"switch.{object_id}_dnd"
        switch = self.hass.states.get(switch_id)
        if switch is None:
            return
        try:
            if switch.state != STATE_ON:
                await self.hass.services.async_call(
                    "switch", "turn_on", {"entity_id": switch_id}, blocking=True
                )
            for key, value in (("start", self.quiet_start), ("end", self.quiet_end)):
                time_id = f"time.{object_id}_dnd_{key}"
                state = self.hass.states.get(time_id)
                if state is None or state.state == value.isoformat():
                    continue
                await self.hass.services.async_call(
                    "time", "set_value", {"entity_id": time_id, "time": value.isoformat()},
                    blocking=True,
                )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("Could not set the robot's do-not-disturb: %s", err)

    def get_door_sensors(self) -> dict[str, str]:
        """Return door sensors: entity id -> name."""
        return {
            state.entity_id: str(state.attributes.get("friendly_name") or state.entity_id)
            for state in self.hass.states.async_all("binary_sensor")
            if state.attributes.get("device_class") in DOOR_DEVICE_CLASSES
        }

    def get_room_door(self, room: str) -> str | None:
        """Return the door sensor of a room, if any."""
        return self._room_doors.get(room)

    async def async_set_room_door(self, room: str, door: str | None) -> None:
        """Set (or clear) the door a room is reached through."""
        if door:
            self._room_doors[room] = door
        else:
            self._room_doors.pop(room, None)
        await self._async_save_state()

    def _door_closed(self, room: str) -> bool:
        """Return True if the room's door is known to be closed."""
        door = self._room_doors.get(room)
        state = self.hass.states.get(door) if door else None
        return state is not None and state.state == STATE_OFF

    def _cancel_door_wait(self) -> None:
        """Stop waiting for doors."""
        for unsub in self._door_unsubs:
            unsub()
        self._door_unsubs = []
        self._door_waiting = False
        self._notify_state_listeners()

    async def async_set_quiet_day(self, day: int, quiet: bool) -> None:
        """Allow or forbid automatic cleaning on a weekday (0 = Monday)."""
        if quiet:
            self.quiet_days.add(day)
        else:
            self.quiet_days.discard(day)
        await self._async_save_state()
        self.hass.async_create_task(self._async_periodic_check())

    def _load_defaults(self, raw: dict[str, Any], raw_custom: Any) -> None:
        """Load the settings for all rooms and which rooms have their own."""
        try:
            self._defaults["interval"] = _clamp_interval(int(raw.get("interval")))
        except (TypeError, ValueError):
            pass
        try:
            self._defaults["ask_after"] = max(0, int(raw.get("ask_after")))
        except (TypeError, ValueError):
            pass
        if raw.get("mode") in ROOM_MODE_OPTIONS:
            self._defaults["mode"] = raw["mode"]
        if raw.get("when_home") in WHEN_HOME_OPTIONS:
            self._defaults["when_home"] = raw["when_home"]
        if isinstance(raw_custom, list):
            self._room_custom = {room for room in raw_custom if room in self.rooms}

    def _migrate_to_defaults(self) -> None:
        """Turn per-room settings of 1.7.0-dev into defaults plus exceptions.

        The most common value becomes the setting for all rooms; a room that
        differs anywhere keeps all its values as its own settings.
        """
        old = {
            room: {
                "interval": self._room_interval_days.get(room, self._defaults["interval"]),
                "mode": self._room_modes.get(room, ROOM_MODE_BOTH),
                "when_home": self._room_when_home.get(room, WHEN_HOME_ASK),
                "ask_after": self._room_ask_after_days.get(room, self.ask_after_days),
            }
            for room in self.rooms
        }
        self._defaults["ask_after"] = self.ask_after_days
        for key in self._defaults:
            counts = Counter(values[key] for values in old.values())
            if counts:
                self._defaults[key] = counts.most_common(1)[0][0]
        for room, values in old.items():
            if any(values[key] != self._defaults[key] for key in values):
                self._room_interval_days[room] = values["interval"]
                self._room_modes[room] = values["mode"]
                self._room_when_home[room] = values["when_home"]
                self._room_ask_after_days[room] = values["ask_after"]
                self._room_custom.add(room)

    def get_room_interval_days(self, room: str) -> int:
        """Return the room's interval setting in days (before vacation mode)."""
        return self._own(room, self._room_interval_days, "interval")

    async def async_set_room_interval_days(self, room: str, days: int) -> None:
        """Set every how many days a room is cleaned (gives it its own settings)."""
        self._make_room_custom(room)
        self._room_interval_days[room] = _clamp_interval(days)
        await self._async_save_state()

    def get_room_mode(self, room: str) -> str:
        """Return what is cleaned in a room (one of ROOM_MODE_OPTIONS)."""
        return self._own(room, self._room_modes, "mode")

    async def async_set_room_mode(self, room: str, room_mode: str) -> None:
        """Set what is cleaned in a room (gives it its own settings)."""
        if room_mode not in ROOM_MODE_OPTIONS:
            raise HomeAssistantError(f"Unsupported option: {room_mode}")
        self._make_room_custom(room)
        self._room_modes[room] = room_mode
        await self._async_save_state()

    def _migrate_room_intervals(self, raw: Any) -> None:
        """Convert the per-mode interval choices of version 1.7.0-dev."""
        if not isinstance(raw, dict):
            return
        for room in self.rooms:
            vacuum_choice = raw.get(_task_key(room, CLEAN_MODE_VACUUM), "default")
            mop_choice = raw.get(_task_key(room, CLEAN_MODE_MOP), "default")
            days = [
                int(choice)
                for choice in (vacuum_choice, mop_choice)
                if isinstance(choice, str) and choice.isdigit()
            ]
            if days:
                self._room_interval_days[room] = _clamp_interval(min(days))
            if vacuum_choice == "never" and mop_choice == "never":
                self._room_modes[room] = ROOM_MODE_OFF
            elif vacuum_choice == "never":
                self._room_modes[room] = CLEAN_MODE_MOP
            elif mop_choice == "never":
                self._room_modes[room] = CLEAN_MODE_VACUUM

    async def async_set_automation_enabled(self, enabled: bool) -> None:
        """Turn the automatic scheduling on or off."""
        self.automation_enabled = enabled
        if not enabled:
            # Off means off: drop pending schedules and their reminders too.
            for task_key in list(self._scheduled):
                self._cancel_scheduled_callbacks(task_key)
            self._scheduled.clear()
            self._last_prompted.clear()
            for token in list(self._asks):
                await self._async_withdraw_ask(token)
        await self._async_save_state()
        if enabled:
            self.hass.async_create_task(self._async_periodic_check())

    def get_room_ask_after_days(self, room: str) -> int:
        """Return how long a due room waits for an empty home before asking."""
        return self._own(room, self._room_ask_after_days, "ask_after")

    async def async_set_room_ask_after_days(self, room: str, days: int) -> None:
        """Set how long a due room waits for an empty home before asking."""
        self._make_room_custom(room)
        self._room_ask_after_days[room] = max(0, int(days))
        await self._async_save_state()
        self.hass.async_create_task(self._async_periodic_check())

    def _due_day(self, last_cleaned: datetime, interval: int) -> date:
        """Return the local calendar day a room/mode task becomes due."""
        return dt_util.as_local(last_cleaned).date() + timedelta(days=interval)

    def _due_since_time(self, room: str, mode: str, now: datetime, interval: int) -> datetime:
        """Return since when a due room/mode task has been due."""
        task_key = _task_key(room, mode)
        last_cleaned = _parse_datetime(self._last_cleaned.get(task_key))
        if last_cleaned is not None:
            return dt_util.as_utc(
                dt_util.start_of_local_day(self._due_day(last_cleaned, interval))
            )
        first_due = _parse_datetime(self._due_since.get(task_key)) or now
        return dt_util.as_utc(dt_util.start_of_local_day(dt_util.as_local(first_due).date()))

    def _ask_time(self, room: str, mode: str, now: datetime, interval: int) -> datetime:
        """Return from when the phone may ask about a due task while someone is home."""
        due_day = dt_util.as_local(self._due_since_time(room, mode, now, interval)).date()
        ask_day = due_day + timedelta(days=self.get_room_ask_after_days(room))
        return dt_util.as_utc(dt_util.start_of_local_day(ask_day))

    async def async_set_vacation_mode(self, enabled: bool) -> None:
        """Turn vacation mode (much longer intervals, no prompts) on or off."""
        self.vacation_mode = enabled
        await self._async_save_state()

    def get_room_when_home_option(self, room: str) -> str:
        """Return what to do with a due room while someone is home."""
        return self._own(room, self._room_when_home, "when_home")

    async def async_set_room_when_home_option(self, room: str, option: str) -> None:
        """Set what to do with a due room while someone is home."""
        if option not in WHEN_HOME_OPTIONS:
            raise HomeAssistantError(f"Unsupported option: {option}")
        self._make_room_custom(room)
        self._room_when_home[room] = option
        await self._async_save_state()
        if option == WHEN_HOME_CLEAN:
            self.hass.async_create_task(self._async_periodic_check())

    def get_rooms_missing_on_map(self) -> list[str]:
        """Return configured rooms whose segment is not on the vacuum's map.

        Empty when the vacuum does not report its rooms at all.
        """
        segment_ids = set(
            discover_vacuum_segment_map(self.hass, self.vacuum_entity_id).values()
        )
        if not segment_ids:
            return []
        return [
            room for room, segment_id in self.rooms.items()
            if segment_id not in segment_ids
        ]

    async def async_sync_rooms(self) -> None:
        """Add rooms that are new on the vacuum's map and report missing ones.

        Existing rooms keep their names and segments. A change reloads the
        entry so the new rooms get their entities.
        """
        texts = MESSAGES[_text_language(self.hass)]
        segments = discover_vacuum_segment_map(self.hass, self.vacuum_entity_id)
        if not segments:
            self._create_notification(texts["sync_title"], texts["sync_no_map"], "sync")
            return

        rooms: list[dict[str, Any]] = [
            dict(room)
            for room in self.config.get(CONF_ROOMS, [])
            if isinstance(room, dict)
        ]
        used_names = {str(room.get(CONF_ROOM_NAME, "")).casefold() for room in rooms}
        used_segments = set(self._configured_rooms.values())
        added: list[str] = []
        for vacuum_name, segment_id in sorted(segments.items(), key=lambda item: item[1]):
            if segment_id in used_segments:
                continue
            name, area_id = suggest_room_for_segment(
                self.hass, self.vacuum_entity_id, vacuum_name
            )
            if name.casefold() in used_names:
                name, area_id = vacuum_name, None
            if name.casefold() in used_names:
                name = f"{vacuum_name} ({segment_id})"
            new_room: dict[str, Any] = {CONF_ROOM_NAME: name, CONF_SEGMENT_ID: segment_id}
            if area_id:
                new_room[CONF_AREA_ID] = area_id
            rooms.append(new_room)
            used_names.add(name.casefold())
            used_segments.add(segment_id)
            added.append(name)

        lines = [
            texts["sync_map"].format(
                rooms=", ".join(
                    f"{name} ({segment_id})"
                    for name, segment_id in sorted(segments.items(), key=lambda i: i[1])
                )
            ),
            texts["sync_added"].format(rooms=", ".join(added))
            if added
            else texts["sync_nothing"],
        ]
        missing = [
            f"{room[CONF_ROOM_NAME]} ({room[CONF_SEGMENT_ID]})"
            for room in rooms
            if room.get(CONF_SEGMENT_ID) not in segments.values()
        ]
        if missing:
            lines.append(texts["sync_missing"].format(rooms=", ".join(missing)))
        self._create_notification(texts["sync_title"], "\n\n".join(lines), "sync")
        _LOGGER.info("Room sync for %s: added %s, missing %s", self.entry.entry_id, added, missing)

        if added:
            # Options override data; the update listener reloads the entry.
            self.hass.config_entries.async_update_entry(
                self.entry, options={**self.entry.options, CONF_ROOMS: rooms}
            )

    async def async_clean_room_now(self, room: str, repeats: int = 1) -> None:
        """Clean a room right away on request (voice, button), whatever the plan says."""
        await self.async_clean_rooms_now([room], repeats)

    async def async_clean_rooms_now(
        self, rooms: list[str] | None, repeats: int = 1
    ) -> None:
        """Clean rooms right away in one run; no rooms means every room.

        Uses the rooms' cleaning settings; presence and the time window do not
        apply. The run is credited like an automatic one.
        """
        if rooms:
            names: list[str] = []
            for room in rooms:
                name = self._resolve_room_name(room)
                if name is None:
                    raise HomeAssistantError(
                        f"Unknown room {room}; known: {', '.join(sorted(self.rooms))}"
                    )
                if name not in names:
                    names.append(name)
        else:
            missing = set(self.get_rooms_missing_on_map())
            names = [
                room
                for room in self.rooms
                if room not in missing and self.get_room_mode(room) != ROOM_MODE_OFF
            ]
            if not names:
                raise HomeAssistantError("No room to clean")
        result = await self._async_start_rooms_now(names, repeats)
        if result == START_BUSY:
            raise HomeAssistantError("The vacuum is busy")
        if result != START_OK:
            raise HomeAssistantError(f"The vacuum did not start ({result})")

    async def _async_start_rooms_now(self, names: list[str], repeats: int = 1) -> str:
        """Start known rooms now with their own cleaning mode; return the result."""
        return await self._async_start_tasks_now(
            [
                (
                    name,
                    CLEAN_MODE_MOP
                    if self.get_room_mode(name) == ROOM_MODE_MOP
                    else CLEAN_MODE_VACUUM,
                )
                for name in names
            ],
            repeats,
        )

    async def _async_start_tasks_now(
        self, tasks: list[tuple[str, str]], repeats: int = 1
    ) -> str:
        """Start (room, mode) tasks now, one run per mode; return the result."""
        # The robot's cleaning mode applies to the whole run and a run credits
        # one task mode: one run per room setting and task mode.
        groups: dict[tuple[str, str], list[str]] = {}
        for name, mode in tasks:
            group = groups.setdefault((self.get_room_mode(name), mode), [])
            if name not in group:
                group.append(name)
        repeats = max(1, int(repeats))
        ((_, mode), first), *rest = groups.items()
        result = await self._async_start_manual_group(tuple(first), mode, repeats)
        if result == START_OK:
            self._manual_queue = [
                (tuple(group), group_mode, repeats)
                for (_, group_mode), group in rest
            ]
        return result

    async def _async_start_manual_group(
        self, names: tuple[str, ...], mode: str, repeats: int
    ) -> str:
        """Start one manual run for rooms that share a cleaning mode."""
        first = names[0]
        return await self._async_start_room_clean(
            first,
            mode,
            reason="manual",
            ignore_presence=True,
            ignore_window=True,
            others=names[1:],
            repeats=repeats,
        )

    async def _async_start_queued_manual(
        self, credited: set[tuple[str, str]] | None = None
    ) -> None:
        """Start the next queued manual room group after a run ended."""
        while self._manual_queue:
            names, mode, repeats = self._manual_queue.pop(0)
            # A combined run may already have covered the queued mode.
            names = tuple(
                name for name in names if (name, mode) not in (credited or set())
            )
            if names:
                break
        else:
            return
        result = await self._async_start_manual_group(names, mode, repeats)
        if result != START_OK:
            _LOGGER.warning(
                "Queued manual run for %s did not start (%s)", ", ".join(names), result
            )
            self._manual_queue = []

    async def async_send_home(self) -> None:
        """Stop the vacuum and send it back to its dock."""
        self._manual_queue = []
        target = {"entity_id": self.vacuum_entity_id}
        try:
            await self.hass.services.async_call(
                vacuum.DOMAIN, vacuum.SERVICE_STOP, target, blocking=True
            )
        except HomeAssistantError as err:
            _LOGGER.debug("Stop before returning home failed: %s", err)
        await self.hass.services.async_call(
            vacuum.DOMAIN, vacuum.SERVICE_RETURN_TO_BASE, target, blocking=True
        )

    def text_language(self) -> str:
        """Return "de" or "en" for texts shown outside the frontend."""
        return _text_language(self.hass)

    def get_vacuum_segments(self) -> dict[int, str]:
        """Return segment id -> room name as reported by the vacuum's map."""
        return {
            segment_id: name
            for name, segment_id in discover_vacuum_segment_map(
                self.hass, self.vacuum_entity_id
            ).items()
        }

    def get_assignable_areas(self) -> dict[str, str]:
        """Return area id -> name of the areas a vacuum room can be assigned to."""
        return discover_assignable_areas(self.hass, self.vacuum_entity_id)

    def get_segment_room(self, segment_id: int) -> str | None:
        """Return the configured room cleaned as the given segment."""
        for room, configured_segment in self._configured_rooms.items():
            if configured_segment == segment_id:
                return room
        return None

    async def async_assign_segment(self, segment_id: int, area_id: str | None) -> None:
        """Make a vacuum segment the room of an area, or unassign it.

        The area's room is created if needed and takes this segment; any other
        room on this segment is removed (its settings stay stored by name).
        """
        rooms: list[dict[str, Any]] = [
            dict(room)
            for room in self.config.get(CONF_ROOMS, [])
            if isinstance(room, dict)
        ]

        def _segment(room: dict[str, Any]) -> int | None:
            try:
                return int(room.get(CONF_SEGMENT_ID))
            except (TypeError, ValueError):
                return None

        target: dict[str, Any] | None = None
        if area_id is not None:
            areas = self.get_assignable_areas()
            area_name = areas.get(area_id)
            if area_name is None:
                raise ValueError(f"Unknown area {area_id}")
            for room in rooms:
                if room.get(CONF_AREA_ID) == area_id:
                    target = room
                    break
            else:
                for room in rooms:
                    if str(room.get(CONF_ROOM_NAME, "")).casefold() == area_name.casefold():
                        target = room
                        break
            if target is None:
                target = {CONF_ROOM_NAME: area_name}
                rooms.append(target)
            target[CONF_SEGMENT_ID] = segment_id
            target[CONF_AREA_ID] = area_id

        new_rooms = [
            room for room in rooms if room is target or _segment(room) != segment_id
        ]
        if new_rooms == self.config.get(CONF_ROOMS, []):
            return
        _LOGGER.info(
            "Vacuum segment %s of %s assigned to %s",
            segment_id,
            self.entry.entry_id,
            target[CONF_ROOM_NAME] if target else "nothing",
        )
        # Options override data; the update listener reloads the entry.
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_ROOMS: new_rooms}
        )

    @callback
    def _create_notification(self, title: str, message: str, kind: str) -> None:
        persistent_notification.async_create(
            self.hass,
            message,
            title=title,
            notification_id=f"{DOMAIN}_{self.entry.entry_id}_{kind}",
        )

    def get_open_asks(self) -> list[tuple[str, str]]:
        """Return room/mode tasks with an unanswered phone question."""
        return [
            target
            for ask in self._asks.values()
            for task_key in ask["tasks"]
            if (target := _target_from_task_key(task_key, self.rooms)) is not None
        ]

    def get_last_failure(self) -> dict[str, str] | None:
        """Return the last reported failure (message and time), if any."""
        return self._last_failure

    def get_due_tasks(self, now: datetime | None = None) -> list[tuple[str, str]]:
        """Return overdue room/mode tasks that are not scheduled for later."""
        now = now or dt_util.now()
        missing = set(self.get_rooms_missing_on_map())
        due: list[tuple[str, str]] = []
        for room in self.rooms:
            if room in missing:
                continue
            for mode in CLEAN_MODES:
                interval = self._effective_interval_days(room, mode)
                if interval is None or _task_key(room, mode) in self._scheduled:
                    continue
                if self._days_since_clean(room, mode, now, interval) >= interval:
                    due.append((room, mode))
        return due

    def get_plan(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Return what happens next per room, soonest first.

        Each entry: room, modes (vacuum/mop), action and at (when it happens,
        None while that depends on nobody being home). Actions: clean (starts
        by itself), ask (phone question), answer (question open), wait_home
        (waits until nobody is home; ask_at says when the phone will ask if
        someone is still home then) and planned (not due yet, at = due date).
        """
        now = now or dt_util.now()
        missing = set(self.get_rooms_missing_on_map())
        someone_home = self._is_someone_home()
        window = self._next_window_start(now)
        open_asks = {
            task_key: self._ask_expires(ask)
            for ask in self._asks.values()
            for task_key in ask["tasks"]
        }
        cooldown = timedelta(hours=self.prompt_cooldown_hours)
        plan: list[dict[str, Any]] = []
        for room in self.rooms:
            if room in missing:
                continue
            due_modes: list[str] = []
            planned: dict[str, datetime] = {}
            for mode in CLEAN_MODES:
                interval = self._effective_interval_days(room, mode)
                if interval is None:
                    continue
                if _task_key(room, mode) in self._scheduled:
                    scheduled = self.get_scheduled(room, mode)
                    if scheduled is not None:
                        plan.append(
                            {"room": room, "modes": [mode], "action": "clean", "at": scheduled}
                        )
                    continue
                if self._days_since_clean(room, mode, now, interval) >= interval:
                    due_modes.append(mode)
                    continue
                if (next_planned := self.get_next_planned(room, mode)) is not None:
                    planned[mode] = next_planned
            if not due_modes:
                if planned:
                    next_due = min(planned.values())
                    plan.append(
                        {
                            "room": room,
                            # Modes due within the same day are cleaned together.
                            "modes": [
                                mode
                                for mode, when in planned.items()
                                if when - next_due < timedelta(hours=12)
                            ],
                            "action": "planned",
                            "at": self._next_window_start(next_due),
                        }
                    )
                continue

            def _after(stamps: dict[str, str]) -> datetime:
                latest = window
                for mode in due_modes:
                    last = _parse_datetime(stamps.get(_task_key(room, mode)))
                    if last is not None and last + cooldown > latest:
                        latest = self._next_window_start(last + cooldown)
                return latest

            when_home = self.get_room_when_home_option(room)
            entry: dict[str, Any] = {"room": room, "modes": due_modes, "ask_at": None}
            if someone_home and when_home != WHEN_HOME_CLEAN:
                ask_at = min(
                    self._ask_time(room, mode, now, self._effective_interval_days(room, mode) or 1)
                    for mode in due_modes
                )
                asked = [
                    open_asks[key]
                    for key in (_task_key(room, mode) for mode in due_modes)
                    if key in open_asks
                ]
                if asked:
                    # at: when the question is asked again if still unanswered.
                    entry.update(action="answer", at=min(asked))
                elif when_home != WHEN_HOME_ASK or self.vacation_mode:
                    entry.update(action="wait_home", at=None)
                elif ask_at <= now:
                    entry.update(action="ask", at=_after(self._last_prompted))
                else:
                    entry.update(
                        action="wait_home", at=None, ask_at=self._next_window_start(ask_at)
                    )
            else:
                entry.update(action="clean", at=_after(self._last_attempted))
            plan.append(entry)

        order = {"answer": 0, "clean": 1, "ask": 1, "wait_home": 2, "planned": 3}
        plan.sort(key=lambda item: (order[item["action"]], item["at"] or now))
        return plan

    def _next_window_start(self, when: datetime) -> datetime:
        """Return when, if inside the time window, else the next allowed time."""
        candidate = dt_util.as_local(when)
        for _ in range(16):
            if self._is_in_time_window(candidate):
                return candidate
            if candidate.weekday() in self.quiet_days:
                candidate = dt_util.start_of_local_day(
                    candidate.date() + timedelta(days=1)
                )
                continue
            if self._is_quiet_time(candidate):
                after = self._after_quiet(candidate)
                if after > candidate:
                    candidate = after
                    continue
            start = candidate.replace(
                hour=self.window_start.hour,
                minute=self.window_start.minute,
                second=0,
                microsecond=0,
            )
            if start <= candidate:
                start += timedelta(days=1)
            candidate = start
        return candidate

    def get_status(self) -> str:
        """Return a short explanation of what the scheduler is doing."""
        if not self.automation_enabled:
            return STATUS_OFF
        if self._vacuum_is_busy():
            return STATUS_CLEANING
        now = dt_util.now()
        upcoming = [item for item in self.get_plan(now) if item["action"] != "planned"]
        if not upcoming:
            return STATUS_IDLE
        first = upcoming[0]
        if first["action"] == "answer":
            return STATUS_WAITING_ANSWER
        if first["action"] == "wait_home":
            return STATUS_WAITING_PRESENCE
        if first["action"] == "ask":
            return STATUS_WILL_ASK
        if first["at"] is not None and first["at"] > now + timedelta(minutes=1):
            return STATUS_WAITING_WINDOW
        return STATUS_DUE

    def get_next_planned(self, room: str, mode: str) -> datetime | None:
        """Return the next planned cleaning timestamp for a room/mode pair."""
        scheduled = self.get_scheduled(room, mode)
        if scheduled is not None:
            return scheduled

        last_cleaned = self.get_last_cleaned(room, mode)
        interval = self._effective_interval_days(room, mode)
        if last_cleaned is None or interval is None:
            return None

        due_start = dt_util.start_of_local_day(self._due_day(last_cleaned, interval))
        return dt_util.as_utc(self._next_window_start(due_start))

    @callback
    def _notify_state_listeners(self) -> None:
        """Notify attached entities that the manager state changed."""
        for callback_fn in list(self._state_listeners):
            callback_fn()

    async def _async_periodic_check(self, _now: datetime | None = None) -> None:
        """Periodically evaluate all room/mode tasks."""
        if not self.automation_enabled:
            self._notify_state_listeners()
            return

        try:
            await self._async_check_tasks()
        finally:
            # Presence/time-window changes alter the status sensor too.
            self._notify_state_listeners()

    async def _async_check_tasks(self) -> None:
        """Prompt for or start the first overdue room/mode task."""
        now = dt_util.now()
        someone_home = self._is_someone_home()
        # Segments that vanished from the vacuum's map would never be cleaned.
        missing = set(self.get_rooms_missing_on_map())
        for token, ask in list(self._asks.items()):
            targets = [_target_from_task_key(key, self.rooms) for key in ask["tasks"]]
            if self._ask_expires(ask) <= now or any(
                target is None or target[0] in missing for target in targets
            ):
                # Unanswered for too long (or stale): take it back and ask anew.
                await self._async_withdraw_ask(token)
        pending_key = (
            _task_key(self._pending_start.room, self._pending_start.mode)
            if self._pending_start is not None
            else None
        )

        to_ask: list[tuple[str, str]] = []
        for room in self.rooms:
            if room in missing:
                continue
            for mode in CLEAN_MODES:
                task_key = _task_key(room, mode)
                if task_key in self._scheduled or task_key == pending_key:
                    continue

                interval = self._effective_interval_days(room, mode)
                if interval is None:
                    continue

                overdue_days = self._days_since_clean(room, mode, now, interval)
                if overdue_days < interval:
                    continue
                if task_key not in self._last_cleaned and task_key not in self._due_since:
                    self._due_since[task_key] = now.isoformat()
                    await self._async_save_state()

                when_home = self.get_room_when_home_option(room)
                if someone_home and when_home != WHEN_HOME_CLEAN:
                    if self.vacation_mode:
                        continue
                    # Ask only after it could not clean for a few days because
                    # someone was always home; until then wait for an empty home.
                    if when_home == WHEN_HOME_ASK and now >= self._ask_time(
                        room, mode, now, interval
                    ):
                        if self.notify_service:
                            to_ask.append((room, mode))
                        else:
                            # No phone configured: ask by voice as before.
                            await self._async_prompt_room(room, mode, overdue_days)
                    continue

                if not self._is_in_time_window(now):
                    _LOGGER.debug(
                        "Room %s (%s) is overdue but outside preferred time window",
                        room,
                        mode,
                    )
                    continue

                last_attempt = _parse_datetime(self._last_attempted.get(task_key))
                if last_attempt is not None and now - last_attempt < timedelta(
                    hours=self.prompt_cooldown_hours
                ):
                    # An earlier automatic run did not confirm this task (for
                    # example a mop task on a robot set to sweep only). Back off
                    # instead of starting the same run every check interval.
                    continue

                result = await self._async_start_room_clean(
                    room=room,
                    mode=mode,
                    reason="overdue_auto",
                    ignore_presence=someone_home,
                )
                if result in (START_OK, START_BUSY):
                    # Clean one room/mode task per cycle to avoid long chained runs.
                    return
                if result == START_FAILED:
                    # Back off like an unconfirmed run instead of retrying (and
                    # notifying) every check interval.
                    self._last_attempted[task_key] = now.isoformat()
                    await self._async_save_state()
                    await self._async_report_failure(FAILURE_START, room, mode)
                    # The vacuum is not accepting commands; try again next cycle.
                    return

        if to_ask:
            await self._async_ask_tasks(to_ask, now)

    async def _async_prompt_room(self, room: str, mode: str, overdue_days: int) -> None:
        """Ask the user what to do with an overdue room/mode task."""
        now = dt_util.now()
        task_key = _task_key(room, mode)
        last_prompt = _parse_datetime(self._last_prompted.get(task_key))

        if (
            last_prompt is not None
            and now - last_prompt < timedelta(hours=self.prompt_cooldown_hours)
        ):
            return

        self._last_prompted[task_key] = now.isoformat()
        await self._async_save_state()

        texts = MESSAGES[_text_language(self.hass)]
        await self._async_say(
            "say_prompt", room=room, days=overdue_days, done=texts["done"].get(mode, mode)
        )

    async def _async_schedule_room(self, room: str, mode: str, when: datetime) -> None:
        """Schedule a room/mode clean with reminder."""
        when_utc = dt_util.as_utc(self._after_quiet(when))
        task_key = _task_key(room, mode)

        self._scheduled[task_key] = when_utc.isoformat()
        self._last_prompted.pop(task_key, None)

        self._set_scheduled_callbacks(room, mode, when_utc)
        await self._async_save_state()

        _LOGGER.info(
            "Scheduled room %s (%s) at %s for entry %s",
            room,
            mode,
            when_utc.isoformat(),
            self.entry.entry_id,
        )

    async def _async_handle_scheduled_start(
        self, room: str, mode: str, expected: str | None
    ) -> None:
        """Execute scheduled room/mode clean if the schedule is still current."""
        task_key = _task_key(room, mode)
        if self._scheduled.get(task_key) != expected:
            # The task was rescheduled or cleared after this callback was queued.
            _LOGGER.debug(
                "Ignoring stale scheduled start for room %s (%s)", room, mode
            )
            return

        # Everything scheduled by now starts together. The user picked the
        # time, so presence and the time window do not apply.
        now = dt_util.now()
        tasks = [(room, mode)]
        for key, when_str in list(self._scheduled.items()):
            when = _parse_datetime(when_str)
            target = _target_from_task_key(key, self.rooms)
            if key != task_key and (
                target is None or when is None or when > now + timedelta(minutes=1)
            ):
                continue
            if target is not None and key != task_key:
                tasks.append(target)
            self._scheduled.pop(key, None)
            self._cancel_scheduled_callbacks(key)
        await self._async_save_state()

        if not self.automation_enabled:
            _LOGGER.info(
                "Automation is off; dropping scheduled start for room %s (%s)",
                room,
                mode,
            )
            return

        rooms = list(dict.fromkeys(name for name, _mode in tasks))
        result = await self._async_start_tasks_now(tasks)
        if result == START_OK:
            return
        if result == START_FAILED:
            await self._async_report_failure(FAILURE_START, room, mode)

        retry_at = dt_util.now() + timedelta(minutes=30)
        for name, task_mode in tasks:
            await self._async_schedule_room(name, task_mode, retry_at)
        texts = MESSAGES[_text_language(self.hass)]
        await self._async_say(
            "say_start_failed",
            rooms=", ".join(rooms),
            reason=texts["reasons"].get(result, result),
            time=self.get_scheduled(room, mode),
        )

    async def _async_send_reminder(
        self, room: str, mode: str, scheduled_at: datetime
    ) -> None:
        """Send TTS reminder 10 minutes before scheduled clean."""
        # Rooms scheduled for the same time get one reminder, not one each.
        same = sorted(
            key
            for key, when in self._scheduled.items()
            if _parse_datetime(when) == dt_util.as_utc(scheduled_at)
        )
        if same and same[0] != _task_key(room, mode):
            return
        rooms = list(
            dict.fromkeys(
                target[0]
                for key in same
                if (target := _target_from_task_key(key, self.rooms)) is not None
            )
        ) or [room]
        await self._async_say("say_reminder", rooms=", ".join(rooms), time=scheduled_at)

    def _start_block_reason(
        self, ignore_presence: bool = False, ignore_window: bool = False
    ) -> str | None:
        """Return why a start is not allowed right now, or None."""
        if self._is_quiet_time(dt_util.now()):
            # Never in the quiet hours, whoever asks.
            return START_BLOCKED_QUIET
        if not ignore_presence and self._is_someone_home():
            return START_BLOCKED_PRESENCE
        if not ignore_window and not self._is_in_time_window(dt_util.now()):
            return START_BLOCKED_WINDOW
        return None

    def _vacuum_is_busy(self) -> bool:
        """Return True if a run is requested, pending, or already in progress."""
        if self._start_in_flight or self._door_waiting or self._pending_start is not None:
            return True
        return _is_vacuum_active_state(self.hass.states.get(self.vacuum_entity_id))

    async def _async_start_room_clean(
        self,
        room: str,
        mode: str,
        reason: str,
        ignore_presence: bool = False,
        ignore_window: bool = False,
        others: tuple[str, ...] = (),
        repeats: int = 1,
        wait_for_doors: bool = True,
    ) -> str:
        """Request cleaning of one room segment (plus others) if conditions are met.

        Returns START_OK when the vacuum accepted the request. The cleaning
        history is only updated once the run finishes (see
        `_async_handle_vacuum_state_change`).
        """
        blocked = self._start_block_reason(ignore_presence, ignore_window)
        if blocked is not None:
            _LOGGER.info(
                "Skipping room %s (%s/%s): blocked by %s", room, mode, reason, blocked
            )
            return blocked

        if self._vacuum_is_busy():
            _LOGGER.info(
                "Skipping room %s (%s/%s): vacuum is busy", room, mode, reason
            )
            return START_BUSY

        names = [room, *others]
        closed = [name for name in names if self._door_closed(name)]
        now = dt_util.now()
        ask_cooldown = timedelta(hours=DOOR_ASK_COOLDOWN_HOURS)
        if (
            closed
            and wait_for_doors
            and self._is_someone_home()
            and any(
                now - self._door_asked.get(name, datetime.min.replace(tzinfo=now.tzinfo))
                >= ask_cooldown
                for name in closed
            )
        ):
            # Ask on the speaker to open the doors; start once they are open
            # or after DOOR_WAIT_SECONDS, whichever comes first.
            self._door_waiting = True
            for name in closed:
                self._door_asked[name] = now
            params = (room, mode, reason, ignore_presence, ignore_window, others, repeats)

            @callback
            def _go(_now: datetime | None = None) -> None:
                if not self._door_waiting:
                    return
                self._cancel_door_wait()
                self.hass.async_create_task(self._async_start_after_doors(*params))

            @callback
            def _door_changed(_event: Event) -> None:
                if not any(self._door_closed(name) for name in closed):
                    _go()

            self._door_unsubs = [
                async_track_state_change_event(
                    self.hass, [self._room_doors[name] for name in closed], _door_changed
                ),
                async_call_later(self.hass, DOOR_WAIT_SECONDS, _go),
            ]
            self._notify_state_listeners()
            await self._async_say("door_ask", rooms=", ".join(closed))
            return START_OK
        if closed:
            names = [name for name in names if name not in closed]
            _LOGGER.info("Skipping %s: door closed", ", ".join(closed))
            if not names:
                return START_BLOCKED_DOOR
            room, others = names[0], tuple(names[1:])

        segments: list[int] = []
        for name in (room, *others):
            segment_id = self.rooms.get(name)
            if segment_id is None:
                _LOGGER.warning("Room %s is not configured for this vacuum", name)
                return START_FAILED
            segments.append(segment_id)

        # Reserve the vacuum before the first await so concurrent callers back off.
        self._start_in_flight = True
        try:
            result = await self._async_dispatch_clean(
                room, mode, segments, ignore_presence, ignore_window, repeats
            )
        finally:
            self._start_in_flight = False

        if result != START_OK:
            return result

        now = dt_util.now()
        task_key = _task_key(room, mode)
        self._pending_start = PendingStart(
            room=room, mode=mode, requested_at=now, others=others
        )
        for task_key in (_task_key(name, mode) for name in (room, *others)):
            self._last_attempted[task_key] = now.isoformat()
            self._last_prompted.pop(task_key, None)
            self._scheduled.pop(task_key, None)
            self._cancel_scheduled_callbacks(task_key)
            for token, ask in list(self._asks.items()):
                if task_key in ask["tasks"]:
                    await self._async_withdraw_ask(token)
        self._cancel_pending_timeout()
        self._unsub_pending_timeout = async_call_later(
            self.hass,
            timedelta(minutes=START_CONFIRM_TIMEOUT_MINUTES),
            self._async_pending_start_timeout,
        )
        await self._async_save_state()

        _LOGGER.info(
            "Requested %s for room %s (%s)", _mode_speech(mode), room, reason
        )
        return START_OK

    async def _async_start_after_doors(
        self,
        room: str,
        mode: str,
        reason: str,
        ignore_presence: bool,
        ignore_window: bool,
        others: tuple[str, ...],
        repeats: int,
    ) -> None:
        """Start once the doors are open or the wait is over."""
        result = await self._async_start_room_clean(
            room, mode, reason, ignore_presence, ignore_window, others, repeats,
            wait_for_doors=False,
        )
        if result != START_OK:
            self._manual_queue = []
            _LOGGER.info("Start after waiting for doors did not happen (%s)", result)
        if result == START_FAILED:
            await self._async_report_failure(FAILURE_START, room, mode)
        self._notify_state_listeners()

    async def _async_dispatch_clean(
        self,
        room: str,
        mode: str,
        segments: list[int],
        ignore_presence: bool = False,
        ignore_window: bool = False,
        repeats: int = 1,
    ) -> str:
        """Send the clean command, trying integration-specific variants in turn."""
        await self._async_set_robot_cleaning_mode(room)
        params: dict[str, Any] = {"segments": segments}
        if repeats > 1:
            params["repeats"] = repeats
        attempts: list[tuple[str, str, dict[str, Any]]] = []
        if self.hass.services.has_service(DREAME_DOMAIN, DREAME_CLEAN_SEGMENT):
            # Dreame ignores the generic clean_segment command.
            attempts.append(
                (
                    DREAME_DOMAIN,
                    DREAME_CLEAN_SEGMENT,
                    {"entity_id": self.vacuum_entity_id, "segments": segments, "repeats": repeats},
                )
            )
        attempts += [
            (
                vacuum.DOMAIN,
                vacuum.SERVICE_SEND_COMMAND,
                {
                    "entity_id": self.vacuum_entity_id,
                    "command": "clean_segment",
                    "params": params,
                },
            ),
            (
                vacuum.DOMAIN,
                vacuum.SERVICE_SEND_COMMAND,
                {
                    "entity_id": self.vacuum_entity_id,
                    "command": "clean_segment",
                    "params": segments,
                },
            ),
            (vacuum.DOMAIN, vacuum.SERVICE_START, {"entity_id": self.vacuum_entity_id}),
        ]

        for index, (domain, service, data) in enumerate(attempts):
            if index:
                # Conditions may have changed while the previous call was awaited.
                blocked = self._start_block_reason(ignore_presence, ignore_window)
                if blocked is not None:
                    _LOGGER.info(
                        "Not retrying start for room %s (%s): blocked by %s",
                        room,
                        mode,
                        blocked,
                    )
                    return blocked
            try:
                await self.hass.services.async_call(domain, service, data, blocking=True)
            except Exception as err:  # noqa: BLE001 - command variants differ per integration
                _LOGGER.debug(
                    "Start variant %s/%s failed for room %s (%s): %s",
                    service,
                    data.get("params"),
                    room,
                    mode,
                    err,
                )
                if service == vacuum.SERVICE_START:
                    _LOGGER.error(
                        "Failed to start vacuum for room %s (%s): %s", room, mode, err
                    )
                elif isinstance(data.get("params"), list):
                    _LOGGER.warning(
                        "Segment cleaning failed for room %s (%s), "
                        "falling back to full start: %s",
                        room,
                        mode,
                        err,
                    )
                continue
            return START_OK

        return START_FAILED

    async def _async_set_robot_cleaning_mode(self, room: str) -> None:
        """Switch the robot to the room's mode if it has a cleaning-mode select.

        Supports integrations such as Dreame that expose
        select.<vacuum>_cleaning_mode with sweeping/mopping options.
        """
        wanted = ROBOT_CLEANING_MODE.get(self.get_room_mode(room))
        object_id = self.vacuum_entity_id.split(".", 1)[1]
        select_id = f"select.{object_id}_cleaning_mode"
        state = self.hass.states.get(select_id)
        if (
            wanted is None
            or state is None
            or state.state == wanted
            or wanted not in (state.attributes.get("options") or [])
        ):
            return
        try:
            await self.hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": select_id, "option": wanted},
                blocking=True,
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("Could not set %s to %s: %s", select_id, wanted, err)

    def _cancel_pending_timeout(self) -> None:
        if self._unsub_pending_timeout is not None:
            self._unsub_pending_timeout()
            self._unsub_pending_timeout = None

    @callback
    def _async_pending_start_timeout(self, _now: datetime) -> None:
        """Drop a start request the vacuum never acted on."""
        self._unsub_pending_timeout = None
        if self._pending_start is None or self._vacuum_was_active:
            return
        _LOGGER.warning(
            "Vacuum did not start cleaning room %s (%s) within %s minutes; "
            "not recording it as cleaned",
            self._pending_start.room,
            self._pending_start.mode,
            START_CONFIRM_TIMEOUT_MINUTES,
        )
        pending = self._pending_start
        self._pending_start = None
        self._manual_queue = []
        self.hass.async_create_task(
            self._async_report_failure(
                FAILURE_NO_START,
                pending.room,
                pending.mode,
                minutes=START_CONFIRM_TIMEOUT_MINUTES,
            )
        )

    async def _async_ask_tasks(
        self, tasks: list[tuple[str, str]], now: datetime
    ) -> None:
        """Ask on the phone, in one question, whether due rooms may be cleaned now."""
        if self._asks or self._vacuum_is_busy() or not self._is_in_time_window(now):
            # One open question at a time; it is asked anew once it expires.
            # No question while a run is going: it may cover those rooms.
            return
        cooldown = timedelta(hours=self.prompt_cooldown_hours)
        tasks = [
            (room, mode)
            for room, mode in tasks
            if (last := self.get_last_prompted(room, mode)) is None or now - last >= cooldown
        ]
        if not tasks:
            return

        token = secrets.token_hex(6)
        texts = MESSAGES[_text_language(self.hass)]
        by_room: dict[str, list[str]] = {}
        for room, mode in tasks:
            by_room.setdefault(room, []).append(texts["modes"].get(mode, mode))
        rooms = ", ".join(f"{room} ({' + '.join(modes)})" for room, modes in by_room.items())
        actions = [{"action": ACTION_ALLOW_PREFIX + token, "title": texts["ask_allow"]}]
        actions += [
            {
                "action": f"{ACTION_LATER_PREFIX}{hours}_{token}",
                "title": texts["ask_later"].format(hours=hours),
            }
            for hours in ASK_LATER_HOURS
        ]
        actions += [
            {
                "action": ACTION_TIME_PREFIX + token,
                "title": texts["ask_time"],
                "behavior": "textInput",
                "textInputButtonTitle": texts["ask_time_button"],
                "textInputPlaceholder": texts["ask_time_placeholder"],
            },
            {"action": ACTION_DENY_PREFIX + token, "title": texts["ask_deny"]},
        ]
        sent = await self._async_notify_phone(
            {
                "title": texts["ask_title"],
                "message": texts["ask_message"].format(rooms=rooms),
                "data": {"tag": _ask_tag(token), "actions": actions},
            }
        )
        if not sent:
            return
        self._asks[token] = {
            "tasks": [_task_key(room, mode) for room, mode in tasks],
            "at": now.isoformat(),
        }
        for room, mode in tasks:
            self._last_prompted[_task_key(room, mode)] = now.isoformat()
        await self._async_save_state()
        _LOGGER.info("Asked on the phone whether to clean %s", rooms)

    @staticmethod
    def _ask_expires(ask: dict[str, Any]) -> datetime:
        """Return when an unanswered question is withdrawn and asked anew."""
        asked = _parse_datetime(ask.get("at")) or dt_util.utc_from_timestamp(0)
        return asked + timedelta(hours=ASK_REPEAT_HOURS)

    async def _async_withdraw_ask(self, token: str) -> None:
        """Forget an open phone question and remove it from the phone.

        Its rooms may be asked about again right away (a declined question
        instead keeps the prompt cooldown, see _async_answer_ask).
        """
        ask = self._asks.pop(token, None)
        if ask is None:
            return
        for task_key in ask["tasks"]:
            self._last_prompted.pop(task_key, None)
        await self._async_save_state()
        await self._async_notify_phone(
            {"message": "clear_notification", "data": {"tag": _ask_tag(token)}}
        )

    @callback
    def _async_notification_action_listener(self, event: Event) -> None:
        """Handle the answer buttons of a phone question."""
        action = str(event.data.get("action") or "")
        decision: str | timedelta | None
        if action.startswith(ACTION_ALLOW_PREFIX):
            token, decision = action[len(ACTION_ALLOW_PREFIX):], "now"
        elif action.startswith(ACTION_DENY_PREFIX):
            token, decision = action[len(ACTION_DENY_PREFIX):], None
        elif action.startswith(ACTION_LATER_PREFIX):
            hours, _sep, token = action[len(ACTION_LATER_PREFIX):].partition("_")
            if not hours.isdigit():
                return
            decision = timedelta(hours=int(hours))
        elif action.startswith(ACTION_TIME_PREFIX):
            token = action[len(ACTION_TIME_PREFIX):]
            decision = str(event.data.get("reply_text") or "")
        else:
            return
        if token in self._asks:
            self.hass.async_create_task(self._async_answer_ask(token, decision))

    async def _async_answer_ask(
        self, token: str, decision: str | timedelta | None
    ) -> None:
        """Act on an answer: "now", a delay, a typed time, or None for "no"."""
        ask = self._asks.pop(token, None)
        if ask is None:
            return
        tasks = [
            target
            for key in ask["tasks"]
            if (target := _target_from_task_key(key, self.rooms)) is not None
        ]
        await self._async_save_state()
        if not tasks:
            return
        rooms = list(dict.fromkeys(room for room, _mode in tasks))
        texts = MESSAGES[_text_language(self.hass)]
        now = dt_util.now()
        if decision is None:
            # The prompt cooldown keeps it from asking again right away; if
            # everybody leaves, the rooms are still cleaned automatically.
            _LOGGER.info("Cleaning %s was declined on the phone", ", ".join(rooms))
            return

        if decision == "now":
            result = await self._async_start_tasks_now(tasks)
            if result == START_OK:
                return
            if result == START_FAILED:
                await self._async_report_failure(FAILURE_START, rooms[0], tasks[0][1])
                return
            await self._async_notify_phone(
                {
                    "title": texts["ask_title"],
                    "message": texts["ask_blocked"].format(
                        room=", ".join(rooms),
                        reason=texts["reasons"].get(result, result),
                    ),
                }
            )
            return

        when = (
            now + decision
            if isinstance(decision, timedelta)
            else _parse_start_time(decision, now)
        )
        if when is None:
            # Unreadable time: say so and ask again at once.
            await self._async_notify_phone(
                {
                    "title": texts["ask_title"],
                    "message": texts["ask_bad_time"].format(text=decision),
                }
            )
            for room, mode in tasks:
                self._last_prompted.pop(_task_key(room, mode), None)
            await self._async_periodic_check()
            return
        if when <= now:
            result = await self._async_start_tasks_now(tasks)
            if result == START_OK:
                return
            when = now + timedelta(minutes=10)
        when = self._after_quiet(when)
        for room, mode in tasks:
            await self._async_schedule_room(room, mode, when)
        await self._async_notify_phone(
            {
                "title": texts["ask_title"],
                "message": texts["ask_scheduled"].format(
                    rooms=", ".join(rooms), time=dt_util.as_local(when).strftime("%H:%M")
                ),
            }
        )
        self._notify_state_listeners()

    async def _async_notify_phone(self, data: dict[str, Any]) -> bool:
        """Call the configured notify service; return True if it was sent."""
        if not self.notify_service:
            return False
        if not _is_valid_service(self.notify_service):
            _LOGGER.error("Invalid notify service format: %s", self.notify_service)
            return False
        domain, service = self.notify_service.split(".", 1)
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.error("Failed to send notification: %s", err)
            return False
        return True

    async def _async_report_failure(
        self, kind: str, room: str, mode: str, **extra: Any
    ) -> None:
        """Tell the user that a cleaning run did not work.

        Always records the failure (status sensor) and raises a persistent
        notification; also uses the configured notify service. The same
        kind of failure is sent at most once per FAILURE_NOTIFY_COOLDOWN_HOURS,
        so an offline vacuum does not report every room separately.
        """
        texts = MESSAGES[_text_language(self.hass)]
        modes = texts["modes"]
        if "actual" in extra:
            extra["actual"] = ", ".join(
                modes.get(item, item) for item in sorted(extra["actual"])
            )
        message = texts[kind].format(
            room=room, mode=modes.get(mode, mode), **extra
        )
        now = dt_util.now()
        self._last_failure = {"message": message, "time": now.isoformat()}
        await self._async_save_state()

        last = self._failure_notified.get(kind)
        if last is not None and now - last < timedelta(
            hours=FAILURE_NOTIFY_COOLDOWN_HOURS
        ):
            return
        self._failure_notified[kind] = now

        _LOGGER.warning("Cleaning failure: %s", message)
        self._create_notification(texts["title"], message, "failure")

        await self._async_notify_phone({"title": texts["title"], "message": message})

    async def _async_say(self, key: str, **values: Any) -> None:
        """Speak one of the MESSAGES texts in Home Assistant's language.

        Datetime values are spoken as a local time (with the date if not today).
        """
        now = dt_util.as_local(dt_util.now())
        for name, value in values.items():
            if isinstance(value, datetime):
                local = dt_util.as_local(value)
                values[name] = local.strftime(
                    "%H:%M" if local.date() == now.date() else "%d.%m. %H:%M"
                )
        await self._async_speak(MESSAGES[_text_language(self.hass)][key].format(**values))

    async def _async_speak(self, message: str) -> None:
        """Send TTS via configured service and media player."""
        if not _is_valid_service(self.tts_service):
            _LOGGER.error("Invalid TTS service format: %s", self.tts_service)
            return

        domain, service = self.tts_service.split(".", 1)

        if self.tts_service == TTS_SPEAK_SERVICE:
            # tts.speak targets a TTS entity and plays on the given media player.
            if not self.tts_entity_id:
                _LOGGER.error(
                    "tts.speak needs a TTS entity; configure one in the options"
                )
                return
            service_data: dict[str, Any] = {
                "entity_id": self.tts_entity_id,
                "media_player_entity_id": self.media_player_entity_id,
                "message": message,
            }
            if _text_language(self.hass) == "de":
                service_data["language"] = "de"
        else:
            # Legacy <platform>_say services take the media player as entity_id.
            service_data = {
                "entity_id": self.media_player_entity_id,
                "message": message,
            }
            if _text_language(self.hass) == "de":
                # The TTS platform may default to another language.
                service_data["language"] = "de"

        try:
            await self.hass.services.async_call(
                domain,
                service,
                service_data,
                blocking=True,
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.error("Failed to send TTS message: %s", err)

    @callback
    def _async_state_changed_listener(self, event: Event) -> None:
        """Handle relevant state changes for quick responses and vacuum activity."""
        entity_id = event.data.get("entity_id", "")
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")

        if entity_id == self.vacuum_entity_id:
            if isinstance(new_state, State):
                self.hass.async_create_task(
                    self._async_handle_vacuum_state_change(new_state)
                )
            self._notify_state_listeners()
            return

        if entity_id == self.presence_entity_id:
            if (
                old_state is not None
                and new_state is not None
                and old_state.state != new_state.state
                and not self._is_someone_home()
            ):
                # Everybody left: clean due rooms now instead of at the next check.
                self.hass.async_create_task(self._async_periodic_check())
            self._notify_state_listeners()
            return

        if not entity_id.startswith("input_select.") or new_state is None:
            return

        # Attribute-only updates (e.g. edited options) must not replay a response.
        if old_state is not None and old_state.state == new_state.state:
            return

        response_text = str(new_state.state)
        if _parse_response_text(response_text) is None:
            return

        self.hass.async_create_task(self.async_handle_response(response=response_text))

    @callback
    def _async_custom_response_listener(self, event: Event) -> None:
        """Handle custom event payload from intent automations."""
        entry_id = event.data.get(ATTR_ENTRY_ID)
        if entry_id and entry_id != self.entry.entry_id:
            return

        try:
            payload = EVENT_RESPONSE_SCHEMA(dict(event.data))
        except vol.Invalid as err:
            _LOGGER.warning("Ignoring invalid %s event: %s", EVENT_RESPONSE, err)
            return

        response = payload.get(ATTR_RESPONSE)
        if not response:
            return

        self.hass.async_create_task(
            self.async_handle_response(
                response=response,
                room=payload.get(ATTR_ROOM),
                mode=payload.get(ATTR_MODE),
            )
        )

    async def _async_poll_vacuum_activity(self, _now: datetime | None = None) -> None:
        """Poll the vacuum state to catch runs that were missed by events."""
        state = self.hass.states.get(self.vacuum_entity_id)
        if state is None:
            return
        await self._async_handle_vacuum_state_change(state)

    async def _async_handle_vacuum_state_change(self, new_state: State) -> None:
        """Track vacuum runs and update room timestamps when they finish."""
        state_value = str(new_state.state).casefold()
        if state_value in {STATE_UNAVAILABLE, STATE_UNKNOWN}:
            # Lost telemetry says nothing about the run; wait for a real state.
            return

        new_active = _is_vacuum_active_state(new_state)
        was_active = self._vacuum_was_active
        new_signature = _vacuum_activity_signature(new_state)
        if self._vacuum_last_seen_signature == new_signature and new_active == was_active:
            return
        self._vacuum_last_seen_signature = new_signature

        if new_active:
            # Accumulate: integrations reporting one current_segment at a time
            # (or none while returning) must not erase rooms seen earlier.
            self._vacuum_was_active = True
            self._vacuum_active_room_modes |= self._active_room_modes_from_state(new_state)
            self._vacuum_run_modes |= _extract_active_modes(new_state)
            return

        if not was_active:
            return

        observed = self._vacuum_active_room_modes
        run_modes = self._vacuum_run_modes
        pending = self._pending_start
        self._vacuum_active_room_modes = set()
        self._vacuum_run_modes = set()
        self._vacuum_was_active = False
        self._pending_start = None
        self._cancel_pending_timeout()

        if state_value == VACUUM_STATE_ERROR:
            self._manual_queue = []
            _LOGGER.warning(
                "Vacuum run ended in an error state; not recording rooms as cleaned"
            )
            if pending is not None:
                await self._async_report_failure(
                    FAILURE_ERROR, pending.room, pending.mode
                )
            return

        credited = {(room, mode) for room, mode in observed if room in self.rooms}
        aborted, self._aborted_rooms = self._aborted_rooms, None
        if aborted is not None:
            # Cut short by the quiet hours: only rooms it was seen in count,
            # not the one it was in when it was sent home.
            credited = {(room, mode) for room, mode in credited if room not in aborted}
            pending = None
            self._manual_queue = []
        if pending is not None and pending.room in self.rooms:
            if run_modes and pending.mode not in run_modes:
                _LOGGER.warning(
                    "Requested %s for room %s, but the vacuum reported %s; "
                    "not recording %s",
                    _mode_speech(pending.mode),
                    pending.room,
                    ", ".join(sorted(_mode_speech(mode) for mode in run_modes)),
                    _mode_speech(pending.mode),
                )
                await self._async_report_failure(
                    FAILURE_WRONG_MODE, pending.room, pending.mode, actual=run_modes
                )
            else:
                for room in (pending.room, *pending.others):
                    credited.add((room, pending.mode))
                    # A combined run (e.g. sweeping and mopping) counts for both.
                    credited |= {(room, mode) for mode in run_modes}

        if credited:
            now = dt_util.now().isoformat()
            for room, mode in credited:
                task_key = _task_key(room, mode)
                self._last_cleaned[task_key] = now
                self._last_attempted.pop(task_key, None)
                self._due_since.pop(task_key, None)
            await self._async_save_state()
        await self._async_start_queued_manual(credited)

    def _active_room_modes_from_state(self, state: State) -> set[tuple[str, str]]:
        """Resolve active room/mode pairs from a vacuum state."""
        segment_ids = _extract_active_segment_ids(state)
        if not segment_ids:
            return set()

        modes = _extract_active_modes(state)
        if not modes:
            modes = {CLEAN_MODE_VACUUM}

        active_rooms = {
            room
            for room, segment_id in self.rooms.items()
            if segment_id in segment_ids
        }

        return {(room, mode) for room in active_rooms for mode in modes}

    def _set_scheduled_callbacks(self, room: str, mode: str, when: datetime) -> None:
        """Create reminder + start callbacks for one room/mode schedule."""
        task_key = _task_key(room, mode)
        self._cancel_scheduled_callbacks(task_key)
        # Identifies this schedule so a stale callback cannot run a newer one.
        expected = self._scheduled.get(task_key)

        unsubs: list[Callable[[], None]] = []

        reminder_time = when - timedelta(minutes=REMINDER_MINUTES)
        if reminder_time > dt_util.now():

            @callback
            def _async_reminder(_point_in_time: datetime) -> None:
                self.hass.async_create_task(self._async_send_reminder(room, mode, when))

            unsubs.append(
                async_track_point_in_time(self.hass, _async_reminder, reminder_time)
            )

        @callback
        def _async_start(_point_in_time: datetime) -> None:
            self.hass.async_create_task(
                self._async_handle_scheduled_start(room, mode, expected)
            )

        unsubs.append(async_track_point_in_time(self.hass, _async_start, when))

        self._scheduled_unsubs[task_key] = unsubs

    def _cancel_scheduled_callbacks(self, task_key: str) -> None:
        """Cancel callbacks for a room/mode task if present."""
        unsubs = self._scheduled_unsubs.pop(task_key, None)
        if not unsubs:
            return
        for unsub in unsubs:
            unsub()

    def _resolve_target(
        self, room: str | None, mode: str | None
    ) -> tuple[str, str] | None:
        """Resolve room/mode from direct input or latest prompt context."""
        target_room = self._resolve_room_name(room)
        if room is not None and target_room is None:
            return None

        if target_room is not None and mode is not None:
            return target_room, mode

        if target_room is not None and mode is None:
            prompted_for_room = self._prompted_targets(room_name=target_room, mode=None)
            if prompted_for_room:
                return prompted_for_room[0][0]
            return target_room, CLEAN_MODE_VACUUM

        if mode is not None and len(self.rooms) == 1:
            return next(iter(self.rooms)), mode

        prompted = self._prompted_targets(room_name=None, mode=mode)
        if prompted:
            return prompted[0][0]

        if len(self.rooms) == 1:
            return next(iter(self.rooms)), mode or CLEAN_MODE_VACUUM

        return None

    def _resolve_room_name(self, room: str | None) -> str | None:
        """Resolve canonical room name from direct input."""
        if not isinstance(room, str):
            return None
        for candidate in self.rooms:
            if candidate.casefold() == room.casefold():
                return candidate
        return None

    def _prompted_targets(
        self, room_name: str | None, mode: str | None
    ) -> list[tuple[tuple[str, str], datetime]]:
        """Return prompted tasks sorted by oldest first."""
        prompted: list[tuple[tuple[str, str], datetime]] = []

        for task_key, timestamp in self._last_prompted.items():
            target = _target_from_task_key(task_key, self.rooms)
            if target is None:
                continue

            target_room, target_mode = target
            if room_name is not None and target_room != room_name:
                continue
            if mode is not None and target_mode != mode:
                continue

            parsed = _parse_datetime(timestamp)
            if parsed is None:
                continue

            prompted.append((target, parsed))

        prompted.sort(key=lambda item: item[1])
        return prompted

    def _is_someone_home(self) -> bool:
        """Return True if the configured presence sensor says someone is home."""
        state = self.hass.states.get(self.presence_entity_id)
        if state is None:
            return True

        if state.state in {STATE_UNKNOWN, STATE_UNAVAILABLE}:
            return True

        return state.state in {STATE_ON, STATE_HOME}

    def _is_in_time_window(self, now: datetime) -> bool:
        """Check if a datetime is within configured preferred cleaning window."""
        local = dt_util.as_local(now)
        if local.weekday() in self.quiet_days or self._is_quiet_time(now):
            return False
        now_time = local.time().replace(second=0, microsecond=0)

        if self.window_start <= self.window_end:
            return self.window_start <= now_time <= self.window_end

        # Overnight window, e.g. 22:00-06:00
        return now_time >= self.window_start or now_time <= self.window_end

    def _days_since_clean(
        self, room: str, mode: str, now: datetime, interval: int
    ) -> int:
        """Return whole calendar days since a room/mode task was last cleaned.

        A task that was never cleaned counts as due (returns the interval).
        """
        task_key = _task_key(room, mode)
        last_cleaned = _parse_datetime(self._last_cleaned.get(task_key))
        if last_cleaned is None:
            return interval

        today = dt_util.as_local(now).date()
        last_day = dt_util.as_local(last_cleaned).date()
        return max(0, (today - last_day).days)

    def _effective_interval_days(self, room: str, mode: str) -> int | None:
        """Return the interval in force for a room/mode task, None for never."""
        room_mode = self.get_room_mode(room)
        if room_mode == ROOM_MODE_OFF or room_mode not in (ROOM_MODE_BOTH, mode):
            return None
        interval = self.get_room_interval_days(room)
        if self.vacation_mode:
            interval = max(
                interval * VACATION_INTERVAL_FACTOR, VACATION_MIN_INTERVAL_DAYS
            )
        return interval

    def _clean_interval_days(self, mode: str) -> int:
        """Return the configured interval for a cleaning mode."""
        if mode == CLEAN_MODE_MOP:
            return max(1, self.mop_interval_days)
        return max(1, self.vacuum_interval_days)


def _normalize_rooms(raw_rooms: Any) -> dict[str, int]:
    """Normalize room definitions from config data."""
    rooms: dict[str, int] = {}

    if not isinstance(raw_rooms, list):
        return rooms

    for entry in raw_rooms:
        if not isinstance(entry, dict):
            continue

        name = str(entry.get(CONF_ROOM_NAME, "")).strip()
        segment = entry.get(CONF_SEGMENT_ID)

        if not name:
            continue

        try:
            segment_id = int(segment)
        except (TypeError, ValueError):
            continue

        rooms[name] = segment_id

    return rooms


def _normalize_room_area_ids(raw_rooms: Any) -> dict[str, str]:
    """Normalize room to area_id mapping from config data."""
    room_area_ids: dict[str, str] = {}

    if not isinstance(raw_rooms, list):
        return room_area_ids

    for entry in raw_rooms:
        if not isinstance(entry, dict):
            continue

        name = str(entry.get(CONF_ROOM_NAME, "")).strip()
        area_id = str(entry.get(CONF_AREA_ID, "")).strip()
        if name and area_id:
            room_area_ids[name] = area_id

    return room_area_ids


def _room_is_on_vacuum_floor(
    room_name: str,
    area_id: str | None,
    floor_room_names: set[str],
    floor_area_ids: set[str],
) -> bool:
    """Return True if a configured room belongs to the same floor as the vacuum."""
    if area_id and area_id in floor_area_ids:
        return True

    return room_name in floor_room_names


def _is_vacuum_active_state(state: State | None) -> bool:
    """Return True if the vacuum is actively cleaning."""
    if state is None:
        return False

    active_states = {
        "cleaning",
        "returning",
        "moving",
        "washing",
        "drying",
        "mapping",
        "spot_cleaning",
        "zone_cleaning",
        "segment_cleaning",
        "cruising",
        "paused",
    }
    if str(state.state).casefold() in active_states:
        return True

    attrs = state.attributes
    return any(
        bool(attrs.get(key))
        for key in (
            "running",
            "segment_cleaning",
            "zone_cleaning",
            "spot_cleaning",
            "cruising",
            "washing",
            "drying",
            "mapping",
            "paused",
        )
    )


def _extract_active_segment_ids(state: State) -> set[int]:
    """Extract active segment ids from a vacuum state."""
    attrs = state.attributes
    segment_ids: set[int] = set()

    raw_segments = attrs.get("active_segments")
    if isinstance(raw_segments, list):
        for value in raw_segments:
            try:
                segment_id = int(value)
            except (TypeError, ValueError):
                continue
            if segment_id > 0:
                segment_ids.add(segment_id)

    if not segment_ids:
        raw_current = attrs.get("current_segment")
        try:
            segment_id = int(raw_current)
        except (TypeError, ValueError):
            segment_id = None
        if segment_id and segment_id > 0:
            segment_ids.add(segment_id)

    return segment_ids


def _extract_active_modes(state: State) -> set[str]:
    """Derive active cleaning modes from a vacuum state."""
    attrs = state.attributes
    mode_text = str(attrs.get("cleaning_mode", "")).casefold()
    if "sweeping and mopping" in mode_text:
        return {CLEAN_MODE_VACUUM, CLEAN_MODE_MOP}
    if "mopping" in mode_text:
        return {CLEAN_MODE_MOP}
    if "sweeping" in mode_text:
        return {CLEAN_MODE_VACUUM}

    mopping_type = str(attrs.get("mopping_type", "")).casefold()
    if mopping_type:
        return {CLEAN_MODE_MOP}

    return set()


def _vacuum_activity_signature(
    state: State,
) -> tuple[bool, tuple[int, ...], tuple[str, ...]]:
    """Build a compact signature for vacuum activity polling."""
    segment_ids = tuple(sorted(_extract_active_segment_ids(state)))
    modes = tuple(sorted(_extract_active_modes(state)))
    return _is_vacuum_active_state(state), segment_ids, modes


def _task_key(room: str, mode: str) -> str:
    """Build stable storage key for one room/mode task."""
    return f"{room}::{mode}"


def _target_from_task_key(
    task_key: str, rooms: dict[str, int]
) -> tuple[str, str] | None:
    """Extract room + mode from a persisted task key."""
    if not isinstance(task_key, str):
        return None
    parts = task_key.rsplit("::", 1)
    if len(parts) != 2:
        return None

    room, raw_mode = parts
    mode = _normalize_clean_mode(raw_mode)
    if room not in rooms or mode is None:
        return None
    return room, mode


def _normalize_task_state(raw_state: Any, rooms: dict[str, int]) -> dict[str, str]:
    """Normalize persisted task-keyed datetime dictionaries."""
    normalized: dict[str, str] = {}
    if not isinstance(raw_state, dict):
        return normalized

    for task, value in raw_state.items():
        if not isinstance(value, str):
            continue
        target = _target_from_task_key(task, rooms)
        if target is None:
            continue
        room, mode = target
        normalized[_task_key(room, mode)] = value

    return normalized


def _normalize_clean_mode(value: Any) -> str | None:
    """Normalize mode aliases to vacuum or mop."""
    if not isinstance(value, str):
        return None
    return MODE_ALIASES.get(value.strip().casefold())


def _parse_mode_from_text(response: str) -> str | None:
    """Parse cleaning mode from free-form response text."""
    tokens = TOKEN_RE.findall(response.casefold())
    for token in tokens:
        mode = _normalize_clean_mode(token)
        if mode is not None:
            return mode
    return None


def _mode_speech(mode: str) -> str:
    """Return human-friendly continuous label for mode."""
    return MODE_SPEECH_LABELS.get(mode, mode)


def _mode_past_participle(mode: str) -> str:
    """Return human-friendly past participle label for mode."""
    return MODE_PAST_PARTICIPLES.get(mode, mode)


def _parse_response_text(response: str) -> str | timedelta | None:
    """Parse voice response text."""
    normalized = response.strip().casefold()
    tokens = set(TOKEN_RE.findall(normalized))

    if NOW_WORDS.intersection(tokens):
        return "now"

    hour_match = HOURS_RE.search(normalized)
    if hour_match:
        hours = _bounded_int(hour_match.group(1), MAX_RESPONSE_DELAY_HOURS)
        return timedelta(hours=max(1, hours)) if hours is not None else None

    day_match = DAYS_RE.search(normalized)
    if day_match:
        days = _bounded_int(day_match.group(1), MAX_RESPONSE_DELAY_DAYS)
        return timedelta(days=max(1, days)) if days is not None else None

    return None


def _parse_start_time(text: str, now: datetime) -> datetime | None:
    """Parse a typed start time: "16:30", "16 Uhr", "jetzt" or "in 2 Stunden"."""
    relative = _parse_response_text(text)
    if relative == "now":
        return now
    if isinstance(relative, timedelta):
        return now + relative
    match = CLOCK_RE.match(text.strip())
    if match is None:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    when = dt_util.as_local(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    # A time that has passed today means tomorrow.
    return when if when > now else when + timedelta(days=1)


def _bounded_int(digits: str, maximum: int) -> int | None:
    """Parse a digit string, rejecting values above maximum."""
    if len(digits) > len(str(maximum)):
        return None
    value = int(digits)
    return value if value <= maximum else None


def _clamp_interval(days: int) -> int:
    """Keep a room interval within the allowed range."""
    return max(ROOM_INTERVAL_MIN_DAYS, min(ROOM_INTERVAL_MAX_DAYS, int(days)))


def _ask_tag(token: str) -> str:
    """Return the notification tag of a phone question."""
    return f"{DOMAIN}_ask_{token}"


GERMAN_COUNTRIES = {"DE", "AT", "CH", "LI", "LU"}


def _text_language(hass: HomeAssistant) -> str:
    """Return the MESSAGES language for Home Assistant's language."""
    language = str(getattr(hass.config, "language", "") or "").casefold()
    country = str(getattr(hass.config, "country", "") or "").upper()
    # An English interface in a German-speaking country still gets German texts.
    return "de" if language.startswith("de") or country in GERMAN_COUNTRIES else "en"


def _is_valid_service(value: Any) -> bool:
    """Return True for a Home Assistant service id such as tts.speak."""
    return isinstance(value, str) and valid_entity_id(value)


def _parse_time(value: Any, default_value: str) -> time:
    """Parse HH:MM(:SS) time values from config entry."""
    parsed = dt_util.parse_time(str(value)) if value is not None else None
    if parsed is None:
        parsed = dt_util.parse_time(default_value)
    assert parsed is not None
    return parsed.replace(second=0, microsecond=0)


def _parse_datetime(value: Any) -> datetime | None:
    """Parse datetime values from storage."""
    if not isinstance(value, str):
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    return dt_util.as_utc(parsed)

