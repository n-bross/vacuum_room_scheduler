"""Config flow tests."""

from __future__ import annotations

import pytest

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.vacuum_room_scheduler.const import DOMAIN


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ from the repository."""
    yield

BASE = {
    "vacuum_entity_id": "vacuum.robot",
    "presence_entity_id": "binary_sensor.home",
    "tts_service": "tts.google_translate_say",
    "media_player_entity_id": "media_player.kitchen",
    "vacuum_interval_days": 1,
    "mop_interval_days": 2,
    "prompt_cooldown_hours": 12,
    "window_start": "09:00:00",
    "window_end": "17:00:00",
}


async def _start(hass: HomeAssistant, **overrides):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {**BASE, **overrides}
    )


async def test_invalid_service_ids(hass: HomeAssistant) -> None:
    result = await _start(hass, tts_service="tts.google.say")
    assert result["errors"] == {"base": "invalid_tts_service"}
    result = await _start(hass, tts_service="tts.speak")
    assert result["errors"] == {"base": "tts_entity_required"}


async def test_blank_room_name_and_empty_finish(hass: HomeAssistant) -> None:
    result = await _start(hass)
    assert result["step_id"] == "rooms_menu"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"action": "done"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_rooms"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"action": "add_room"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "   ", "segment_id": 3}
    )
    assert result["errors"] == {"base": "invalid_room_name"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "Kitchen", "segment_id": 3}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"action": "done"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["rooms"] == [{"name": "Kitchen", "segment_id": 3}]


async def test_room_map_exclude_and_keep(hass: HomeAssistant) -> None:
    hass.states.async_set(
        "vacuum.robot", "docked", {"rooms": {"16": "Kitchen", "17": "Room 2"}}
    )
    result = await _start(hass)
    assert result["step_id"] == "room_map"
    assert result["description_placeholders"]["room_total"] == "2"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"area_id": "__exclude__"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"area_id": ""}
    )
    assert result["step_id"] == "rooms_menu"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"action": "done"}
    )
    assert result["data"]["rooms"] == [{"name": "Room 2", "segment_id": 17}]
