"""Tests for the runtime controls: switches, interval selects, status, failures."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.vacuum_room_scheduler import START_OK, _parse_start_time
from custom_components.vacuum_room_scheduler.config_flow import _validate_base_input
from custom_components.vacuum_room_scheduler.const import (
    DATA_MANAGERS,
    DOMAIN,
    START_CONFIRM_TIMEOUT_MINUTES,
)

from .test_scheduler import PRESENCE, VACUUM, _entry, _set_vacuum

AUTOMATION = "switch.vacuum_room_scheduler_automation"
VACATION = "switch.vacuum_room_scheduler_vacation_mode"
KITCHEN_WHEN_HOME = "select.vacuum_room_scheduler_kitchen_when_someone_is_home"
STATUS = "sensor.vacuum_room_scheduler_status"
KITCHEN_INTERVAL = "number.vacuum_room_scheduler_kitchen_interval"
KITCHEN_MODE = "select.vacuum_room_scheduler_kitchen_cleaning"
HALL_MODE = "select.vacuum_room_scheduler_hall_cleaning"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ from the repository."""
    yield


async def _setup(hass: HomeAssistant, **overrides):
    """Set up one entry with someone home so nothing starts on its own."""
    hass.states.async_set(PRESENCE, "on")
    hass.states.async_set(VACUUM, "docked")
    async_mock_service(hass, "tts", "google_translate_say")
    entry = _entry(**overrides)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]


async def _leave(hass: HomeAssistant, manager) -> None:
    """Empty the home without the immediate check, for tests that drive starts."""
    with patch.object(manager, "_async_periodic_check", AsyncMock()):
        hass.states.async_set(PRESENCE, "off")
        await hass.async_block_till_done()


async def _service(hass: HomeAssistant, domain: str, service: str, entity_id: str, **data):
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )
    await hass.async_block_till_done()


def _mark_cleaned(manager, room: str, mode: str, days_ago: float) -> None:
    when = dt_util.now() - timedelta(days=days_ago)
    manager._last_cleaned[f"{room}::{mode}"] = when.isoformat()


async def test_entities_are_created(hass: HomeAssistant) -> None:
    await _setup(hass)
    assert hass.states.get(AUTOMATION).state == "on"
    assert hass.states.get(VACATION).state == "off"
    assert hass.states.get(KITCHEN_WHEN_HOME).state == "ask"
    assert hass.states.get(KITCHEN_INTERVAL).state == "1"
    assert hass.states.get(KITCHEN_MODE).state == "both"
    assert hass.states.get(STATUS).state == "will_ask"


async def test_automation_switch_stops_and_resumes(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)

    await _service(hass, "switch", "turn_off", AUTOMATION)
    assert not manager.automation_enabled
    assert hass.states.get(STATUS).state == "off"

    hass.states.async_set(PRESENCE, "off")
    await manager._async_periodic_check()
    assert commands == []

    await _service(hass, "switch", "turn_on", AUTOMATION)
    assert len(commands) == 1


async def test_automation_off_drops_schedules(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass)
    await manager._async_schedule_room(
        "Kitchen", "vacuum", dt_util.now() + timedelta(hours=2)
    )
    assert manager.get_scheduled("Kitchen", "vacuum") is not None

    await _service(hass, "switch", "turn_off", AUTOMATION)
    assert manager.get_scheduled("Kitchen", "vacuum") is None
    assert manager._scheduled_unsubs == {}


async def test_room_interval_and_mode(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass)
    _mark_cleaned(manager, "Kitchen", "vacuum", days_ago=2)
    _mark_cleaned(manager, "Kitchen", "mop", days_ago=2)
    _mark_cleaned(manager, "Hall", "vacuum", days_ago=30)
    assert ("Kitchen", "vacuum") in manager.get_due_tasks()

    # One interval covers vacuum and mop of a room.
    await _service(hass, "number", "set_value", KITCHEN_INTERVAL, value=3)
    due = manager.get_due_tasks()
    assert ("Kitchen", "vacuum") not in due
    assert ("Kitchen", "mop") not in due
    assert hass.states.get(KITCHEN_INTERVAL).state == "3"
    assert manager.get_interval_days("Kitchen", "mop") == 3

    await _service(hass, "select", "select_option", HALL_MODE, option="mop")
    assert manager.get_interval_days("Hall", "vacuum") is None
    assert manager.get_next_planned("Hall", "vacuum") is None
    assert ("Hall", "mop") in manager.get_due_tasks()

    await _service(hass, "select", "select_option", HALL_MODE, option="off")
    assert not any(room == "Hall" for room, _ in manager.get_due_tasks())


