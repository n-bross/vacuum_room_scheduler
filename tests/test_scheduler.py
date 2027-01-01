"""Runtime tests for the scheduler manager."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.vacuum_room_scheduler import (
    START_BUSY,
    START_OK,
    _parse_response_text,
)
from custom_components.vacuum_room_scheduler.const import DATA_MANAGERS, DOMAIN


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ from the repository."""
    yield

VACUUM = "vacuum.robot"
PRESENCE = "binary_sensor.home"
PLAYER = "media_player.kitchen"


def _entry(**overrides) -> MockConfigEntry:
    data = {
        "vacuum_entity_id": VACUUM,
        "presence_entity_id": PRESENCE,
        "tts_service": "tts.google_translate_say",
        "media_player_entity_id": PLAYER,
        "vacuum_interval_days": 1,
        "mop_interval_days": 2,
        "prompt_cooldown_hours": 12,
        "window_start": "00:00:00",
        "window_end": "23:59:00",
        "rooms": [
            {"name": "Kitchen", "segment_id": 16},
            {"name": "Hall", "segment_id": 17},
        ],
    }
    data.update(overrides)
    return MockConfigEntry(domain=DOMAIN, data=data, unique_id=f"{VACUUM}::{PRESENCE}")


@pytest.fixture
async def setup(hass: HomeAssistant):
    """Set up one entry with someone home so nothing starts on its own."""
    hass.states.async_set(PRESENCE, "on")
    hass.states.async_set(VACUUM, "docked")
    commands = async_mock_service(hass, "vacuum", "send_command")
    tts = async_mock_service(hass, "tts", "google_translate_say")
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    # Leaving home would start a due room at once; these tests drive starts.
    with patch.object(manager, "_async_periodic_check", AsyncMock()):
        hass.states.async_set(PRESENCE, "off")
        await hass.async_block_till_done()
    return manager, commands, tts


async def _set_vacuum(hass: HomeAssistant, state: str, **attrs) -> None:
    hass.states.async_set(VACUUM, state, attrs)
    await hass.async_block_till_done()


def test_parse_response_bounds() -> None:
    assert _parse_response_text("in 2 Stunden") == timedelta(hours=2)
    assert _parse_response_text("in 3 Tagen") == timedelta(days=3)
    assert _parse_response_text("in 99999999999999999999 hours") is None
    assert _parse_response_text("in " + "9" * 5000 + " days") is None
    assert _parse_response_text("in 400 days") is None


async def test_tts_legacy_payload(hass: HomeAssistant, setup) -> None:
    manager, _commands, tts = setup
    tts.clear()
    await manager._async_speak("hello")
    assert tts[-1].data == {"entity_id": PLAYER, "message": "hello"}


async def test_start_is_credited_only_after_run_completes(hass: HomeAssistant, setup) -> None:
    manager, commands, _tts = setup
    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    assert commands[-1].data["params"] == {"segments": [16]}
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None

    # A second request while the first is pending must not be sent.
    assert await manager._async_start_room_clean("Hall", "vacuum", "test") == START_BUSY

    await _set_vacuum(hass, "cleaning", current_segment=16, cleaning_mode="Sweeping")
    await _set_vacuum(hass, "cleaning", current_segment=17, cleaning_mode="Sweeping")
    await _set_vacuum(hass, "returning")
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None
    await _set_vacuum(hass, "docked")

    # Both segments seen during the run are credited, not just the last one.
    assert manager.get_last_cleaned("Kitchen", "vacuum") is not None
    assert manager.get_last_cleaned("Hall", "vacuum") is not None


async def test_error_or_unavailable_does_not_credit(hass: HomeAssistant, setup) -> None:
    manager, _commands, _tts = setup
    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    await _set_vacuum(hass, "cleaning", current_segment=16)
    await _set_vacuum(hass, "unavailable")
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None
    await _set_vacuum(hass, "error")
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None
    assert manager._pending_start is None


async def test_mop_not_credited_when_robot_sweeps(hass: HomeAssistant, setup) -> None:
    manager, _commands, _tts = setup
    assert await manager._async_start_room_clean("Kitchen", "mop", "test") == START_OK
    await _set_vacuum(hass, "cleaning", current_segment=16, cleaning_mode="Sweeping")
    await _set_vacuum(hass, "docked")
    assert manager.get_last_cleaned("Kitchen", "mop") is None
    assert manager.get_last_cleaned("Kitchen", "vacuum") is not None


async def test_pending_start_times_out(hass: HomeAssistant, setup) -> None:
    manager, _commands, _tts = setup
    assert await manager._async_start_room_clean("Kitchen", "vacuum", "test") == START_OK
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=16))
    await hass.async_block_till_done()
    assert manager._pending_start is None
    assert manager.get_last_cleaned("Kitchen", "vacuum") is None


async def test_stale_scheduled_callback_is_ignored(hass: HomeAssistant, setup) -> None:
    manager, commands, _tts = setup
    commands.clear()
    later = dt_util.now() + timedelta(hours=2)
    await manager._async_schedule_room("Kitchen", "vacuum", later)
    await manager._async_handle_scheduled_start("Kitchen", "vacuum", "stale-token")
    await hass.async_block_till_done()
    assert commands == []
    assert manager.get_scheduled("Kitchen", "vacuum") is not None


async def test_input_select_attribute_change_is_ignored(hass: HomeAssistant, setup) -> None:
    manager, _commands, _tts = setup
    hass.states.async_set("binary_sensor.home", "on")
    hass.states.async_set("input_select.answer", "in 2 Stunden", {"options": ["a"]})
    await hass.async_block_till_done()
    first = manager.get_scheduled("Kitchen", "vacuum") or manager.get_scheduled(
        "Hall", "vacuum"
    )
    assert first is not None
    hass.states.async_set(
        "input_select.answer", "in 2 Stunden", {"options": ["a", "b"]}
    )
    await hass.async_block_till_done()
    second = manager.get_scheduled("Kitchen", "vacuum") or manager.get_scheduled(
        "Hall", "vacuum"
    )
    assert first == second


async def test_invalid_event_payload_is_ignored(hass: HomeAssistant, setup) -> None:
    hass.bus.async_fire(
        "vacuum_room_scheduler_response", {"response": "jetzt", "room": 5}
    )
    await hass.async_block_till_done()  # must not raise


async def test_tts_speak_payload(hass: HomeAssistant) -> None:
    hass.states.async_set(PRESENCE, "on")
    tts = async_mock_service(hass, "tts", "speak")
    entry = _entry(tts_service="tts.speak", tts_entity_id="tts.piper")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][DATA_MANAGERS][entry.entry_id]
    tts.clear()
    await manager._async_speak("hi")
    assert tts[-1].data == {
        "entity_id": "tts.piper",
        "media_player_entity_id": PLAYER,
        "message": "hi",
    }
