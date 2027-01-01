"""Constants for Vacuum Room Scheduler."""

from __future__ import annotations

DOMAIN = "vacuum_room_scheduler"

CONF_VACUUM_ENTITY_ID = "vacuum_entity_id"
CONF_PRESENCE_ENTITY_ID = "presence_entity_id"
CONF_TTS_SERVICE = "tts_service"
CONF_MEDIA_PLAYER_ENTITY_ID = "media_player_entity_id"
CONF_TTS_ENTITY_ID = "tts_entity_id"
CONF_ROOMS = "rooms"
CONF_ROOM_NAME = "name"
CONF_SEGMENT_ID = "segment_id"
CONF_AREA_ID = "area_id"
CONF_MAX_DAYS = "max_days"
CONF_VACUUM_INTERVAL_DAYS = "vacuum_interval_days"
CONF_MOP_INTERVAL_DAYS = "mop_interval_days"
CONF_PROMPT_COOLDOWN_HOURS = "prompt_cooldown_hours"
CONF_WINDOW_START = "window_start"
CONF_WINDOW_END = "window_end"
CONF_NOTIFY_SERVICE = "notify_service"

DEFAULT_MAX_DAYS = 7
DEFAULT_VACUUM_INTERVAL_DAYS = 1
DEFAULT_MOP_INTERVAL_DAYS = 2
DEFAULT_PROMPT_COOLDOWN_HOURS = 12
DEFAULT_WINDOW_START = "09:00:00"
DEFAULT_WINDOW_END = "17:00:00"

CHECK_INTERVAL_MINUTES = 30
VACUUM_ACTIVITY_POLL_MINUTES = 5
REMINDER_MINUTES = 10
# How long an accepted start request may take before the vacuum reports activity.
START_CONFIRM_TIMEOUT_MINUTES = 15
# Upper bounds for spoken/typed delays such as "in 2 Stunden" or "in 3 Tagen".
MAX_RESPONSE_DELAY_HOURS = 168
MAX_RESPONSE_DELAY_DAYS = 365

TTS_SPEAK_SERVICE = "tts.speak"

PLATFORMS = ["sensor", "switch", "select", "number", "button", "time"]

# Per-room interval (number entity), in days.
ROOM_INTERVAL_MIN_DAYS = 1
ROOM_INTERVAL_MAX_DAYS = 30

# What is cleaned in a room (per-room select).
ROOM_MODE_BOTH = "both"
ROOM_MODE_VACUUM = "vacuum"
ROOM_MODE_MOP = "mop"
ROOM_MODE_OFF = "off"
ROOM_MODE_OPTIONS = [ROOM_MODE_BOTH, ROOM_MODE_VACUUM, ROOM_MODE_MOP, ROOM_MODE_OFF]

# Options of a robot's cleaning-mode select (e.g. Dreame), per room mode.
ROBOT_CLEANING_MODE = {
    ROOM_MODE_BOTH: "sweeping_and_mopping",
    ROOM_MODE_VACUUM: "sweeping",
    ROOM_MODE_MOP: "mopping",
}

# Option of a vacuum-room select when the room is not used by the scheduler.
SEGMENT_UNASSIGNED = "none"

# What to do with a due room while someone is home (per-room select).
WHEN_HOME_ASK = "ask"
WHEN_HOME_WAIT = "wait"
WHEN_HOME_CLEAN = "clean"
WHEN_HOME_OPTIONS = [WHEN_HOME_ASK, WHEN_HOME_WAIT, WHEN_HOME_CLEAN]

# While someone is home, a due room set to "ask" waits this many days for an
# empty home before the phone asks (global number entity).
DEFAULT_ASK_AFTER_DAYS = 2
ASK_AFTER_MIN_DAYS = 0
ASK_AFTER_MAX_DAYS = 14

# Companion-app notification actions: <prefix><token>.
EVENT_NOTIFICATION_ACTION = "mobile_app_notification_action"
ACTION_ALLOW_PREFIX = "VRS_ALLOW_"
ACTION_DENY_PREFIX = "VRS_DENY_"
# "Later": VRS_LATER_<hours>_<token>; "at a time": text input with the time.
ACTION_LATER_PREFIX = "VRS_LATER_"
ACTION_TIME_PREFIX = "VRS_TIME_"
ASK_LATER_HOURS = (1, 2)
# Quiet hours: nothing starts, the robot's own do-not-disturb covers this time
# (no auto-empty), and a run still going when they begin is sent home.
DEFAULT_QUIET_START = "20:00:00"
DEFAULT_QUIET_END = "12:00:00"

# Doors: a room behind a closed door is skipped; while someone is home the
# speaker asks to open it and the start waits this long.
DOOR_NONE = "none"
DOOR_DEVICE_CLASSES = ("door", "opening", "garage_door")
DOOR_WAIT_SECONDS = 120
DOOR_ASK_COOLDOWN_HOURS = 3

# An unanswered phone question is withdrawn and asked again after this long.
ASK_REPEAT_HOURS = 1

# Vacation mode stretches every interval by this factor, to at least the minimum.
VACATION_INTERVAL_FACTOR = 3
VACATION_MIN_INTERVAL_DAYS = 7

# The same failure is reported at most once in this period.
FAILURE_NOTIFY_COOLDOWN_HOURS = 6

STORAGE_VERSION = 1

DATA_MANAGERS = "managers"
DATA_SERVICES_REGISTERED = "services_registered"

EVENT_RESPONSE = "vacuum_room_scheduler_response"

SERVICE_HANDLE_RESPONSE = "handle_response"
SERVICE_CLEAN_ROOM = "clean_room"

# Voice commands: config subentries that each become a button.
SUBENTRY_VOICE_COMMAND = "voice_command"
CONF_COMMAND_ROOMS = "rooms"
CONF_REPEATS = "repeats"
MAX_REPEATS = 3
OPTION_VOICE_SEEDED = "voice_commands_seeded"

ATTR_ENTRY_ID = "entry_id"
ATTR_RESPONSE = "response"
ATTR_ROOM = "room"
ATTR_REPEATS = "repeats"
ATTR_MODE = "mode"