async def test_robot_cleaning_mode_follows_room_mode(hass: HomeAssistant) -> None:
    async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    # Registered after setup: the select platform brings its own service.
    selects = async_mock_service(hass, "select", "select_option")
    hass.states.async_set(
        "select.robot_cleaning_mode",
        "sweeping_and_mopping",
        {"options": ["sweeping", "mopping", "sweeping_and_mopping"]},
    )
    await _leave(hass, manager)
    await manager.async_set_room_mode("Kitchen", "vacuum")
    selects.clear()

    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    assert selects[-1].data == {
        "entity_id": "select.robot_cleaning_mode",
        "option": "sweeping",
    }


async def test_mixed_mode_rooms_run_apart(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    selects = async_mock_service(hass, "select", "select_option")
    hass.states.async_set(
        "select.robot_cleaning_mode",
        "sweeping_and_mopping",
        {"options": ["sweeping", "mopping", "sweeping_and_mopping"]},
    )
    await manager.async_set_room_mode("Kitchen", "mop")
    await manager.async_set_room_mode("Hall", "vacuum")
    selects.clear()

    await manager.async_clean_rooms_now(["Kitchen", "Hall"])
    # Only the mop room goes into the mopping run.
    assert commands[-1].data["params"] == {"segments": [16]}
    assert selects[-1].data["option"] == "mopping"
    hass.states.async_set("select.robot_cleaning_mode", "mopping", {
        "options": ["sweeping", "mopping", "sweeping_and_mopping"]
    })

    await _set_vacuum(hass, "cleaning", cleaning_mode="Mopping")
    await _set_vacuum(hass, "docked")
    # The vacuum room follows in its own run once the first one ended.
    assert commands[-1].data["params"] == {"segments": [17]}
    assert selects[-1].data["option"] == "sweeping"
    assert manager.get_last_cleaned("Kitchen", "mop") is not None
    assert manager.get_last_cleaned("Hall", "vacuum") is None

    await _set_vacuum(hass, "cleaning", cleaning_mode="Sweeping")
    await _set_vacuum(hass, "docked")
    assert manager.get_last_cleaned("Hall", "vacuum") is not None
    assert len(commands) == 2


async def test_combined_run_credits_both_modes(hass: HomeAssistant) -> None:
    async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    await _leave(hass, manager)
    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    await _set_vacuum(hass, "cleaning", cleaning_mode="Sweeping and mopping")
    await _set_vacuum(hass, "docked")
    assert manager.get_last_cleaned("Kitchen", "vacuum") is not None
    assert manager.get_last_cleaned("Kitchen", "mop") is not None


async def test_scheduled_mop_task_starts_as_mop(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    await _leave(hass, manager)
    commands.clear()
    # Kitchen cleans "both"; the scheduled task is the mop one.
    await manager._async_schedule_room("Kitchen", "mop", dt_util.now())
    expected = manager._scheduled[next(k for k in manager._scheduled if k.endswith("mop"))]
    await manager._async_handle_scheduled_start("Kitchen", "mop", expected)
    await hass.async_block_till_done()
    assert manager._pending_start.mode == "mop"

    # No mode telemetry: the requested task is what gets credited.
    await _set_vacuum(hass, "cleaning")
    await _set_vacuum(hass, "docked")
    assert manager.get_last_cleaned("Kitchen", "mop") is not None
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None
    assert len(commands) == 1


async def test_both_modes_due_run_once_when_combined(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    await _leave(hass, manager)
    commands.clear()
    tasks = [("Kitchen", "vacuum"), ("Kitchen", "mop")]
    assert await manager._async_start_tasks_now(tasks) == START_OK
    # The combined run covers the queued mop run too.
    await _set_vacuum(hass, "cleaning", cleaning_mode="Sweeping and mopping")
    await _set_vacuum(hass, "docked")
    assert manager.get_last_cleaned("Kitchen", "mop") is not None
    assert len(commands) == 1
    assert manager._manual_queue == []


async def test_old_interval_choices_are_migrated(hass: HomeAssistant, hass_storage) -> None:
    entry = _entry()
    hass_storage[f"{DOMAIN}_{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}_{entry.entry_id}",
        "data": {
            "room_intervals": {
                "Kitchen::vacuum": "3",
                "Kitchen::mop": "5",
                "Hall::vacuum": "never",
            }
        },
    }
    hass.states.async_set(PRESENCE, "on")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    assert manager.get_room_interval_days("Kitchen") == 3
    assert manager.get_room_mode("Kitchen") == "both"
    assert manager.get_room_mode("Hall") == "mop"


async def test_vacation_mode_stretches_intervals_and_mutes_prompts(
    hass: HomeAssistant,
) -> None:
    _entry_, manager = await _setup(hass)
    tts = async_mock_service(hass, "tts", "google_translate_say")
    await _service(hass, "switch", "turn_on", VACATION)

    assert manager.get_interval_days("Kitchen", "vacuum") == 7  # 1 day -> min 7
    await _service(hass, "number", "set_value", KITCHEN_INTERVAL, value=5)
    assert manager.get_interval_days("Kitchen", "vacuum") == 15

    # Never cleaned counts as due; someone is home, but vacation mode stays quiet.
    manager._last_prompted.clear()
    await manager._async_periodic_check()
    assert tts == []


async def test_when_home_clean_starts_while_home(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    assert commands == []

    await _service(hass, "select", "select_option", KITCHEN_WHEN_HOME, option="clean")
    assert len(commands) == 1
    assert manager._pending_start.room == "Kitchen"


async def test_when_home_wait_stays_quiet(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass)
    tts = async_mock_service(hass, "tts", "google_translate_say")
    for room in ("Kitchen", "Hall"):
        await manager.async_set_room_when_home_option(room, "wait")
    manager._last_prompted.clear()
    await manager._async_periodic_check()
    assert tts == []
    assert hass.states.get(STATUS).state == "waiting_presence"


def _failures(notify):
    return [call for call in notify if "did not work" in call.data.get("title", "")]


def _asks(notify):
    return [call for call in notify if "actions" in call.data.get("data", {})]


def _action(ask, prefix: str) -> str:
    return next(
        item["action"] for item in ask.data["data"]["actions"] if item["action"].startswith(prefix)
    )


async def test_phone_question_allow_starts_room(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    tts = async_mock_service(hass, "tts", "google_translate_say")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")

    # Someone is home and every room is due: one question for all of them, no TTS.
    asks = _asks(notify)
    assert len(asks) == 1
    assert "Kitchen" in asks[0].data["message"] and "Hall" in asks[0].data["message"]
    assert len(manager.get_open_asks()) == 4
    assert tts == []
    assert commands == []
    assert hass.states.get(STATUS).state == "waiting_answer"

    # Asking again before it expires does not repeat the question.
    await manager._async_periodic_check()
    assert len(_asks(notify)) == 1

    hass.bus.async_fire("mobile_app_notification_action", {"action": _action(asks[0], "VRS_ALLOW_")})
    await hass.async_block_till_done()

    assert len(commands) == 1
    assert commands[0].data["params"] == {"segments": [16, 17]}
    assert manager.get_open_asks() == []


async def test_phone_question_deny_does_nothing(hass: HomeAssistant, freezer) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")

    deny = _action(_asks(notify)[0], "VRS_DENY_")
    hass.bus.async_fire("mobile_app_notification_action", {"action": deny})
    await hass.async_block_till_done()
    assert commands == []
    assert manager.get_open_asks() == []

    # Unknown or foreign actions are ignored.
    hass.bus.async_fire("mobile_app_notification_action", {"action": deny})
    hass.bus.async_fire("mobile_app_notification_action", {"action": "OTHER"})
    await hass.async_block_till_done()
    assert commands == []

    # Declined: not asked again within the cooldown, even after the repeat time.
    freezer.tick(timedelta(hours=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(_asks(notify)) == 1


async def test_unanswered_question_is_asked_again(hass: HomeAssistant, freezer) -> None:
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    first = _asks(notify)[0]

    freezer.tick(timedelta(minutes=70))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    asks = _asks(notify)
    assert len(asks) == 2
    clears = [call for call in notify if call.data["message"] == "clear_notification"]
    assert clears[0].data["data"]["tag"] == first.data["data"]["tag"]
    assert len(manager.get_open_asks()) == 4
    # The old question's buttons no longer do anything.
    hass.bus.async_fire("mobile_app_notification_action", {"action": _action(first, "VRS_ALLOW_")})
    await hass.async_block_till_done()
    assert len(manager.get_open_asks()) == 4


async def test_question_expired_in_storage_is_asked_again(hass: HomeAssistant) -> None:
    async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    # An open question saved by an older version: one task, no time.
    manager._asks = {"abc": {"tasks": ["Kitchen::vacuum"], "at": None}}
    manager._last_prompted.clear()
    await manager._async_periodic_check()
    await hass.async_block_till_done()
    assert "abc" not in manager._asks
    assert len(manager.get_open_asks()) == 4


async def test_phone_question_later_schedules_one_run(hass: HomeAssistant, freezer) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")

    later = _action(_asks(notify)[0], "VRS_LATER_1_")
    hass.bus.async_fire("mobile_app_notification_action", {"action": later})
    await hass.async_block_till_done()
    assert commands == []
    assert manager.get_open_asks() == []
    assert manager.get_scheduled("Kitchen", "mop") is not None
    assert any("Kitchen" in call.data["message"] for call in notify if "actions" not in call.data.get("data", {}))

    # Still someone home at that time: the chosen time wins, all rooms in one run.
    freezer.tick(timedelta(minutes=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(commands) == 1
    assert commands[0].data["params"] == {"segments": [16, 17]}
    assert manager.get_scheduled("Hall", "vacuum") is None


async def test_phone_question_typed_time(hass: HomeAssistant) -> None:
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    action = _action(_asks(notify)[0], "VRS_TIME_")

    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": action, "reply_text": "Quatsch"}
    )
    await hass.async_block_till_done()
    # Unreadable: a fresh question right away.
    assert len(_asks(notify)) == 2

    action = _action(_asks(notify)[1], "VRS_TIME_")
    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": action, "reply_text": "um 16:30"}
    )
    await hass.async_block_till_done()
    when = dt_util.as_local(manager.get_scheduled("Kitchen", "vacuum"))
    assert (when.hour, when.minute) == (16, 30)
    assert when > dt_util.now()


def test_parse_start_time() -> None:
    now = dt_util.as_local(dt_util.now()).replace(hour=15, minute=0, second=0, microsecond=0)
    assert _parse_start_time("16:30", now) == now.replace(hour=16, minute=30)
    assert _parse_start_time("16 Uhr", now) == now.replace(hour=16)
    assert _parse_start_time("9.15", now) == now.replace(hour=9, minute=15) + timedelta(days=1)
    assert _parse_start_time("in 2 Stunden", now) == now + timedelta(hours=2)
    assert _parse_start_time("jetzt", now) == now
    assert _parse_start_time("25:00", now) is None
    assert _parse_start_time("irgendwann", now) is None


async def test_leaving_home_cleans_and_withdraws_question(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    assert len(manager.get_open_asks()) == 4

    # No waiting for the next periodic check: leaving starts right away.
    hass.states.async_set(PRESENCE, "off")
    await hass.async_block_till_done()

    assert len(commands) == 1
    clears = [call for call in notify if call.data["message"] == "clear_notification"]
    assert len(clears) == 1
    assert manager.get_open_asks() == []


async def test_controls_survive_reload(hass: HomeAssistant) -> None:
    entry, _manager = await _setup(hass)
    await _service(hass, "switch", "turn_off", AUTOMATION)
    await _service(hass, "switch", "turn_on", VACATION)
    await _service(hass, "number", "set_value", KITCHEN_INTERVAL, value=14)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    assert not manager.automation_enabled
    assert manager.vacation_mode
    assert manager.get_room_interval_days("Kitchen") == 14


async def test_failed_start_notifies_once(hass: HomeAssistant) -> None:
    async def _reject(call: ServiceCall) -> None:
        raise HomeAssistantError("robot offline")

    hass.services.async_register("vacuum", "send_command", _reject)
    hass.services.async_register("vacuum", "start", _reject)
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")

    await _leave(hass, manager)
    await manager._async_periodic_check()
    await hass.async_block_till_done()

    assert len(_failures(notify)) == 1
    assert "Kitchen" in _failures(notify)[0].data["message"]
    assert manager.get_last_failure() is not None
    assert hass.states.get(STATUS).attributes["last_failure"] == _failures(notify)[0].data["message"]

    # The next cycle tries another room, but the same failure is not repeated.
    await manager._async_periodic_check()
    await hass.async_block_till_done()
    assert len(_failures(notify)) == 1
    assert "mopping" in manager.get_last_failure()["message"]


async def test_start_that_never_happens_notifies(hass: HomeAssistant) -> None:
    async_mock_service(hass, "vacuum", "send_command")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")

    await _leave(hass, manager)
    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(minutes=START_CONFIRM_TIMEOUT_MINUTES + 1)
    )
    await hass.async_block_till_done()
    assert len(_failures(notify)) == 1


async def test_run_error_notifies(hass: HomeAssistant) -> None:
    async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    await _leave(hass, manager)

    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    await _set_vacuum(hass, "cleaning", current_segment=16)
    await _set_vacuum(hass, "error")
    assert "Kitchen" in manager.get_last_failure()["message"]


def test_notify_service_validation() -> None:
    base = {"tts_service": "tts.google_translate_say"}
    assert _validate_base_input({**base, "notify_service": ""}) is None
    assert _validate_base_input({**base, "notify_service": "notify.phone"}) is None
    assert (
        _validate_base_input({**base, "notify_service": "my phone"})
        == "invalid_notify_service"
    )


def _vacuum_rooms(*rooms: tuple[int, str]) -> dict:
    return {"rooms": {"Map 1": [{"id": seg, "name": name} for seg, name in rooms]}}


async def test_sync_button_adds_new_rooms(hass: HomeAssistant) -> None:
    entry, _manager = await _setup(hass)
    hass.states.async_set(
        VACUUM, "docked", _vacuum_rooms((16, "Kitchen"), (17, "Hall"), (20, "Master Bedroom"))
    )

    await _service(hass, "button", "press", "button.vacuum_room_scheduler_synchronize_rooms")
    await hass.async_block_till_done()

    rooms = entry.options["rooms"]
    assert {"name": "Master Bedroom", "segment_id": 20} in rooms
    assert len(rooms) == 3
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    assert "Master Bedroom" in manager.rooms
    assert hass.states.get("number.vacuum_room_scheduler_master_bedroom_interval") is not None

    # A second sync finds nothing new and does not touch the entry.
    await _service(hass, "button", "press", "button.vacuum_room_scheduler_synchronize_rooms")
    assert len(entry.options["rooms"]) == 3


async def test_rooms_missing_on_map_are_skipped(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    entry, manager = await _setup(hass)
    hass.states.async_set(VACUUM, "docked", _vacuum_rooms((16, "Kitchen")))
    await hass.async_block_till_done()

    assert manager.get_rooms_missing_on_map() == ["Hall"]
    assert all(room == "Kitchen" for room, _mode in manager.get_due_tasks())
    assert hass.states.get(STATUS).attributes["rooms_missing_on_vacuum_map"] == ["Hall"]

    # Sync reports the missing room but keeps it configured.
    await _service(hass, "button", "press", "button.vacuum_room_scheduler_synchronize_rooms")
    assert "rooms" not in entry.options

    await _leave(hass, manager)
    await manager.async_set_room_mode("Kitchen", "off")
    await manager._async_periodic_check()
    assert commands == []


async def test_sync_uses_matching_area_name(hass: HomeAssistant) -> None:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers import floor_registry as fr

    from custom_components.vacuum_room_scheduler.room_discovery import (
        suggest_room_for_segment,
    )

    floor = fr.async_get(hass).async_create("Erdgeschoss")
    areas = ar.async_get(hass)
    living = areas.async_create("Wohnzimmer", floor_id=floor.floor_id)
    bedroom = areas.async_create("Schlafzimmer", floor_id=floor.floor_id)
    ent_reg = er.async_get(hass)
    entity = ent_reg.async_get_or_create("vacuum", "test", "robot", suggested_object_id="robot")
    ent_reg.async_update_entity(entity.entity_id, area_id=living.id)

    assert suggest_room_for_segment(hass, entity.entity_id, "Master Bedroom") == (
        "Schlafzimmer",
        bedroom.id,
    )
    assert suggest_room_for_segment(hass, entity.entity_id, "Gym") == ("Gym", None)


async def test_vacuum_rooms_can_be_assigned_to_areas(hass: HomeAssistant) -> None:
    from homeassistant.helpers import area_registry as ar

    areas = ar.async_get(hass)
    bedroom = areas.async_create("Schlafzimmer")
    entry, _manager = await _setup(hass)
    hass.states.async_set(
        VACUUM, "docked", _vacuum_rooms((16, "Kitchen"), (17, "Hall"), (20, "Master Bedroom"))
    )
    await hass.async_block_till_done()

    seg = "select.vacuum_room_scheduler_vacuum_room_{}"
    new_room = hass.states.get(seg.format("master_bedroom_20"))
    assert new_room is not None and new_room.state == "none"
    assert "Schlafzimmer" in new_room.attributes["options"]
    assert hass.states.get(seg.format("kitchen_16")).state == "Kitchen"

    # Assigning a new vacuum room to an area creates that room.
    await _service(hass, "select", "select_option", seg.format("master_bedroom_20"), option="Schlafzimmer")
    await hass.async_block_till_done()
    assert {"name": "Schlafzimmer", "segment_id": 20, "area_id": bedroom.id} in entry.options["rooms"]
    assert hass.states.get(seg.format("master_bedroom_20")).state == "Schlafzimmer"
    assert hass.states.get("number.vacuum_room_scheduler_schlafzimmer_interval") is not None

    # Moving the area to another vacuum room replaces that room's old assignment.
    await _service(hass, "select", "select_option", seg.format("hall_17"), option="Schlafzimmer")
    await hass.async_block_till_done()
    rooms = {room["name"]: room["segment_id"] for room in entry.options["rooms"]}
    assert rooms == {"Kitchen": 16, "Schlafzimmer": 17}
    assert hass.states.get(seg.format("master_bedroom_20")).state == "none"

    # "Not assigned" removes the room from the schedule.
    await _service(hass, "select", "select_option", seg.format("kitchen_16"), option="none")
    await hass.async_block_till_done()
    assert [room["name"] for room in entry.options["rooms"]] == ["Schlafzimmer"]


async def test_vacuum_room_select_appears_when_map_loads(hass: HomeAssistant) -> None:
    await _setup(hass)
    entity_id = "select.vacuum_room_scheduler_vacuum_room_balcony_30"
    assert hass.states.get(entity_id) is None

    hass.states.async_set(VACUUM, "docked", _vacuum_rooms((16, "Kitchen"), (30, "Balcony")))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "none"

    # Gone from the map: unavailable instead of offering a room the robot lacks.
    hass.states.async_set(VACUUM, "docked", _vacuum_rooms((16, "Kitchen")))
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unavailable"


@pytest.mark.ask_delay
async def test_plan_explains_what_happens_next(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    async_mock_service(hass, "notify", "mobile_app_phone")
    now = dt_util.now()
    # Kitchen is due for both (since 3 days), Hall was cleaned today.
    _mark_cleaned(manager, "Kitchen", "vacuum", 4)
    _mark_cleaned(manager, "Kitchen", "mop", 4)
    _mark_cleaned(manager, "Hall", "vacuum", 0)
    _mark_cleaned(manager, "Hall", "mop", 0)
    await manager.async_set_room_interval_days("Hall", 2)
    manager._last_prompted.clear()

    plan = {item["room"]: item for item in manager.get_plan(now)}
    assert plan["Kitchen"]["action"] == "ask"
    assert plan["Kitchen"]["modes"] == ["vacuum", "mop"]
    assert plan["Hall"]["action"] == "planned"
    assert plan["Hall"]["modes"] == ["vacuum", "mop"]
    assert plan["Hall"]["at"].date() == dt_util.as_local(now).date() + timedelta(days=2)

    # Asked a moment ago: the next question waits for the cooldown.
    manager._last_prompted["Kitchen::vacuum"] = now.isoformat()
    kitchen = {item["room"]: item for item in manager.get_plan(now)}["Kitchen"]
    assert kitchen["at"] >= now + timedelta(hours=12) - timedelta(minutes=1)

    await manager.async_set_room_when_home_option("Kitchen", "wait")
    kitchen = manager.get_plan(now)[0]
    assert (kitchen["room"], kitchen["action"], kitchen["at"]) == ("Kitchen", "wait_home", None)

    hass.states.async_set(PRESENCE, "off")
    manager._last_attempted["Kitchen::vacuum"] = now.isoformat()
    kitchen = manager.get_plan(now)[0]
    assert kitchen["action"] == "clean"
    assert kitchen["at"] >= now + timedelta(hours=11)

    state = hass.states.get("sensor.vacuum_room_scheduler_next_step")
    assert state is not None and "plan" in state.attributes


async def test_plan_waits_for_time_window(hass: HomeAssistant) -> None:
    now = dt_util.now()
    start = (now + timedelta(hours=2)).replace(second=0, microsecond=0)
    end = start + timedelta(hours=1)
    if end.date() != start.date():
        pytest.skip("window would cross midnight")
    _entry_, manager = await _setup(
        hass, window_start=start.strftime("%H:%M:00"), window_end=end.strftime("%H:%M:00")
    )
    hass.states.async_set(PRESENCE, "off")
    first = manager.get_plan(now)[0]
    assert first["action"] == "clean"
    assert first["at"] == start
    assert manager.get_status() == "waiting_window"


@pytest.mark.ask_delay
async def test_phone_asks_only_after_days_of_someone_home(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    now = dt_util.now()
    assert manager.get_room_ask_after_days("Kitchen") == 2
    assert hass.states.get("number.vacuum_room_scheduler_kitchen_ask_after_days").state == "2"

    # Just became due while someone is home: no question, wait for an empty home.
    _mark_cleaned(manager, "Kitchen", "vacuum", 1)
    _mark_cleaned(manager, "Kitchen", "mop", 1)
    _mark_cleaned(manager, "Hall", "vacuum", 0)
    _mark_cleaned(manager, "Hall", "mop", 0)
    await manager._async_periodic_check()
    assert _asks(notify) == []
    kitchen = manager.get_plan(now)[0]
    assert kitchen["action"] == "wait_home"
    assert kitchen["ask_at"].date() == dt_util.as_local(now).date() + timedelta(days=2)
    assert hass.states.get(STATUS).state == "waiting_presence"

    # Still someone home after 2 days overdue: now the phone asks.
    _mark_cleaned(manager, "Kitchen", "vacuum", 3)
    _mark_cleaned(manager, "Kitchen", "mop", 3)
    await manager._async_periodic_check()
    assert len(_asks(notify)) == 1
    assert "Kitchen" in _asks(notify)[0].data["message"]
    assert commands == []

    # Never-cleaned rooms count from when they were first seen due.
    manager._last_cleaned.pop("Hall::vacuum")
    await manager._async_periodic_check()
    assert "Hall::vacuum" in manager._due_since
    assert len(_asks(notify)) == 1


@pytest.mark.ask_delay
async def test_ask_after_days_per_room(hass: HomeAssistant) -> None:
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    entry, manager = await _setup(hass, notify_service="notify.mobile_app_phone")
    for room in ("Kitchen", "Hall"):
        for mode in ("vacuum", "mop"):
            _mark_cleaned(manager, room, mode, 2)  # 1 day overdue

    await manager._async_periodic_check()
    assert _asks(notify) == []

    # Kitchen asks right away, Hall keeps waiting.
    await _service(hass, "number", "set_value", "number.vacuum_room_scheduler_kitchen_ask_after_days", value=1)
    await manager._async_periodic_check()
    asks = _asks(notify)
    assert asks and all("Kitchen" in call.data["message"] for call in asks)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    assert manager.get_room_ask_after_days("Kitchen") == 1
    assert manager.get_room_ask_after_days("Hall") == 2


async def test_settings_for_all_rooms_with_exceptions(hass: HomeAssistant) -> None:
    entry, manager = await _setup(hass)
    own = "switch.vacuum_room_scheduler_kitchen_own_settings"
    assert hass.states.get(own).state == "off"

    # Changing the setting for all rooms changes every room without its own.
    await _service(hass, "number", "set_value", "number.vacuum_room_scheduler_all_rooms_interval", value=4)
    await _service(hass, "select", "select_option", "select.vacuum_room_scheduler_all_rooms_cleaning", option="vacuum")
    assert hass.states.get(KITCHEN_INTERVAL).state == "4"
    assert manager.get_room_mode("Hall") == "vacuum"

    # Changing a room's own value gives it its own settings, the others stay.
    await _service(hass, "number", "set_value", KITCHEN_INTERVAL, value=2)
    assert hass.states.get(own).state == "on"
    assert manager.get_room_interval_days("Hall") == 4
    await _service(hass, "number", "set_value", "number.vacuum_room_scheduler_all_rooms_interval", value=6)
    assert manager.get_room_interval_days("Kitchen") == 2
    assert manager.get_room_interval_days("Hall") == 6

    # Survives a reload; switching it off follows all rooms again.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    assert manager.get_room_interval_days("Kitchen") == 2
    await _service(hass, "switch", "turn_off", own)
    assert manager.get_room_interval_days("Kitchen") == 6


async def test_per_room_values_become_defaults_and_exceptions(
    hass: HomeAssistant, hass_storage
) -> None:
    entry = _entry(rooms=[
        {"name": "Kitchen", "segment_id": 16},
        {"name": "Hall", "segment_id": 17},
        {"name": "Bath", "segment_id": 18},
    ])
    hass_storage[f"{DOMAIN}_{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}_{entry.entry_id}",
        "data": {
            "room_interval_days": {"Kitchen": 1, "Hall": 3, "Bath": 1},
            "room_when_home": {"Bath": "wait"},
            "ask_after_days": 2,
        },
    }
    hass.states.async_set(PRESENCE, "on")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]

    assert manager.get_default("interval") == 1
    assert manager.get_default("when_home") == "ask"
    assert not manager.room_has_own_settings("Kitchen")
    assert manager.room_has_own_settings("Hall")
    assert manager.room_has_own_settings("Bath")
    assert manager.get_room_interval_days("Hall") == 3
    assert manager.get_room_when_home_option("Bath") == "wait"
    assert manager.get_room_interval_days("Bath") == 1


async def test_clean_room_service_ignores_presence_and_window(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass, window_start="03:00:00", window_end="03:01:00")
    assert hass.states.get(PRESENCE).state == "on"

    await hass.services.async_call(
        DOMAIN, "clean_room", {"room": "kitchen"}, blocking=True
    )
    assert commands[-1].data["params"] == {"segments": [16]}
    assert manager._pending_start.room == "Kitchen"

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "clean_room", {"room": "Hall"}, blocking=True)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "clean_room", {"room": "Garage"}, blocking=True)


async def test_room_and_home_buttons(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    stops = async_mock_service(hass, "vacuum", "stop")
    homes = async_mock_service(hass, "vacuum", "return_to_base")
    await _setup(hass, window_start="03:00:00", window_end="03:01:00")

    kitchen = "button.clean_kitchen"
    assert hass.states.get(kitchen).attributes["friendly_name"] == "Clean Kitchen"
    await _service(hass, "button", "press", kitchen)
    assert commands[-1].data["params"] == {"segments": [16]}

    home = next(
        s.entity_id for s in hass.states.async_all("button") if s.entity_id.endswith("_home")
    )
    await _service(hass, "button", "press", home)
    assert len(stops) == 1 and len(homes) == 1


async def test_quiet_days_move_cleaning_to_next_allowed_day(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass)
    today = dt_util.now().weekday()
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    hass.states.async_set(PRESENCE, "off")
    assert manager._is_in_time_window(dt_util.now())

    await _service(
        hass, "switch", "turn_on", f"switch.vacuum_room_scheduler_no_cleaning_on_{names[today]}"
    )
    await _service(
        hass,
        "switch",
        "turn_on",
        f"switch.vacuum_room_scheduler_no_cleaning_on_{names[(today + 1) % 7]}",
    )

    assert manager.quiet_days == {today, (today + 1) % 7}
    assert not manager._is_in_time_window(dt_util.now())
    first = manager.get_plan()[0]
    assert first["action"] == "clean"
    assert first["at"].weekday() == (today + 2) % 7


async def test_window_times_are_editable(hass: HomeAssistant) -> None:
    entry, _manager = await _setup(hass)
    start = "time.vacuum_room_scheduler_cleaning_from"
    assert hass.states.get(start).state == "00:00:00"

    await hass.services.async_call(
        "time", "set_value", {"entity_id": start, "time": "10:30:00"}, blocking=True
    )
    await hass.async_block_till_done()

    assert entry.options["window_start"] == "10:30:00"
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    assert manager.window_start.strftime("%H:%M") == "10:30"
    assert hass.states.get(start).state == "10:30:00"


async def test_voice_commands_clean_all_and_custom(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    entry, manager = await _setup(hass, window_start="03:00:00", window_end="03:01:00")

    # Seeded once: one command per room plus one for every room.
    titles = sorted(s.title for s in entry.subentries.values())
    assert titles == ["Clean Hall", "Clean Kitchen", "Clean everything"]
    await _service(hass, "button", "press", "button.clean_everything")
    assert commands[-1].data["params"] == {"segments": [16, 17]}
    hass.states.async_set(VACUUM, "docked")
    manager._pending_start = None

    # The user adds a command of their own through the sub entry flow.
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "voice_command"), context={"source": "user"}
    )
    assert result["type"] == "form"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Flur gründlich", "rooms": ["Hall"], "repeats": 2}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    state = hass.states.get("button.flur_grundlich")
    assert state.attributes["friendly_name"] == "Flur gründlich"
    await _service(hass, "button", "press", "button.flur_grundlich")
    assert commands[-1].data["params"] == {"segments": [17], "repeats": 2}
    # Seeding does not run again after the reload.
    assert len(entry.subentries) == 4


async def test_dreame_clean_segment_service_is_preferred(hass: HomeAssistant) -> None:
    dreame = async_mock_service(hass, "dreame_vacuum", "vacuum_clean_segment")
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    await manager.async_clean_room_now("kitchen", repeats=2)
    assert dreame[-1].data == {"entity_id": VACUUM, "segments": [16], "repeats": 2}
    assert not commands


async def test_daily_room_cleaned_after_window_is_still_due_next_day(
    hass: HomeAssistant, freezer
) -> None:
    freezer.move_to("2027-01-02T14:06:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    notify = async_mock_service(hass, "notify", "mobile_app_phone")
    _entry_, manager = await _setup(
        hass,
        notify_service="notify.mobile_app_phone",
        window_start="14:00:00",
        window_end="17:00:00",
    )
    notify.clear()
    manager._asks.clear()
    manager._last_prompted.clear()

    # Cleaned yesterday evening after the 14:00-17:00 window ended.
    yesterday_late = dt_util.as_local(dt_util.now()).replace(
        hour=17, minute=30, second=0, microsecond=0
    ) - timedelta(days=1)
    for room in ("Kitchen", "Hall"):
        for mode in ("vacuum", "mop"):
            manager._last_cleaned[f"{room}::{mode}"] = yesterday_late.isoformat()

    # Today at 14:06: still due today and asks right away (ask_after_days=0).
    assert ("Kitchen", "vacuum") in manager.get_due_tasks()
    assert ("Hall", "vacuum") in manager.get_due_tasks()
    await manager._async_periodic_check()
    assert len(_asks(notify)) == 1

    # Once cleaned today even after 17:00, next due is tomorrow at 14:00 (not 04.01.).
    today_late = dt_util.as_local(dt_util.now()).replace(
        hour=17, minute=30, second=0, microsecond=0
    )
    for room in ("Kitchen", "Hall"):
        for mode in ("vacuum", "mop"):
            manager._last_cleaned[f"{room}::{mode}"] = today_late.isoformat()
    plan = {item["room"]: item for item in manager.get_plan(today_late)}
    assert plan["Kitchen"]["action"] == "planned"
    assert plan["Kitchen"]["at"] == dt_util.as_local(today_late).replace(
        hour=14, minute=0, second=0, microsecond=0
    ) + timedelta(days=1)


async def test_next_window_start_respects_quiet_hours_same_day(
    hass: HomeAssistant, freezer
) -> None:
    freezer.move_to("2027-01-02T10:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    _entry_, manager = await _setup(
        hass, window_start="09:00:00", window_end="17:00:00"
    )
    await manager.async_set_quiet_hours("start", dt_util.parse_time("20:00"))
    await manager.async_set_quiet_hours("end", dt_util.parse_time("12:00"))

    now = dt_util.now()
    next_allowed = manager._next_window_start(now)
    assert next_allowed == dt_util.as_local(now).replace(hour=12, minute=0)
