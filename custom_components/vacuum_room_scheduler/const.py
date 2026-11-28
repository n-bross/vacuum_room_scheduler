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

STORAGE_VERSION = 1

DATA_MANAGERS = "managers"
DATA_SERVICES_REGISTERED = "services_registered"

EVENT_RESPONSE = "vacuum_room_scheduler_response"

SERVICE_HANDLE_RESPONSE = "handle_response"

ATTR_ENTRY_ID = "entry_id"
ATTR_RESPONSE = "response"
ATTR_ROOM = "room"
ATTR_MODE = "mode"
