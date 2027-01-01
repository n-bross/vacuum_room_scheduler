"""Tests for the quiet hours and for rooms behind closed doors."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.vacuum_room_scheduler import (
    START_BLOCKED_DOOR,
    START_BLOCKED_QUIET,
    START_OK,
)

from .test_controls import _leave, _setup
from .test_scheduler import _set_vacuum

DOOR = "binary_sensor.kitchen_door"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ from the repository."""
    yield


async def _quiet_now(manager) -> None:
    """Make the quiet hours run from an hour ago until in an hour."""
    local = dt_util.as_local(dt_util.now()).replace(second=0, microsecond=0)
    await manager.async_set_quiet_hours("start", (local - timedelta(hours=1)).time())
    await manager.async_set_quiet_hours("end", (local + timedelta(hours=1)).time())


async def test_quiet_hours_block_everything(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    await _leave(hass, manager)
    await _quiet_now(manager)

    assert (
        await manager._async_start_room_clean("Kitchen", "vacuum", "test", ignore_presence=True, ignore_window=True)
        == START_BLOCKED_QUIET
    )
    await manager._async_periodic_check()
    assert commands == []

    # A time picked inside the quiet hours moves to their end.
    await manager._async_schedule_room("Kitchen", "vacuum", dt_util.now() + timedelta(minutes=30))
    end = dt_util.as_local(dt_util.now()).replace(second=0, microsecond=0) + timedelta(hours=1)
    assert manager.get_scheduled("Kitchen", "vacuum") == dt_util.as_utc(end)

    assert hass.states.get("time.vacuum_room_scheduler_quiet_hours_from") is not None


async def test_quiet_start_sends_run_home_without_credit(hass: HomeAssistant) -> None:
    async_mock_service(hass, "vacuum", "send_command")
    stops = async_mock_service(hass, "vacuum", "stop")
    homes = async_mock_service(hass, "vacuum", "return_to_base")
    _entry_, manager = await _setup(hass)
    await _leave(hass, manager)
    assert await manager._async_start_rooms_now(["Kitchen", "Hall"]) == START_OK

    await _set_vacuum(hass, "cleaning", current_segment=17, cleaning_mode="Sweeping")
    await _set_vacuum(hass, "cleaning", current_segment=16, cleaning_mode="Sweeping")
    manager._async_quiet_started(dt_util.now())
    await hass.async_block_till_done()
    assert len(stops) == 1 and len(homes) == 1

    await _set_vacuum(hass, "returning")
    await _set_vacuum(hass, "docked")
    # Hall was done before; Kitchen was cut short.
    assert manager.get_last_cleaned("Hall", "vacuum") is not None
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None


async def test_robot_dnd_follows_quiet_hours(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass)
    switches = async_mock_service(hass, "switch", "turn_on")
    times = async_mock_service(hass, "time", "set_value")
    hass.states.async_set("switch.robot_dnd", "off")
    hass.states.async_set("time.robot_dnd_start", "22:00:00")
    hass.states.async_set("time.robot_dnd_end", "08:00:00")

    await manager.async_set_quiet_hours("start", dt_util.parse_time("20:00"))
    await manager.async_set_quiet_hours("end", dt_util.parse_time("12:00"))

    assert switches[-1].data == {"entity_id": "switch.robot_dnd"}
    assert {call.data["entity_id"]: call.data["time"] for call in times[-2:]} == {
        "time.robot_dnd_start": "20:00:00",
        "time.robot_dnd_end": "12:00:00",
    }


async def test_closed_door_room_is_skipped_when_nobody_home(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    hass.states.async_set(DOOR, "off", {"device_class": "door", "friendly_name": "Kitchen door"})
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.vacuum_room_scheduler_kitchen_door", "option": "Kitchen door"},
        blocking=True,
    )
    assert manager.get_room_door("Kitchen") == DOOR
    await _leave(hass, manager)

    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_BLOCKED_DOOR
    assert await manager._async_start_rooms_now(["Kitchen", "Hall"]) == START_OK
    assert commands[-1].data["params"] == {"segments": [17]}


async def test_closed_door_asks_on_speaker_and_waits(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    # After _setup, which registers its own mock of this service.
    tts = async_mock_service(hass, "tts", "google_translate_say")
    hass.states.async_set(DOOR, "off", {"device_class": "door"})
    await manager.async_set_room_door("Kitchen", DOOR)

    assert await manager._async_start_rooms_now(["Kitchen", "Hall"]) == START_OK
    await hass.async_block_till_done()
    assert commands == []
    assert "Kitchen" in tts[-1].data["message"]
    assert hass.states.get("sensor.vacuum_room_scheduler_status").state == "cleaning"

    # Door opened: both rooms in one run.
    hass.states.async_set(DOOR, "on", {"device_class": "door"})
    await hass.async_block_till_done()
    assert commands[-1].data["params"] == {"segments": [16, 17]}


async def test_german_speech(hass: HomeAssistant) -> None:
    _entry_, manager = await _setup(hass)
    # After _setup, which registers its own mock of this service.
    tts = async_mock_service(hass, "tts", "google_translate_say")
    hass.config.country = "DE"
    await manager._async_say("say_reminder", rooms="Küche", time=dt_util.now())
    assert tts[-1].data["language"] == "de"
    assert tts[-1].data["message"].startswith("Erinnerung: Um ")


async def test_closed_door_wait_times_out(hass: HomeAssistant) -> None:
    commands = async_mock_service(hass, "vacuum", "send_command")
    _entry_, manager = await _setup(hass)
    # After _setup, which registers its own mock of this service.
    tts = async_mock_service(hass, "tts", "google_translate_say")
    hass.states.async_set(DOOR, "off", {"device_class": "door"})
    await manager.async_set_room_door("Kitchen", DOOR)

    assert await manager._async_start_rooms_now(["Kitchen", "Hall"]) == START_OK
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=121))
    await hass.async_block_till_done()
    assert commands[-1].data["params"] == {"segments": [17]}

    # Asked recently: the next start does not ask again, it just skips Kitchen.
    spoken = len(tts)
    await _set_vacuum(hass, "cleaning", current_segment=17)
    await _set_vacuum(hass, "docked")
    assert await manager._async_start_rooms_now(["Kitchen", "Hall"]) == START_OK
    assert len(tts) == spoken
